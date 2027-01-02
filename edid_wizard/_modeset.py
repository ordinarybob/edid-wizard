"""Safe compositor mode switching and revert for active display trials."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from ._naming import extract_connector_suffix, validate_connector
from ._polkit_contract import validate_mode_switch_record
from ._relight import (
    _CMD_TIMEOUT,
    Runner,
    SessionContext,
    _run_subprocess,
    capture_session_context,
    validate_mode_switch_entry,
)
from ._signal import (
    _connector_match_rank,
    _select_unique_best_match,
    _suffix_ambiguous_across_cards,
    parse_gdctl_output,
    parse_hyprctl_monitors,
    parse_kscreen_output,
    parse_sway_outputs,
    parse_xrandr_output,
)
from ._signal_contract import SignalReading

_ALLOWED_MODE_KEYS = frozenset({"width", "height", "refresh_hz", "retrain_only"})
_MIN_DIM = 320
_MAX_DIM = 16384
_MIN_REFRESH_HZ = 10.0
_MAX_REFRESH_HZ = 1000.0
_KDE_REFRESH_TOLERANCE_HZ = 1.0
_GNOME_REFRESH_TOLERANCE_HZ = 0.005
_PRIOR_MODE_DIFF_HZ = 0.5
_MAX_HYPR_POS = 65536
_MAX_STDERR_LEN = 200
_SESSION_ENV_KEYS = ("WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK", "HYPRLAND_INSTANCE_SIGNATURE")
_COMPOSITOR_TOOLS: dict[str, str] = {
    "kde": "kscreen-doctor",
    "sway": "swaymsg",
    "hyprland": "hyprctl",
    "gnome": "gdctl",
    "x11": "xrandr",
}
_GNOME_MANUAL_MESSAGE = "Multi-monitor or missing exact mode in GNOME; switch mode manually in Settings."
_SAFE_GDCTL_TRANSFORMS = frozenset({"normal", "0"})
_SAFE_GDCTL_COLOR_MODES = frozenset({"default", "sdr", "srgb", "off", "disabled", "false", "no", "0"})
_HYPR_DEFAULT_CM_PRESETS = frozenset({"", "default", "srgb", "sdr"})
_XRANDR_ERROR_SUBSTRINGS: tuple[str, ...] = (
    "not found",
    "cannot find output",
    "cannot find mode",
    "ignoring",
)

_SAFE_PORT_RE = re.compile(r"[A-Za-z0-9-]+", re.ASCII)
_SAFE_OUTPUT_TOKEN_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_SAFE_DECIMAL_RE = re.compile(r"\A\d{1,2}(?:\.\d{1,4})?\Z", re.ASCII)
_SAFE_HYPR_POS_RE = re.compile(r"\A(?:auto|(-?\d{1,5})x(-?\d{1,5}))\Z", re.ASCII)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TREE_PREFIX_RE = re.compile(r"^(?:[\s│├└─|]|\\--|\+--|--)+")
_KSCREEN_HEADER_RE = re.compile(r"^\s*Output:\s*\d+\s+(\S+)")
_KSCREEN_MODE_RE = re.compile(
    r"(?<!\S)(\d+):(\d{2,5})[x×](\d{2,5})@(\d+(?:\.\d+)?)([!*]*)(?!\S)"
)
_XRANDR_HEADER_RE = re.compile(r"^(\S+)\s+(connected|disconnected|unknown connection)\b(.*)$")
_GDCTL_MODE_TOKEN_RE = re.compile(
    r"(?<!\S)(\d{2,5})x(\d{2,5})@(\d+(?:\.\d+)?)(\+vrr)?(?!\S)",
    re.IGNORECASE,
)
_SAFE_GDCTL_MODE_RE = re.compile(r"\d{2,5}x\d{2,5}@\d+(?:\.\d+)?(?:\+vrr)?", re.ASCII)


@dataclass(frozen=True)
class ModeTarget:
    """Validated target display mode for an active trial switch or link retrain."""

    width: int
    height: int
    refresh_hz: float
    retrain_only: bool = False


@dataclass(frozen=True)
class ModeSwitchResult:
    """Outcome of a compositor mode switch so rollback can restore the prior mode."""

    applied: bool
    compositor: str | None = None
    previous_mode: dict[str, Any] | None = None
    applied_mode: dict[str, Any] | None = None
    method: str | None = None
    message: str = ""
    uncertain: bool = False
    gdctl_scale: str | None = None
    gdctl_vrr: bool = False
    port: str | None = None
    compositor_output: str | None = None
    requested: dict[str, Any] | None = None
    status: str = ""
    revert_attempted: bool = False
    revert_ok: bool | None = None
    revert_message: str = ""
    hyprland_pos: str | None = None
    hyprland_scale: str | None = None
    hyprland_transform: int | None = None
    hyprland_vrr: bool | None = None
    hyprland_bitdepth: int | None = None
    hyprland_color_management: str | None = None
    hyprland_current_format: str | None = None
    hyprland_mirror_of: str | None = None

    def __post_init__(self) -> None:
        if not self.status:
            if self.applied:
                derived = "applied"
            elif self.uncertain:
                derived = "uncertain"
            else:
                derived = "skipped"
            object.__setattr__(self, "status", derived)

    def to_dict(self) -> dict[str, Any]:
        status = self.status or ("applied" if self.applied else ("uncertain" if self.uncertain else "skipped"))
        return {
            "applied": self.applied,
            "status": status,
            "uncertain": self.uncertain,
            "compositor": self.compositor,
            "port": self.port,
            "compositor_output": self.compositor_output,
            "requested": dict(self.requested) if self.requested is not None else None,
            "applied_mode": dict(self.applied_mode) if self.applied_mode is not None else None,
            "previous_mode": dict(self.previous_mode) if self.previous_mode is not None else None,
            "method": self.method,
            "message": self.message,
            "revert_attempted": self.revert_attempted,
            "revert_ok": self.revert_ok,
            "revert_message": self.revert_message,
        }

    def to_watchdog_dict(self, connector: str) -> dict[str, Any]:
        """Serialize pre-switch restore metadata accepted by both watchdog and Polkit contracts."""
        validate_connector(connector)
        if self.compositor is None or self.compositor not in _COMPOSITOR_TOOLS:
            raise ValueError(f"Unsupported or missing compositor for watchdog record: {self.compositor!r}")
        if not isinstance(self.previous_mode, Mapping):
            raise ValueError("Cannot serialize watchdog record without a valid previous_mode")
        prev = _mode_dict_from_values(
            self.previous_mode.get("width"),
            self.previous_mode.get("height"),
            self.previous_mode.get("refresh_hz"),
        )
        if prev is None:
            raise ValueError(f"Invalid previous_mode for watchdog record: {self.previous_mode!r}")
        record: dict[str, Any] = {
            "connector": connector,
            "compositor": self.compositor,
            "previous_mode": prev,
            "gdctl_vrr": bool(self.gdctl_vrr),
        }
        if self.compositor_output is not None:
            record["compositor_output"] = self.compositor_output
        if self.gdctl_scale is not None:
            record["gdctl_scale"] = self.gdctl_scale
        if self.hyprland_pos is not None:
            record["hyprland_pos"] = self.hyprland_pos
        if self.hyprland_scale is not None:
            record["hyprland_scale"] = self.hyprland_scale
        if self.hyprland_transform is not None:
            record["hyprland_transform"] = self.hyprland_transform
        if self.hyprland_vrr is not None:
            record["hyprland_vrr"] = self.hyprland_vrr
        if self.hyprland_bitdepth is not None:
            record["hyprland_bitdepth"] = self.hyprland_bitdepth
        if self.hyprland_color_management is not None:
            record["hyprland_color_management"] = self.hyprland_color_management
        if self.hyprland_current_format is not None:
            record["hyprland_current_format"] = self.hyprland_current_format
        if self.hyprland_mirror_of is not None:
            record["hyprland_mirror_of"] = self.hyprland_mirror_of
        return validate_mode_switch_record(record)


def mode_switch_result_from_watchdog_dict(entry: Mapping[str, Any]) -> ModeSwitchResult | None:
    """Reconstruct a revertible ModeSwitchResult from a persisted watchdog or Polkit record."""
    validated = validate_mode_switch_entry(entry)
    if validated is None:
        return None
    compositor = str(validated["compositor"])
    port = str(validated["port"])
    raw_output = validated.get("output_name") or validated.get("compositor_output")
    compositor_output = str(raw_output) if isinstance(raw_output, str) else None
    raw_prev = validated.get("previous_mode")
    previous_mode = dict(raw_prev) if isinstance(raw_prev, Mapping) else None
    raw_applied = validated.get("applied_mode")
    applied_mode = dict(raw_applied) if isinstance(raw_applied, Mapping) else None
    applied = bool(validated.get("applied", True))
    uncertain = bool(validated.get("uncertain", False))
    status = "applied" if applied else ("uncertain" if uncertain else "skipped")

    raw_gdctl_scale = validated.get("gdctl_scale")
    gdctl_scale = str(raw_gdctl_scale) if isinstance(raw_gdctl_scale, str) else None
    raw_hypr_pos = validated.get("hyprland_pos")
    hyprland_pos = str(raw_hypr_pos) if isinstance(raw_hypr_pos, str) else None
    raw_hypr_scale = validated.get("hyprland_scale")
    hyprland_scale = str(raw_hypr_scale) if isinstance(raw_hypr_scale, str) else None
    raw_hypr_transform = validated.get("hyprland_transform")
    hyprland_transform = (
        raw_hypr_transform
        if isinstance(raw_hypr_transform, int) and not isinstance(raw_hypr_transform, bool)
        else None
    )
    raw_hypr_vrr = validated.get("hyprland_vrr")
    hyprland_vrr = raw_hypr_vrr if isinstance(raw_hypr_vrr, bool) else None
    raw_hypr_bitdepth = validated.get("hyprland_bitdepth")
    hyprland_bitdepth = (
        raw_hypr_bitdepth
        if isinstance(raw_hypr_bitdepth, int) and not isinstance(raw_hypr_bitdepth, bool)
        else None
    )
    raw_hypr_cm = validated.get("hyprland_color_management")
    hyprland_color_management = str(raw_hypr_cm) if isinstance(raw_hypr_cm, str) else None
    raw_hypr_fmt = validated.get("hyprland_current_format")
    hyprland_current_format = str(raw_hypr_fmt) if isinstance(raw_hypr_fmt, str) else None
    raw_hypr_mirror = validated.get("hyprland_mirror_of")
    hyprland_mirror_of = str(raw_hypr_mirror) if isinstance(raw_hypr_mirror, str) else None

    return ModeSwitchResult(
        applied=applied,
        compositor=compositor,
        previous_mode=previous_mode,
        applied_mode=applied_mode,
        method=_COMPOSITOR_TOOLS.get(compositor),
        message="",
        uncertain=uncertain,
        gdctl_scale=gdctl_scale,
        gdctl_vrr=bool(validated.get("gdctl_vrr", False)),
        port=port,
        compositor_output=compositor_output,
        status=status,
        hyprland_pos=hyprland_pos,
        hyprland_scale=hyprland_scale,
        hyprland_transform=hyprland_transform,
        hyprland_vrr=hyprland_vrr,
        hyprland_bitdepth=hyprland_bitdepth,
        hyprland_color_management=hyprland_color_management,
        hyprland_current_format=hyprland_current_format,
        hyprland_mirror_of=hyprland_mirror_of,
    )


@dataclass(frozen=True)
class _KscreenMode:
    mode_id: str
    width: int
    height: int
    refresh_hz: float
    is_current: bool


@dataclass(frozen=True)
class _HyprlandMonitorState:
    output_name: str
    pos: str
    scale: str
    transform: int | None = None
    vrr: bool | None = None
    bitdepth: int | None = None
    color_management: str | None = None
    current_format: str | None = None
    mirror_of: str | None = None
    mirror_active: bool = False
    unsafe_attribute_reason: str | None = None


@dataclass(frozen=True)
class _CompositorProbeMatch:
    compositor: str
    output_name: str
    raw_output: str
    current_mode: dict[str, Any] | None
    kscreen_modes: tuple[_KscreenMode, ...] = ()
    hyprland_state: _HyprlandMonitorState | None = None
    gdctl_monitors: tuple[str, ...] = ()


def validate_mode_target(raw: Any) -> ModeTarget:
    """Validate a raw mode target mapping into a frozen ModeTarget."""
    if not isinstance(raw, dict):
        raise ValueError("Mode target must be a dict")
    unexpected = set(raw.keys()) - _ALLOWED_MODE_KEYS
    if unexpected:
        bad = ", ".join(sorted(repr(key) for key in unexpected))
        raise ValueError(f"Unexpected mode target key(s): {bad}")

    retrain_only = raw.get("retrain_only", False)
    if not isinstance(retrain_only, bool):
        raise ValueError("retrain_only must be a bool")

    dims: dict[str, int] = {}
    for field_name in ("width", "height"):
        if field_name not in raw:
            raise ValueError(f"Mode target missing required field: {field_name}")
        value = raw[field_name]
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"{field_name} must be an integer")
        if not (_MIN_DIM <= value <= _MAX_DIM):
            raise ValueError(f"{field_name} must be between {_MIN_DIM} and {_MAX_DIM}")
        dims[field_name] = value

    if "refresh_hz" not in raw:
        raise ValueError("Mode target missing required field: refresh_hz")
    raw_hz = raw["refresh_hz"]
    if not isinstance(raw_hz, (int, float)) or isinstance(raw_hz, bool):
        raise ValueError("refresh_hz must be a number")
    try:
        hz = float(raw_hz)
    except OverflowError as exc:
        raise ValueError("refresh_hz must be finite") from exc
    if not math.isfinite(hz) or not (_MIN_REFRESH_HZ <= hz <= _MAX_REFRESH_HZ):
        raise ValueError(f"refresh_hz must be finite and between {_MIN_REFRESH_HZ:.1f} and {_MAX_REFRESH_HZ:.1f}")

    return ModeTarget(
        width=dims["width"],
        height=dims["height"],
        refresh_hz=hz,
        retrain_only=retrain_only,
    )


def _validated_port(connector: str) -> str:
    validate_connector(connector)
    port = extract_connector_suffix(connector)
    if not port or not _SAFE_PORT_RE.fullmatch(port):
        raise ValueError(f"Invalid connector suffix: {port!r}")
    return port


def _validate_output_name(name: Any) -> str | None:
    if not isinstance(name, str):
        return None
    cleaned = name.strip()
    if not cleaned or ".." in cleaned or not _SAFE_OUTPUT_TOKEN_RE.fullmatch(cleaned):
        return None
    return cleaned


def _mode_dict_from_values(width: Any, height: Any, refresh_hz: Any) -> dict[str, Any] | None:
    try:
        validated = validate_mode_target({"width": width, "height": height, "refresh_hz": refresh_hz})
    except ValueError:
        return None
    return {
        "width": validated.width,
        "height": validated.height,
        "refresh_hz": validated.refresh_hz,
    }


def _mode_dict_from_target(target: ModeTarget) -> dict[str, Any]:
    return {
        "width": target.width,
        "height": target.height,
        "refresh_hz": target.refresh_hz,
    }


def _requested_dict_from_target(target: ModeTarget) -> dict[str, Any]:
    return {
        "width": target.width,
        "height": target.height,
        "refresh_hz": target.refresh_hz,
        "retrain_only": target.retrain_only,
    }


def _mode_dict_from_signal(signal: SignalReading | None) -> dict[str, Any] | None:
    if signal is None:
        return None
    return _mode_dict_from_values(signal.width, signal.height, signal.refresh_hz)


def _mode_dict_from_parsed(parsed: Mapping[str, Any]) -> dict[str, Any] | None:
    return _mode_dict_from_values(parsed.get("width"), parsed.get("height"), parsed.get("refresh_hz"))


def _signal_from_compositor(before_signal: SignalReading | None) -> bool:
    if before_signal is None:
        return False
    return bool(before_signal.compositor) or "compositor" in before_signal.sources


def _resolve_previous_mode(
    current_mode: dict[str, Any] | None,
    signal_previous: dict[str, Any] | None,
    before_signal: SignalReading | None,
) -> dict[str, Any] | None:
    if signal_previous is None:
        return current_mode
    if current_mode is None:
        return signal_previous
    if _signal_from_compositor(before_signal):
        return signal_previous
    differs = (
        signal_previous["width"] != current_mode["width"]
        or signal_previous["height"] != current_mode["height"]
        or abs(float(signal_previous["refresh_hz"]) - float(current_mode["refresh_hz"])) > _PRIOR_MODE_DIFF_HZ
    )
    return signal_previous if differs else current_mode


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _resolve_session(
    session_context: SessionContext | None,
    *,
    has_runner: bool,
) -> tuple[SessionContext | None, Mapping[str, str]]:
    if session_context is not None:
        return session_context, session_context.env
    if not has_runner:
        ctx = capture_session_context()
        if ctx is not None:
            return ctx, ctx.env
    return None, os.environ


def _has_graphical_session(env: Mapping[str, str]) -> bool:
    return any(env.get(key, "").strip() for key in _SESSION_ENV_KEYS)


def _effective_timeout(deadline: float | None) -> float | None:
    if deadline is None:
        return _CMD_TIMEOUT
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return min(_CMD_TIMEOUT, remaining)


def _invoke_cmd(
    cmd: list[str],
    *,
    runner: Runner | None,
    drop_to: SessionContext | None = None,
    timeout: float = _CMD_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    if runner is not None:
        return runner(cmd, timeout)
    return _run_subprocess(cmd, timeout, drop_to=drop_to)


def _capture_cmd(
    cmd: list[str],
    *,
    runner: Runner | None,
    drop_to: SessionContext | None = None,
    timeout: float = _CMD_TIMEOUT,
) -> str:
    try:
        completed = _invoke_cmd(cmd, runner=runner, drop_to=drop_to, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0 or not isinstance(completed.stdout, str):
        return ""
    return completed.stdout


def _ordered_compositors(env: Mapping[str, str], *, has_runner: bool) -> list[str]:
    desktop = env.get("XDG_CURRENT_DESKTOP", "").lower()
    wayland = bool(env.get("WAYLAND_DISPLAY", "").strip())
    display = bool(env.get("DISPLAY", "").strip())
    swaysock = bool(env.get("SWAYSOCK", "").strip())
    hyprsig = bool(env.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip())

    priority: list[str] = []
    if "kde" in desktop or "plasma" in desktop:
        priority.append("kde")
    if swaysock or "sway" in desktop:
        priority.append("sway")
    if hyprsig or "hyprland" in desktop:
        priority.append("hyprland")
    if "gnome" in desktop:
        priority.append("gnome")

    wayland_order = ("kde", "sway", "hyprland", "gnome")
    if wayland:
        # Never fall back to xrandr against XWayland when WAYLAND_DISPLAY is active.
        fallbacks: tuple[str, ...] = wayland_order
    elif display:
        fallbacks = ("x11", *wayland_order)
    elif has_runner:
        fallbacks = (*wayland_order, "x11")
    else:
        fallbacks = ()

    for name in fallbacks:
        if name not in priority:
            priority.append(name)
    return priority


def _detect_compositor(
    env: Mapping[str, str],
    *,
    has_runner: bool,
    which: Callable[[str], str | None],
) -> str | None:
    for name in _ordered_compositors(env, has_runner=has_runner):
        if which(_COMPOSITOR_TOOLS[name]) is not None:
            return name
    return None


def _parse_kscreen_output_and_modes(text: str, target: str) -> tuple[str | None, list[_KscreenMode]]:
    if not text or not target:
        return None, []
    plain = _ANSI_RE.sub("", text)
    sections: list[tuple[int, tuple[str, list[str]]]] = []
    current_rank: int | None = None
    current_name = ""
    current_lines: list[str] = []

    for raw_line in plain.splitlines():
        header = _KSCREEN_HEADER_RE.match(raw_line)
        if header:
            if current_rank is not None:
                sections.append((current_rank, (current_name, current_lines)))
            raw_name = header.group(1).rstrip(":,").strip()
            current_rank = _connector_match_rank(raw_name, target)
            current_name = raw_name
            current_lines = [raw_line]
        elif current_rank is not None:
            current_lines.append(raw_line)
    if current_rank is not None:
        sections.append((current_rank, (current_name, current_lines)))

    selected = _select_unique_best_match(sections)
    if selected is None:
        return None, []
    raw_output, lines = selected
    output_name = _validate_output_name(raw_output)
    if output_name is None:
        return None, []

    modes: list[_KscreenMode] = []
    in_modes = False
    for raw_line in lines[1:]:
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low in {"connected", "disconnected", "enabled", "disabled"}:
            in_modes = False
            continue
        if low.startswith("modes:"):
            in_modes = True
            scan = line[6:]
        elif in_modes:
            scan = line
        else:
            continue

        matched_any = False
        for match in _KSCREEN_MODE_RE.finditer(scan):
            matched_any = True
            mode_id = match.group(1)
            width = int(match.group(2))
            height = int(match.group(3))
            refresh_hz = float(match.group(4))
            flags = match.group(5)
            if not mode_id.isascii() or not mode_id.isdigit():
                continue
            if _mode_dict_from_values(width, height, refresh_hz) is None:
                continue
            modes.append(
                _KscreenMode(
                    mode_id=mode_id,
                    width=width,
                    height=height,
                    refresh_hz=refresh_hz,
                    is_current="*" in flags,
                )
            )
        if not matched_any and not low.startswith("modes:") and ":" in line:
            in_modes = False

    return output_name, modes


def _parse_kscreen_modes(text: str, port: str) -> list[_KscreenMode]:
    return _parse_kscreen_output_and_modes(text, port)[1]


def _select_kscreen_mode(
    modes: list[_KscreenMode],
    width: int,
    height: int,
    refresh_hz: float,
) -> _KscreenMode | None:
    candidates = [
        mode
        for mode in modes
        if mode.width == width
        and mode.height == height
        and abs(mode.refresh_hz - refresh_hz) <= _KDE_REFRESH_TOLERANCE_HZ
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda mode: (abs(mode.refresh_hz - refresh_hz), not mode.is_current))
    return candidates[0]


def _extract_sway_output_name(raw: str, target: str) -> tuple[str | None, bool]:
    """Return (validated_output_name, parse_failed) from `swaymsg -t get_outputs` JSON."""
    if not raw or not target:
        return None, False
    try:
        payload = json.loads(raw)
    except (ValueError, TypeError):
        return None, True
    if not isinstance(payload, list):
        return None, True
    matches: list[tuple[int, str]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        rank = _connector_match_rank(name, target)
        if rank is not None:
            matches.append((rank, name))
    matched = _select_unique_best_match(matches)
    return _validate_output_name(matched), False


def _extract_xrandr_output_name(text: str, target: str) -> str | None:
    if not text or not target:
        return None
    matches: list[tuple[int, str]] = []
    for line in text.splitlines():
        if not line or line[0].isspace() or line.startswith("Screen "):
            continue
        header = _XRANDR_HEADER_RE.match(line)
        if not header or header.group(2) == "disconnected":
            continue
        raw_name = header.group(1)
        rank = _connector_match_rank(raw_name, target)
        if rank is not None:
            matches.append((rank, raw_name))
    return _validate_output_name(_select_unique_best_match(matches))


def _sanitize_hypr_pos(pos: str | None) -> str:
    if not isinstance(pos, str):
        return "auto"
    match = _SAFE_HYPR_POS_RE.fullmatch(pos)
    if match is None:
        return "auto"
    if (
        match.group(1) is not None
        and match.group(2) is not None
        and (abs(int(match.group(1))) > _MAX_HYPR_POS or abs(int(match.group(2))) > _MAX_HYPR_POS)
    ):
        return "auto"
    return pos


def _sanitize_hypr_scale(scale: str | None) -> str:
    if not isinstance(scale, str) or scale == "auto":
        return "auto"
    if not _SAFE_DECIMAL_RE.fullmatch(scale):
        return "auto"
    try:
        val = float(scale)
    except ValueError:
        return "auto"
    if not math.isfinite(val) or not (0.1 <= val <= 10.0):
        return "auto"
    return scale


def _extract_hyprland_state(raw: str, target: str) -> tuple[_HyprlandMonitorState | None, bool]:
    """Return (matched_state, parse_failed) from `hyprctl monitors all -j` JSON."""
    if not raw or not target:
        return None, False
    try:
        monitors = json.loads(raw)
    except (ValueError, TypeError):
        return None, True
    if not isinstance(monitors, list):
        return None, True

    matches: list[tuple[int, dict[str, Any]]] = []
    for entry in monitors:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        rank = _connector_match_rank(name, target)
        if rank is not None:
            matches.append((rank, entry))
    selected = _select_unique_best_match(matches)
    if selected is None:
        return None, False

    output_name = _validate_output_name(selected.get("name"))
    if output_name is None:
        return None, False

    pos = "auto"
    x_pos, y_pos = selected.get("x"), selected.get("y")
    if (
        isinstance(x_pos, int)
        and not isinstance(x_pos, bool)
        and isinstance(y_pos, int)
        and not isinstance(y_pos, bool)
        and abs(x_pos) <= _MAX_HYPR_POS
        and abs(y_pos) <= _MAX_HYPR_POS
    ):
        pos = f"{x_pos}x{y_pos}"

    scale_str = "auto"
    scale = selected.get("scale")
    if isinstance(scale, (int, float)) and not isinstance(scale, bool):
        scale_f = float(scale)
        if math.isfinite(scale_f) and 0.1 <= scale_f <= 10.0:
            candidate_scale = str(int(scale_f)) if scale_f.is_integer() else f"{scale_f:.4g}"
            if _SAFE_DECIMAL_RE.fullmatch(candidate_scale):
                scale_str = candidate_scale

    transform: int | None = None
    unsafe_reason: str | None = None
    if selected.get("transform") is not None:
        raw_transform = selected["transform"]
        if isinstance(raw_transform, int) and not isinstance(raw_transform, bool) and 0 <= raw_transform <= 7:
            transform = raw_transform
        else:
            unsafe_reason = f"Unsupported Hyprland transform {raw_transform!r} on {output_name}; switch mode manually."

    vrr: bool | None = None
    if selected.get("vrr") is not None:
        raw_vrr = selected["vrr"]
        if isinstance(raw_vrr, bool):
            vrr = raw_vrr
        elif isinstance(raw_vrr, int) and raw_vrr in (0, 1):
            vrr = bool(raw_vrr)

    current_format: str | None = None
    bitdepth: int | None = None
    raw_fmt = selected.get("currentFormat")
    if isinstance(raw_fmt, str) and raw_fmt.strip():
        fmt_clean = raw_fmt.strip()
        current_format = _validate_output_name(fmt_clean)
        fmt_upper = fmt_clean.upper()
        if "2101010" in fmt_upper or "16161616" in fmt_upper:
            bitdepth = 10
        elif "8888" in fmt_upper:
            bitdepth = 8

    color_management: str | None = None
    raw_cm = selected.get("colorManagementPreset")
    if isinstance(raw_cm, str) and raw_cm.strip():
        cm_clean = raw_cm.strip()
        valid_cm = _validate_output_name(cm_clean)
        if valid_cm is not None:
            color_management = valid_cm
        elif unsafe_reason is None:
            unsafe_reason = (
                f"Unsupported Hyprland colorManagementPreset {cm_clean!r} on {output_name}; switch mode manually."
            )

    mirror_of: str | None = None
    mirror_active = False
    raw_mirror = selected.get("mirrorOf")
    if isinstance(raw_mirror, str) and raw_mirror.strip():
        mirror_clean = raw_mirror.strip()
        mirror_of = _validate_output_name(mirror_clean)
        if mirror_clean.lower() != "none":
            mirror_active = True

    return (
        _HyprlandMonitorState(
            output_name=output_name,
            pos=pos,
            scale=scale_str,
            transform=transform,
            vrr=vrr,
            bitdepth=bitdepth,
            color_management=color_management,
            current_format=current_format,
            mirror_of=mirror_of,
            mirror_active=mirror_active,
            unsafe_attribute_reason=unsafe_reason,
        ),
        False,
    )


def _hyprland_pos_and_scale(raw: str, port: str) -> tuple[str, str]:
    state, _parse_failed = _extract_hyprland_state(raw, port)
    if state is None:
        return "auto", "auto"
    return state.pos, state.scale


def _build_hyprland_monitor_spec(
    output_name: str,
    width: int,
    height: int,
    refresh_hz: float,
    *,
    pos: str | None = None,
    scale: str | None = None,
    transform: int | None = None,
    vrr: bool | None = None,
    bitdepth: int | None = None,
    color_management: str | None = None,
) -> str:
    safe_pos = _sanitize_hypr_pos(pos)
    safe_scale = _sanitize_hypr_scale(scale)
    parts = [output_name, f"{width}x{height}@{refresh_hz:.2f}", safe_pos, safe_scale]
    if isinstance(transform, int) and not isinstance(transform, bool) and 1 <= transform <= 7:
        parts.extend(["transform", str(transform)])
    if isinstance(bitdepth, int) and not isinstance(bitdepth, bool) and bitdepth == 10:
        parts.extend(["bitdepth", "10"])
    safe_cm = _validate_output_name(color_management)
    if safe_cm is not None and safe_cm.lower() not in _HYPR_DEFAULT_CM_PRESETS:
        parts.extend(["cm", safe_cm])
    if vrr is True:
        parts.extend(["vrr", "1"])
    return ",".join(parts)


def _format_gdctl_scale(raw_val: str) -> str | None:
    try:
        scale_val = float(raw_val)
    except ValueError:
        return None
    if not math.isfinite(scale_val) or not (0.5 <= scale_val <= 4.0):
        return None
    formatted = str(int(scale_val)) if scale_val.is_integer() else f"{scale_val:.4g}"
    return formatted if _SAFE_DECIMAL_RE.fullmatch(formatted) else None


def _parse_gdctl_monitor_names(show_out: str) -> list[str]:
    if not show_out:
        return []
    plain = _ANSI_RE.sub("", show_out)
    names: list[str] = []
    for raw_line in plain.splitlines():
        line = _TREE_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(("logical monitors:", "logical monitor")):
            break
        mon_match = re.match(r"^Monitor\s+(\S+)(?:\s|$)", line)
        if mon_match:
            raw_name = mon_match.group(1).rstrip(":,").strip()
            if raw_name and raw_name not in names:
                names.append(raw_name)
    return names


def _parse_gdctl_state(
    show_out: str,
    connector: str | None = None,
) -> tuple[str | None, bool, str | None, str | None]:
    """Return (scale_str, current_vrr, transform, color_mode) from gdctl show."""
    if not show_out:
        return None, False, None, None
    plain = _ANSI_RE.sub("", show_out)

    monitor_blocks: list[tuple[str, list[str]]] = []
    logical_blocks: list[list[str]] = []
    unsectioned_lines: list[str] = []
    in_logical_section = False
    cur_mon_name: str | None = None
    cur_mon_lines: list[str] = []
    cur_log_lines: list[str] | None = None

    def _flush_mon() -> None:
        nonlocal cur_mon_name, cur_mon_lines
        if cur_mon_name is not None:
            monitor_blocks.append((cur_mon_name, cur_mon_lines))
        cur_mon_name = None
        cur_mon_lines = []

    def _flush_log() -> None:
        nonlocal cur_log_lines
        if cur_log_lines is not None:
            logical_blocks.append(cur_log_lines)
        cur_log_lines = None

    for raw_line in plain.splitlines():
        line = _TREE_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith("logical monitors:"):
            _flush_mon()
            _flush_log()
            in_logical_section = True
            continue
        if low.startswith("logical monitor"):
            _flush_mon()
            _flush_log()
            in_logical_section = True
            cur_log_lines = [line]
            continue
        mon_match = re.match(r"^Monitor\s+(\S+)(?:\s|$)", line)
        if not in_logical_section and mon_match:
            _flush_mon()
            cur_mon_name = mon_match.group(1).rstrip(":,").strip()
            cur_mon_lines = [line]
            continue
        if cur_log_lines is not None:
            cur_log_lines.append(line)
        elif cur_mon_name is not None:
            cur_mon_lines.append(line)
        elif not in_logical_section:
            unsectioned_lines.append(line)

    _flush_mon()
    _flush_log()

    selected_mon_blocks: list[list[str]]
    selected_log_blocks: list[list[str]]
    if connector is not None:
        mon_matches: list[tuple[int, list[str]]] = []
        for mon_name, lines in monitor_blocks:
            rank = _connector_match_rank(mon_name, connector)
            if rank is not None:
                mon_matches.append((rank, lines))
        best_mon = _select_unique_best_match(mon_matches)
        selected_mon_blocks = [best_mon] if best_mon is not None else []

        log_matches: list[tuple[int, list[str]]] = []
        for block in logical_blocks:
            block_rank: int | None = None
            for line in block[1:]:
                tokens = line.split()
                mon_tok = tokens[0] if tokens else ""
                if mon_tok.lower() == "monitor" and len(tokens) >= 2:
                    mon_tok = tokens[1]
                rank = _connector_match_rank(mon_tok.rstrip(":,"), connector)
                if rank is not None and (block_rank is None or rank < block_rank):
                    block_rank = rank
            if block_rank is not None:
                log_matches.append((block_rank, block))
        best_log = _select_unique_best_match(log_matches)
        if best_log is not None:
            selected_log_blocks = [best_log]
        elif len(logical_blocks) == 1 and len(monitor_blocks) <= 1:
            selected_log_blocks = [logical_blocks[0]]
        else:
            selected_log_blocks = []
    else:
        selected_mon_blocks = [lines for _, lines in monitor_blocks]
        if unsectioned_lines:
            selected_mon_blocks.append(["", *unsectioned_lines])
        selected_log_blocks = logical_blocks

    logical_scale: str | None = None
    monitor_scale: str | None = None
    current_vrr = False
    transform: str | None = None
    color_mode: str | None = None

    def _update_transform(raw_val: str) -> None:
        nonlocal transform
        val = raw_val.strip().rstrip(",;.")
        if val and (transform is None or transform in _SAFE_GDCTL_TRANSFORMS):
            transform = val

    def _update_color_mode(raw_val: str) -> None:
        nonlocal color_mode
        val = raw_val.strip().rstrip(",;.")
        if val and (color_mode is None or color_mode in _SAFE_GDCTL_COLOR_MODES):
            color_mode = val

    def _update_hdr(raw_val: str) -> None:
        nonlocal color_mode
        val = raw_val.strip().rstrip(",;.")
        if val in {"on", "enabled", "yes", "true", "1", "hdr", "bt2100", "bt.2100", "hlg", "hdr10", "pq"}:
            hdr_val = "hdr" if val in {"on", "enabled", "yes", "true", "1"} else val
            if color_mode is None or color_mode in _SAFE_GDCTL_COLOR_MODES:
                color_mode = hdr_val
        elif val in {"off", "disabled", "no", "false", "0", "sdr", "default"} and color_mode is None:
            color_mode = "sdr"

    for block in selected_mon_blocks:
        expect_current_mode = False
        last_mode_vrr: bool | None = None
        for line in block[1:]:
            low = line.lower()
            if low.startswith("current mode"):
                mode_m = _GDCTL_MODE_TOKEN_RE.search(line)
                if mode_m:
                    if mode_m.group(4):
                        current_vrr = True
                    expect_current_mode = False
                else:
                    expect_current_mode = True
                last_mode_vrr = None
                continue
            if expect_current_mode:
                expect_current_mode = False
                mode_m = _GDCTL_MODE_TOKEN_RE.search(line)
                if mode_m:
                    if mode_m.group(4):
                        current_vrr = True
                    continue
                if "+vrr" in low:
                    current_vrr = True
                    continue

            mode_m = _GDCTL_MODE_TOKEN_RE.search(line)
            if mode_m:
                has_vrr = bool(mode_m.group(4))
                last_mode_vrr = has_vrr
                tail = line[mode_m.end() :].lower()
                if has_vrr and (
                    "is-current" in tail
                    or "(current" in tail
                    or "[current" in tail
                    or " current" in tail
                    or "*" in tail
                ):
                    current_vrr = True
                continue

            if re.match(r"^is-current\s*(?:=>|[:=])\s*true\b", low):
                if last_mode_vrr:
                    current_vrr = True
                continue

            scale_m = re.search(r"\bscale\s*[:=]\s*(\d+(?:\.\d+)?)\b", low)
            if scale_m and monitor_scale is None:
                parsed_scale = _format_gdctl_scale(scale_m.group(1))
                if parsed_scale is not None:
                    monitor_scale = parsed_scale

            trans_m = re.search(r"\btransform\s*[:=]\s*([^\s,;]+)", low)
            if trans_m:
                _update_transform(trans_m.group(1))

            color_m = re.search(r"\bcolor[\s_-]*mode\s*[:=]\s*([^\s,;]+)", low)
            if color_m:
                _update_color_mode(color_m.group(1))

            hdr_m = re.search(r"\bhdr\s*[:=]\s*([^\s,;]+)", low)
            if hdr_m:
                _update_hdr(hdr_m.group(1))

    for block in selected_log_blocks:
        for line in block:
            low = line.lower()
            scale_m = re.search(r"\bscale\s*[:=]\s*(\d+(?:\.\d+)?)\b", low)
            if scale_m and logical_scale is None:
                parsed_scale = _format_gdctl_scale(scale_m.group(1))
                if parsed_scale is not None:
                    logical_scale = parsed_scale

            trans_m = re.search(r"\btransform\s*[:=]\s*([^\s,;]+)", low)
            if trans_m:
                _update_transform(trans_m.group(1))

            color_m = re.search(r"\bcolor[\s_-]*mode\s*[:=]\s*([^\s,;]+)", low)
            if color_m:
                _update_color_mode(color_m.group(1))

            hdr_m = re.search(r"\bhdr\s*[:=]\s*([^\s,;]+)", low)
            if hdr_m:
                _update_hdr(hdr_m.group(1))

    scale_str = logical_scale if logical_scale is not None else monitor_scale
    return scale_str, current_vrr, transform, color_mode


def _find_gdctl_mode_token(
    show_out: str,
    width: int,
    height: int,
    refresh_hz: float,
    *,
    prefer_vrr: bool = False,
) -> str | None:
    if not show_out:
        return None
    plain = _ANSI_RE.sub("", show_out)
    candidates: list[tuple[bool, float, str]] = []
    for raw_line in plain.splitlines():
        line = _TREE_PREFIX_RE.sub("", raw_line).strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(("logical monitors:", "logical monitor")):
            break
        for match in _GDCTL_MODE_TOKEN_RE.finditer(line):
            token = match.group(0)
            if not _SAFE_GDCTL_MODE_RE.fullmatch(token):
                continue
            mw = int(match.group(1))
            mh = int(match.group(2))
            mhz = float(match.group(3))
            if mw != width or mh != height or not math.isfinite(mhz):
                continue
            delta = abs(mhz - refresh_hz)
            if delta <= _GNOME_REFRESH_TOLERANCE_HZ:
                has_vrr = bool(match.group(4))
                candidates.append((has_vrr != prefer_vrr, delta, token))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][2]


def _query_gdctl_show(
    *,
    runner: Runner | None,
    drop_to: SessionContext | None,
    deadline: float | None,
) -> str:
    for cmd in (["gdctl", "show", "-m"], ["gdctl", "show"]):
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return ""
        out = _capture_cmd(cmd, runner=runner, drop_to=drop_to, timeout=cmd_timeout)
        if out.strip():
            return out
    return ""


def _query_xrandr(
    *,
    runner: Runner | None,
    drop_to: SessionContext | None,
    deadline: float | None,
) -> str:
    for cmd in (["xrandr", "--verbose"], ["xrandr", "--query"]):
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return ""
        out = _capture_cmd(cmd, runner=runner, drop_to=drop_to, timeout=cmd_timeout)
        if out.strip():
            return out
    return ""


def _probe_single_compositor(
    compositor: str,
    connector: str,
    *,
    runner: Runner | None,
    drop_to: SessionContext | None,
    deadline: float | None,
) -> tuple[_CompositorProbeMatch | None, bool]:
    """Query one compositor for `connector`; return (match, parse_failed)."""
    if compositor == "kde":
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return None, False
        raw = _capture_cmd(["kscreen-doctor", "-o"], runner=runner, drop_to=drop_to, timeout=cmd_timeout)
        if not raw.strip():
            return None, False
        output_name, modes = _parse_kscreen_output_and_modes(raw, connector)
        if output_name is None:
            return None, False
        current_mode = _mode_dict_from_parsed(parse_kscreen_output(raw, connector))
        if current_mode is None:
            cur = next((mode for mode in modes if mode.is_current), None)
            if cur is not None:
                current_mode = _mode_dict_from_values(cur.width, cur.height, cur.refresh_hz)
        return (
            _CompositorProbeMatch(
                compositor="kde",
                output_name=output_name,
                raw_output=raw,
                current_mode=current_mode,
                kscreen_modes=tuple(modes),
            ),
            False,
        )

    if compositor == "sway":
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return None, False
        raw = _capture_cmd(["swaymsg", "-t", "get_outputs"], runner=runner, drop_to=drop_to, timeout=cmd_timeout)
        if not raw.strip():
            return None, False
        output_name, parse_failed = _extract_sway_output_name(raw, connector)
        if output_name is None:
            return None, parse_failed
        current_mode = _mode_dict_from_parsed(parse_sway_outputs(raw, connector))
        return (
            _CompositorProbeMatch(
                compositor="sway",
                output_name=output_name,
                raw_output=raw,
                current_mode=current_mode,
            ),
            False,
        )

    if compositor == "hyprland":
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return None, False
        raw = _capture_cmd(["hyprctl", "monitors", "all", "-j"], runner=runner, drop_to=drop_to, timeout=cmd_timeout)
        if not raw.strip():
            return None, False
        hypr_state, parse_failed = _extract_hyprland_state(raw, connector)
        if hypr_state is None:
            return None, parse_failed
        current_mode = _mode_dict_from_parsed(parse_hyprctl_monitors(raw, connector))
        return (
            _CompositorProbeMatch(
                compositor="hyprland",
                output_name=hypr_state.output_name,
                raw_output=raw,
                current_mode=current_mode,
                hyprland_state=hypr_state,
            ),
            False,
        )

    if compositor == "x11":
        raw = _query_xrandr(runner=runner, drop_to=drop_to, deadline=deadline)
        if not raw.strip():
            return None, False
        output_name = _extract_xrandr_output_name(raw, connector)
        if output_name is None:
            return None, False
        current_mode = _mode_dict_from_parsed(parse_xrandr_output(raw, connector))
        return (
            _CompositorProbeMatch(
                compositor="x11",
                output_name=output_name,
                raw_output=raw,
                current_mode=current_mode,
            ),
            False,
        )

    if compositor == "gnome":
        raw = _query_gdctl_show(runner=runner, drop_to=drop_to, deadline=deadline)
        if not raw.strip():
            return None, False
        monitors = _parse_gdctl_monitor_names(raw)
        matches: list[tuple[int, str]] = []
        for mon_name in monitors:
            rank = _connector_match_rank(mon_name, connector)
            if rank is not None:
                matches.append((rank, mon_name))
        output_name = _validate_output_name(_select_unique_best_match(matches))
        if output_name is None:
            return None, False
        current_mode = _mode_dict_from_parsed(parse_gdctl_output(raw, connector))
        return (
            _CompositorProbeMatch(
                compositor="gnome",
                output_name=output_name,
                raw_output=raw,
                current_mode=current_mode,
                gdctl_monitors=tuple(monitors),
            ),
            False,
        )

    return None, False


def _build_mode_command(
    compositor: str,
    output_name: str,
    mode: Mapping[str, Any],
    *,
    kscreen_mode_id: str | None = None,
    gdctl_token: str | None = None,
    gdctl_scale: str | None = None,
    hyprland_pos: str | None = None,
    hyprland_scale: str | None = None,
    hyprland_transform: int | None = None,
    hyprland_vrr: bool | None = None,
    hyprland_bitdepth: int | None = None,
    hyprland_color_management: str | None = None,
) -> list[str]:
    width = int(mode["width"])
    height = int(mode["height"])
    refresh_hz = float(mode["refresh_hz"])
    if compositor == "kde":
        if not kscreen_mode_id or not kscreen_mode_id.isascii() or not kscreen_mode_id.isdigit():
            raise ValueError("KDE mode command requires a numeric mode_id")
        return ["kscreen-doctor", f"output.{output_name}.mode.{kscreen_mode_id}"]
    if compositor == "sway":
        return ["swaymsg", "output", output_name, "mode", f"{width}x{height}@{refresh_hz:.3f}Hz"]
    if compositor == "hyprland":
        spec = _build_hyprland_monitor_spec(
            output_name,
            width,
            height,
            refresh_hz,
            pos=hyprland_pos,
            scale=hyprland_scale,
            transform=hyprland_transform,
            vrr=hyprland_vrr,
            bitdepth=hyprland_bitdepth,
            color_management=hyprland_color_management,
        )
        return ["hyprctl", "keyword", "monitor", spec]
    if compositor == "x11":
        return [
            "xrandr",
            "--output",
            output_name,
            "--mode",
            f"{width}x{height}",
            "--rate",
            f"{refresh_hz:.2f}",
        ]
    if compositor == "gnome":
        if not gdctl_token or not _SAFE_GDCTL_MODE_RE.fullmatch(gdctl_token):
            raise ValueError("GNOME mode command requires a validated gdctl mode token")
        cmd = ["gdctl", "set", "--logical-monitor", "--primary", "--monitor", output_name, "--mode", gdctl_token]
        if gdctl_scale is not None and _SAFE_DECIMAL_RE.fullmatch(gdctl_scale):
            cmd.extend(["--scale", gdctl_scale])
        return cmd
    raise ValueError(f"Unsupported compositor: {compositor!r}")


def _xrandr_stderr_failed(completed: subprocess.CompletedProcess[str]) -> bool:
    stderr = completed.stderr if isinstance(completed.stderr, str) else ""
    low = stderr.lower()
    return any(needle in low for needle in _XRANDR_ERROR_SUBSTRINGS)


def _failure_detail(completed: subprocess.CompletedProcess[str]) -> str:
    raw = completed.stderr if isinstance(completed.stderr, str) else ""
    if not raw.strip() and isinstance(completed.stdout, str):
        raw = completed.stdout
    cleaned = " ".join(raw.strip().split())
    if not cleaned:
        return f"exit code {completed.returncode}"
    return cleaned[:_MAX_STDERR_LEN]


def _run_mode_command(
    cmd: list[str],
    *,
    connector: str,
    compositor: str,
    port: str,
    compositor_output: str,
    requested: dict[str, Any],
    previous_mode: dict[str, Any],
    applied_mode: dict[str, Any],
    runner: Runner | None,
    drop_to: SessionContext | None,
    timeout: float,
    pre_record_hook: Callable[[dict[str, Any]], None] | None = None,
    post_clear_hook: Callable[[], None] | None = None,
    gdctl_scale: str | None = None,
    gdctl_vrr: bool = False,
    hyprland_pos: str | None = None,
    hyprland_scale: str | None = None,
    hyprland_transform: int | None = None,
    hyprland_vrr: bool | None = None,
    hyprland_bitdepth: int | None = None,
    hyprland_color_management: str | None = None,
    hyprland_current_format: str | None = None,
    hyprland_mirror_of: str | None = None,
) -> ModeSwitchResult:
    tool = _COMPOSITOR_TOOLS[compositor]
    if pre_record_hook is not None:
        pending_result = ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=previous_mode,
            applied_mode=applied_mode,
            method=tool,
            uncertain=True,
            gdctl_scale=gdctl_scale,
            gdctl_vrr=gdctl_vrr,
            port=port,
            compositor_output=compositor_output,
            requested=requested,
            status="uncertain",
            hyprland_pos=hyprland_pos,
            hyprland_scale=hyprland_scale,
            hyprland_transform=hyprland_transform,
            hyprland_vrr=hyprland_vrr,
            hyprland_bitdepth=hyprland_bitdepth,
            hyprland_color_management=hyprland_color_management,
            hyprland_current_format=hyprland_current_format,
            hyprland_mirror_of=hyprland_mirror_of,
        )
        try:
            pre_record_hook(pending_result.to_watchdog_dict(connector))
        except Exception as exc:
            return ModeSwitchResult(
                applied=False,
                compositor=compositor,
                previous_mode=previous_mode,
                method=tool,
                message=f"Failed to record pre-switch rollback state: {exc}",
                port=port,
                compositor_output=compositor_output,
                requested=requested,
                status="failed",
                gdctl_scale=gdctl_scale,
                gdctl_vrr=gdctl_vrr,
                hyprland_pos=hyprland_pos,
                hyprland_scale=hyprland_scale,
                hyprland_transform=hyprland_transform,
                hyprland_vrr=hyprland_vrr,
                hyprland_bitdepth=hyprland_bitdepth,
                hyprland_color_management=hyprland_color_management,
                hyprland_current_format=hyprland_current_format,
                hyprland_mirror_of=hyprland_mirror_of,
            )

    try:
        completed = _invoke_cmd(cmd, runner=runner, drop_to=drop_to, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        return ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=previous_mode,
            method=tool,
            message=f"Timed out running {tool}: {exc}",
            uncertain=True,
            gdctl_scale=gdctl_scale,
            gdctl_vrr=gdctl_vrr,
            port=port,
            compositor_output=compositor_output,
            requested=requested,
            status="uncertain",
            hyprland_pos=hyprland_pos,
            hyprland_scale=hyprland_scale,
            hyprland_transform=hyprland_transform,
            hyprland_vrr=hyprland_vrr,
            hyprland_bitdepth=hyprland_bitdepth,
            hyprland_color_management=hyprland_color_management,
            hyprland_current_format=hyprland_current_format,
            hyprland_mirror_of=hyprland_mirror_of,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if post_clear_hook is not None:
            with suppress(Exception):
                post_clear_hook()
        return ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=previous_mode,
            method=tool,
            message=f"Failed to run {tool}: {exc}",
            port=port,
            compositor_output=compositor_output,
            requested=requested,
            status="failed",
        )
    if completed.returncode != 0 or (compositor == "x11" and _xrandr_stderr_failed(completed)):
        if post_clear_hook is not None:
            with suppress(Exception):
                post_clear_hook()
        return ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=previous_mode,
            method=tool,
            message=f"{tool} failed: {_failure_detail(completed)}",
            port=port,
            compositor_output=compositor_output,
            requested=requested,
            status="failed",
        )
    return ModeSwitchResult(
        applied=True,
        compositor=compositor,
        previous_mode=previous_mode,
        applied_mode=applied_mode,
        method=tool,
        message=(
            f"Switched to {applied_mode['width']}x{applied_mode['height']}"
            f"@{applied_mode['refresh_hz']:.2f} Hz via {tool}."
        ),
        gdctl_scale=gdctl_scale,
        gdctl_vrr=gdctl_vrr,
        port=port,
        compositor_output=compositor_output,
        requested=requested,
        status="applied",
        hyprland_pos=hyprland_pos,
        hyprland_scale=hyprland_scale,
        hyprland_transform=hyprland_transform,
        hyprland_vrr=hyprland_vrr,
        hyprland_bitdepth=hyprland_bitdepth,
        hyprland_color_management=hyprland_color_management,
        hyprland_current_format=hyprland_current_format,
        hyprland_mirror_of=hyprland_mirror_of,
    )


def apply_compositor_mode(
    connector: str,
    target: ModeTarget,
    *,
    session_context: SessionContext | None = None,
    before_signal: SignalReading | None = None,
    runner: Runner | None = None,
    which: Callable[[str], str | None] = shutil.which,
    drm_base: str = "/sys/class/drm",
    timeout: float | None = None,
    pre_record_hook: Callable[[dict[str, Any]], None] | None = None,
    post_clear_hook: Callable[[], None] | None = None,
) -> ModeSwitchResult:
    """Switch the active compositor output to target (or re-apply current mode to retrain)."""
    port = _validated_port(connector)
    if not isinstance(target, ModeTarget):
        raise ValueError(f"target must be a ModeTarget, got {type(target).__name__}")
    validated_target = validate_mode_target(
        {
            "width": target.width,
            "height": target.height,
            "refresh_hz": target.refresh_hz,
            "retrain_only": target.retrain_only,
        }
    )
    requested_mode = _requested_dict_from_target(validated_target)
    signal_previous = _mode_dict_from_signal(before_signal)

    deadline: float | None = None
    if timeout is not None:
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout):
            raise ValueError("timeout must be a finite number")
        if timeout <= 0:
            return ModeSwitchResult(
                applied=False,
                previous_mode=signal_previous,
                message="Insufficient remaining trial time for compositor mode switch.",
                port=port,
                requested=requested_mode,
                status="skipped",
            )
        deadline = time.monotonic() + float(timeout)

    ctx, env = _resolve_session(session_context, has_runner=runner is not None)
    if runner is None:
        if _is_root() and (ctx is None or ctx.uid <= 0 or ctx.gid <= 0):
            return ModeSwitchResult(
                applied=False,
                previous_mode=signal_previous,
                message="Refusing to invoke compositor tools as root without a desktop session context.",
                port=port,
                requested=requested_mode,
                status="skipped",
            )
        if not _has_graphical_session(env):
            return ModeSwitchResult(
                applied=False,
                previous_mode=signal_previous,
                message="No active graphical session environment available.",
                port=port,
                requested=requested_mode,
                status="skipped",
            )

    if (runner is None or drm_base != "/sys/class/drm") and _suffix_ambiguous_across_cards(connector, drm_base):
        return ModeSwitchResult(
            applied=False,
            previous_mode=signal_previous,
            message=(
                f"Connector suffix {port} is connected on multiple GPUs; "
                "skipping automatic mode switch to avoid targeting the wrong display."
            ),
            port=port,
            requested=requested_mode,
            status="skipped",
        )

    candidates = [
        name
        for name in _ordered_compositors(env, has_runner=runner is not None)
        if which(_COMPOSITOR_TOOLS[name]) is not None
    ]
    if not candidates:
        return ModeSwitchResult(
            applied=False,
            previous_mode=signal_previous,
            message="No supported compositor mode-switch tool found.",
            port=port,
            requested=requested_mode,
            status="skipped",
        )

    probe: _CompositorProbeMatch | None = None
    parse_failed_compositor: str | None = None
    for candidate in candidates:
        if _effective_timeout(deadline) is None:
            return ModeSwitchResult(
                applied=False,
                previous_mode=signal_previous,
                message="Insufficient remaining trial time for compositor mode switch.",
                port=port,
                requested=requested_mode,
                status="skipped",
            )
        probe, parse_failed = _probe_single_compositor(
            candidate,
            connector,
            runner=runner,
            drop_to=ctx,
            deadline=deadline,
        )
        if probe is not None:
            break
        if parse_failed and parse_failed_compositor is None:
            parse_failed_compositor = candidate

    if probe is None:
        if parse_failed_compositor is not None and len(candidates) == 1:
            tool = _COMPOSITOR_TOOLS[parse_failed_compositor]
            return ModeSwitchResult(
                applied=False,
                compositor=parse_failed_compositor,
                previous_mode=signal_previous,
                method=tool,
                message=f"Failed to parse {tool} output for {port}.",
                port=port,
                requested=requested_mode,
                status="failed",
            )
        if len(candidates) == 1:
            only = candidates[0]
            tool = _COMPOSITOR_TOOLS[only]
            return ModeSwitchResult(
                applied=False,
                compositor=only,
                previous_mode=signal_previous,
                method=tool,
                message=f"Output {port} not found in {tool} query output.",
                port=port,
                requested=requested_mode,
                status="skipped",
            )
        return ModeSwitchResult(
            applied=False,
            previous_mode=signal_previous,
            message=f"No running compositor reported output {port}.",
            port=port,
            requested=requested_mode,
            status="skipped",
        )

    compositor = probe.compositor
    tool = _COMPOSITOR_TOOLS[compositor]
    output_name = probe.output_name
    current_mode = probe.current_mode
    previous_mode = _resolve_previous_mode(current_mode, signal_previous, before_signal)
    if previous_mode is None:
        return ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=None,
            method=tool,
            message=f"No active prior mode detected on {output_name}; refusing to switch without a rollback target.",
            port=port,
            compositor_output=output_name,
            requested=requested_mode,
            status="skipped",
        )

    desired = (current_mode or signal_previous) if validated_target.retrain_only else _mode_dict_from_target(
        validated_target
    )
    assert desired is not None

    gdctl_scale: str | None = None
    gdctl_vrr = False
    hyprland_pos: str | None = None
    hyprland_scale: str | None = None
    hyprland_transform: int | None = None
    hyprland_vrr: bool | None = None
    hyprland_bitdepth: int | None = None
    hyprland_color_management: str | None = None
    hyprland_current_format: str | None = None
    hyprland_mirror_of: str | None = None

    if compositor == "kde":
        modes = list(probe.kscreen_modes)
        if validated_target.retrain_only:
            chosen = next((mode for mode in modes if mode.is_current), None)
            if chosen is None:
                return ModeSwitchResult(
                    applied=False,
                    compositor="kde",
                    previous_mode=previous_mode,
                    method="kscreen-doctor",
                    message=f"No current mode ID found for {output_name} to retrain.",
                    port=port,
                    compositor_output=output_name,
                    requested=requested_mode,
                    status="skipped",
                )
        else:
            chosen = _select_kscreen_mode(
                modes,
                desired["width"],
                desired["height"],
                desired["refresh_hz"],
            )
            if chosen is None:
                return ModeSwitchResult(
                    applied=False,
                    compositor="kde",
                    previous_mode=previous_mode,
                    method="kscreen-doctor",
                    message=(
                        f"No matching mode for {desired['width']}x{desired['height']}"
                        f"@{desired['refresh_hz']:.2f} Hz found on {output_name}."
                    ),
                    port=port,
                    compositor_output=output_name,
                    requested=requested_mode,
                    status="skipped",
                )
        applied_mode = {
            "width": chosen.width,
            "height": chosen.height,
            "refresh_hz": chosen.refresh_hz,
        }
        cmd = _build_mode_command("kde", output_name, applied_mode, kscreen_mode_id=chosen.mode_id)
    elif compositor == "sway":
        applied_mode = dict(desired)
        cmd = _build_mode_command("sway", output_name, applied_mode)
    elif compositor == "hyprland":
        hypr_state = probe.hyprland_state
        assert hypr_state is not None
        hyprland_pos = hypr_state.pos
        hyprland_scale = hypr_state.scale
        hyprland_transform = hypr_state.transform
        hyprland_vrr = hypr_state.vrr
        hyprland_bitdepth = hypr_state.bitdepth
        hyprland_color_management = hypr_state.color_management
        hyprland_current_format = hypr_state.current_format
        hyprland_mirror_of = hypr_state.mirror_of
        if hypr_state.mirror_active or hypr_state.unsafe_attribute_reason is not None:
            reason = (
                hypr_state.unsafe_attribute_reason
                if hypr_state.unsafe_attribute_reason is not None
                else f"Output {output_name} is mirrored in Hyprland; switch mode manually."
            )
            return ModeSwitchResult(
                applied=False,
                compositor="hyprland",
                previous_mode=previous_mode,
                method="hyprctl",
                message=reason,
                port=port,
                compositor_output=output_name,
                requested=requested_mode,
                status="skipped",
                hyprland_pos=hyprland_pos,
                hyprland_scale=hyprland_scale,
                hyprland_transform=hyprland_transform,
                hyprland_vrr=hyprland_vrr,
                hyprland_bitdepth=hyprland_bitdepth,
                hyprland_color_management=hyprland_color_management,
                hyprland_current_format=hyprland_current_format,
                hyprland_mirror_of=hyprland_mirror_of,
            )
        applied_mode = dict(desired)
        cmd = _build_mode_command(
            "hyprland",
            output_name,
            applied_mode,
            hyprland_pos=hyprland_pos,
            hyprland_scale=hyprland_scale,
            hyprland_transform=hyprland_transform,
            hyprland_vrr=hyprland_vrr,
            hyprland_bitdepth=hyprland_bitdepth,
            hyprland_color_management=hyprland_color_management,
        )
    elif compositor == "x11":
        applied_mode = dict(desired)
        cmd = _build_mode_command("x11", output_name, applied_mode)
    else:
        gdctl_scale, gdctl_vrr, gdctl_transform, gdctl_color_mode = _parse_gdctl_state(
            probe.raw_output,
            connector=connector,
        )
        if (gdctl_transform is not None and gdctl_transform.lower() not in _SAFE_GDCTL_TRANSFORMS) or (
            gdctl_color_mode is not None and gdctl_color_mode.lower() not in _SAFE_GDCTL_COLOR_MODES
        ):
            return ModeSwitchResult(
                applied=False,
                compositor="gnome",
                previous_mode=previous_mode,
                method="gdctl",
                message=_GNOME_MANUAL_MESSAGE,
                gdctl_scale=gdctl_scale,
                gdctl_vrr=gdctl_vrr,
                port=port,
                compositor_output=output_name,
                requested=requested_mode,
                status="skipped",
            )
        token = (
            _find_gdctl_mode_token(
                probe.raw_output,
                desired["width"],
                desired["height"],
                desired["refresh_hz"],
                prefer_vrr=gdctl_vrr,
            )
            if len(probe.gdctl_monitors) == 1
            else None
        )
        if token is None:
            return ModeSwitchResult(
                applied=False,
                compositor="gnome",
                previous_mode=previous_mode,
                method="gdctl",
                message=_GNOME_MANUAL_MESSAGE,
                gdctl_scale=gdctl_scale,
                gdctl_vrr=gdctl_vrr,
                port=port,
                compositor_output=output_name,
                requested=requested_mode,
                status="skipped",
            )
        applied_mode = dict(desired)
        cmd = _build_mode_command(
            "gnome",
            output_name,
            applied_mode,
            gdctl_token=token,
            gdctl_scale=gdctl_scale,
        )

    cmd_timeout = _effective_timeout(deadline)
    if cmd_timeout is None:
        return ModeSwitchResult(
            applied=False,
            compositor=compositor,
            previous_mode=previous_mode,
            method=tool,
            message="Insufficient remaining trial time for compositor mode switch.",
            port=port,
            compositor_output=output_name,
            requested=requested_mode,
            status="skipped",
        )

    return _run_mode_command(
        cmd,
        connector=connector,
        compositor=compositor,
        port=port,
        compositor_output=output_name,
        requested=requested_mode,
        previous_mode=previous_mode,
        applied_mode=applied_mode,
        runner=runner,
        drop_to=ctx,
        timeout=cmd_timeout,
        pre_record_hook=pre_record_hook,
        post_clear_hook=post_clear_hook,
        gdctl_scale=gdctl_scale,
        gdctl_vrr=gdctl_vrr,
        hyprland_pos=hyprland_pos,
        hyprland_scale=hyprland_scale,
        hyprland_transform=hyprland_transform,
        hyprland_vrr=hyprland_vrr,
        hyprland_bitdepth=hyprland_bitdepth,
        hyprland_color_management=hyprland_color_management,
        hyprland_current_format=hyprland_current_format,
        hyprland_mirror_of=hyprland_mirror_of,
    )


def revert_compositor_mode(
    connector: str,
    switch_result: ModeSwitchResult,
    *,
    session_context: SessionContext | None = None,
    runner: Runner | None = None,
    which: Callable[[str], str | None] = shutil.which,
    drm_base: str = "/sys/class/drm",
    timeout: float | None = None,
) -> bool:
    """Restore the compositor output mode recorded before apply_compositor_mode."""
    port = _validated_port(connector)
    if not isinstance(switch_result, ModeSwitchResult) or not (switch_result.applied or switch_result.uncertain):
        return False
    if not isinstance(switch_result.previous_mode, dict):
        return False
    try:
        prev = validate_mode_target(switch_result.previous_mode)
    except ValueError:
        return False
    prev_dict = _mode_dict_from_target(prev)

    compositor = switch_result.compositor
    if compositor is None or compositor not in _COMPOSITOR_TOOLS:
        return False

    deadline: float | None = None
    if timeout is not None:
        if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not math.isfinite(timeout):
            raise ValueError("timeout must be a finite number")
        if timeout <= 0:
            return False
        deadline = time.monotonic() + float(timeout)

    ctx, env = _resolve_session(session_context, has_runner=runner is not None)
    if runner is None:
        if _is_root() and (ctx is None or ctx.uid <= 0 or ctx.gid <= 0):
            return False
        if not _has_graphical_session(env):
            return False
        if compositor == "x11" and (
            not env.get("DISPLAY", "").strip() or bool(env.get("WAYLAND_DISPLAY", "").strip())
        ):
            return False

    if (runner is None or drm_base != "/sys/class/drm") and _suffix_ambiguous_across_cards(connector, drm_base):
        return False

    tool = _COMPOSITOR_TOOLS[compositor]
    if which(tool) is None:
        return False

    saved_output: str | None = None
    if switch_result.compositor_output is not None:
        saved_output = _validate_output_name(switch_result.compositor_output)
        if saved_output is None:
            return False
    output_name = saved_output or port

    if compositor == "kde":
        cmd_timeout = _effective_timeout(deadline)
        if cmd_timeout is None:
            return False
        output = _capture_cmd(["kscreen-doctor", "-o"], runner=runner, drop_to=ctx, timeout=cmd_timeout)
        matched_out, modes = _parse_kscreen_output_and_modes(output, saved_output or connector)
        if matched_out is None and saved_output is not None:
            matched_out, modes = _parse_kscreen_output_and_modes(output, connector)
        chosen = _select_kscreen_mode(modes, prev.width, prev.height, prev.refresh_hz)
        if chosen is None:
            return False
        cmd = _build_mode_command("kde", matched_out or output_name, prev_dict, kscreen_mode_id=chosen.mode_id)
    elif compositor == "sway":
        cmd = _build_mode_command("sway", output_name, prev_dict)
    elif compositor == "hyprland":
        if (
            switch_result.hyprland_mirror_of is not None
            and switch_result.hyprland_mirror_of.strip().lower() not in ("", "none")
        ):
            return False
        cmd = _build_mode_command(
            "hyprland",
            output_name,
            prev_dict,
            hyprland_pos=switch_result.hyprland_pos,
            hyprland_scale=switch_result.hyprland_scale,
            hyprland_transform=switch_result.hyprland_transform,
            hyprland_vrr=switch_result.hyprland_vrr,
            hyprland_bitdepth=switch_result.hyprland_bitdepth,
            hyprland_color_management=switch_result.hyprland_color_management,
        )
    elif compositor == "x11":
        xrandr_out = output_name
        if saved_output is None:
            probe_timeout = _effective_timeout(deadline)
            if probe_timeout is not None:
                raw_xrandr = _capture_cmd(["xrandr", "--query"], runner=runner, drop_to=ctx, timeout=probe_timeout)
                resolved_xrandr = _extract_xrandr_output_name(raw_xrandr, connector)
                if resolved_xrandr is not None:
                    xrandr_out = resolved_xrandr
        cmd = _build_mode_command("x11", xrandr_out, prev_dict)
    else:
        show_out = _query_gdctl_show(runner=runner, drop_to=ctx, deadline=deadline)
        monitors = _parse_gdctl_monitor_names(show_out)
        if len(monitors) != 1:
            return False
        matched_mon = monitors[0]
        if _connector_match_rank(matched_mon, saved_output or connector) is None and (
            saved_output is None or _connector_match_rank(matched_mon, connector) is None
        ):
            return False
        effective_out = _validate_output_name(matched_mon)
        if effective_out is None:
            return False
        token = _find_gdctl_mode_token(
            show_out,
            prev.width,
            prev.height,
            prev.refresh_hz,
            prefer_vrr=bool(switch_result.gdctl_vrr),
        )
        if token is None:
            return False
        cmd = _build_mode_command(
            "gnome",
            effective_out,
            prev_dict,
            gdctl_token=token,
            gdctl_scale=switch_result.gdctl_scale,
        )

    cmd_timeout = _effective_timeout(deadline)
    if cmd_timeout is None:
        return False
    try:
        completed = _invoke_cmd(cmd, runner=runner, drop_to=ctx, timeout=cmd_timeout)
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0 and not (compositor == "x11" and _xrandr_stderr_failed(completed))
