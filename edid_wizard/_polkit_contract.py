"""Frozen protocol and policy contracts for narrow Polkit (pkexec) privilege elevation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from ._naming import validate_connector

PolkitScope = Literal["live", "persist"]
LiveSessionCommand = Literal["keep", "undo", "refresh_signal", "record_mode_switch", "clear_mode_switch"]

ACTION_LIVE = "io.github.ordinarybob.edid-wizard.live"
ACTION_PERSIST = "io.github.ordinarybob.edid-wizard.persist"
POLICY_FILENAME = "io.github.ordinarybob.edid-wizard.policy"
DEFAULT_POLICY_DIR = "/usr/share/polkit-1/actions"
LIVE_HELPER_NAME = "edid-wizard-live-helper"
PERSIST_HELPER_NAME = "edid-wizard-persist-helper"

LIVE_OPERATIONS: frozenset[str] = frozenset({
    "write_trial",
    "write_group_trial",
    "restore_override",
    "bypass_override",
    "review_recovery",
    "preflight_persist",
    "preflight_group",
    "signal_read",
    "persist_status",
    "list_installations",
    "installation_original",
    "override_status",
    "validate_delivery",
    "preflight_removal",
    "preflight_reset_all",
})
PERSIST_OPERATIONS: frozenset[str] = frozenset({
    "persist",
    "persist_group",
    "unpersist",
    "unpersist_group",
    "confirm",
    "retry_service_reload",
    "reset_all",
})
LIVE_SESSION_COMMANDS: frozenset[str] = frozenset({
    "keep",
    "undo",
    "refresh_signal",
    "record_mode_switch",
    "clear_mode_switch",
})
MODE_SWITCH_COMPOSITORS: frozenset[str] = frozenset({
    "kde",
    "sway",
    "hyprland",
    "x11",
    "gnome",
})

MAX_HELPER_REQUEST_BYTES = 2 * 1024 * 1024
MAX_MODE_SWITCH_STRING_LEN = 64
PKEXEC_CANCELLED_EXIT_CODES: frozenset[int] = frozenset({126})

_MODE_MIN_DIM = 320
_MODE_MAX_DIM = 16384
_MODE_MIN_REFRESH_HZ = 10.0
_MODE_MAX_REFRESH_HZ = 1000.0
_MAX_HYPR_POS = 65536
_HYPR_ALLOWED_BITDEPTHS: frozenset[int] = frozenset({8, 10})
_PREVIOUS_MODE_KEYS: frozenset[str] = frozenset({"width", "height", "refresh_hz"})
_MODE_SWITCH_RECORD_KEYS: frozenset[str] = frozenset({
    "connector",
    "compositor",
    "compositor_output",
    "previous_mode",
    "gdctl_scale",
    "gdctl_vrr",
    "hyprland_pos",
    "hyprland_scale",
    "hyprland_transform",
    "hyprland_vrr",
    "hyprland_bitdepth",
    "hyprland_color_management",
    "hyprland_current_format",
    "hyprland_mirror_of",
})
_RECORD_MODE_SWITCH_COMMAND_KEYS: frozenset[str] = frozenset({
    "command",
    "connector",
    "mode_switch",
})
_SAFE_OUTPUT_TOKEN_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_SAFE_GDCTL_SCALE_RE = re.compile(r"\A\d{1,2}(?:\.\d{1,4})?\Z", re.ASCII)
_SAFE_HYPR_SCALE_RE = re.compile(r"\A(?:auto|\d{1,2}(?:\.\d{1,4})?)\Z", re.ASCII)
_SAFE_HYPR_POS_RE = re.compile(r"\A(?:auto|-?\d{1,5}x-?\d{1,5})\Z", re.ASCII)


class PreviousModeDict(TypedDict):
    """Validated pre-switch display mode stored for rollback."""

    width: int
    height: int
    refresh_hz: float


class ModeSwitchRecord(TypedDict, total=False):
    """Validated compositor mode-switch restore metadata for live sessions and watchdog."""

    connector: str
    compositor: str
    compositor_output: str
    previous_mode: PreviousModeDict
    gdctl_scale: str
    gdctl_vrr: bool
    hyprland_pos: str
    hyprland_scale: str
    hyprland_transform: int
    hyprland_vrr: bool
    hyprland_bitdepth: int
    hyprland_color_management: str
    hyprland_current_format: str
    hyprland_mirror_of: str


class RecordModeSwitchCommand(TypedDict):
    """Live-session control message recording a compositor mode switch before execution."""

    command: Literal["record_mode_switch"]
    connector: str
    mode_switch: dict[str, Any]


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _validate_safe_token(field_name: str, value: Any, *, max_len: int = MAX_MODE_SWITCH_STRING_LEN) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    if not value or len(value) > max_len:
        raise ValueError(f"{field_name} must be 1 to {max_len} characters")
    if _has_control_chars(value) or ".." in value or not _SAFE_OUTPUT_TOKEN_RE.fullmatch(value):
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return value


def _validate_previous_mode(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict) or not all(isinstance(key, str) for key in raw):
        raise ValueError("previous_mode must be a dict with string keys")
    unexpected = set(raw.keys()) - _PREVIOUS_MODE_KEYS
    if unexpected:
        bad = ", ".join(sorted(repr(key) for key in unexpected))
        raise ValueError(f"Unexpected previous_mode key(s): {bad}")
    dims: dict[str, int] = {}
    for field_name in ("width", "height"):
        if field_name not in raw:
            raise ValueError(f"previous_mode missing required field: {field_name}")
        value = raw[field_name]
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"previous_mode.{field_name} must be an integer")
        if not (_MODE_MIN_DIM <= value <= _MODE_MAX_DIM):
            raise ValueError(
                f"previous_mode.{field_name} must be between {_MODE_MIN_DIM} and {_MODE_MAX_DIM}"
            )
        dims[field_name] = value
    if "refresh_hz" not in raw:
        raise ValueError("previous_mode missing required field: refresh_hz")
    raw_hz = raw["refresh_hz"]
    if not isinstance(raw_hz, (int, float)) or isinstance(raw_hz, bool):
        raise ValueError("previous_mode.refresh_hz must be a number")
    try:
        hz = float(raw_hz)
    except OverflowError as exc:
        raise ValueError("previous_mode.refresh_hz must be finite") from exc
    if not math.isfinite(hz) or not (_MODE_MIN_REFRESH_HZ <= hz <= _MODE_MAX_REFRESH_HZ):
        raise ValueError(
            f"previous_mode.refresh_hz must be finite and between "
            f"{_MODE_MIN_REFRESH_HZ:.1f} and {_MODE_MAX_REFRESH_HZ:.1f}"
        )
    return {
        "width": dims["width"],
        "height": dims["height"],
        "refresh_hz": hz,
    }


def validate_mode_switch_record(data: Any) -> dict[str, Any]:
    """Strictly validate compositor mode-switch restore metadata for helper/watchdog persistence."""
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise ValueError("Mode switch record must be a dict with string keys")
    unexpected = set(data.keys()) - _MODE_SWITCH_RECORD_KEYS
    if unexpected:
        bad = ", ".join(sorted(repr(key) for key in unexpected))
        raise ValueError(f"Unexpected mode switch record field(s): {bad}")

    if "connector" not in data:
        raise ValueError("Mode switch record missing required field: connector")
    connector = data["connector"]
    if not isinstance(connector, str) or _has_control_chars(connector):
        raise ValueError("Mode switch connector must be a control-char-free string")
    validate_connector(connector)

    if "compositor" not in data:
        raise ValueError("Mode switch record missing required field: compositor")
    compositor = data["compositor"]
    if not isinstance(compositor, str) or _has_control_chars(compositor) or compositor not in MODE_SWITCH_COMPOSITORS:
        raise ValueError(f"Unsupported mode switch compositor: {compositor!r}")

    if "previous_mode" not in data:
        raise ValueError("Mode switch record missing required field: previous_mode")
    previous_mode = _validate_previous_mode(data["previous_mode"])

    gdctl_vrr_raw = data.get("gdctl_vrr", False)
    if not isinstance(gdctl_vrr_raw, bool):
        raise ValueError("gdctl_vrr must be a boolean")

    normalized: dict[str, Any] = {
        "connector": connector,
        "compositor": compositor,
        "previous_mode": previous_mode,
        "gdctl_vrr": gdctl_vrr_raw,
    }

    if data.get("compositor_output") is not None:
        normalized["compositor_output"] = _validate_safe_token(
            "compositor_output", data["compositor_output"]
        )

    if data.get("gdctl_scale") is not None:
        raw_scale = data["gdctl_scale"]
        if (
            not isinstance(raw_scale, str)
            or len(raw_scale) > 16
            or _has_control_chars(raw_scale)
            or not _SAFE_GDCTL_SCALE_RE.fullmatch(raw_scale)
        ):
            raise ValueError(f"Invalid gdctl_scale: {raw_scale!r}")
        scale_val = float(raw_scale)
        if not math.isfinite(scale_val) or not (0.5 <= scale_val <= 4.0):
            raise ValueError(f"gdctl_scale out of range (0.5-4.0): {raw_scale!r}")
        normalized["gdctl_scale"] = raw_scale

    if data.get("hyprland_pos") is not None:
        raw_pos = data["hyprland_pos"]
        if (
            not isinstance(raw_pos, str)
            or len(raw_pos) > 16
            or _has_control_chars(raw_pos)
            or not _SAFE_HYPR_POS_RE.fullmatch(raw_pos)
        ):
            raise ValueError(f"Invalid hyprland_pos: {raw_pos!r}")
        if raw_pos != "auto":
            x_str, y_str = raw_pos.split("x", 1)
            x_val = int(x_str)
            y_val = int(y_str)
            if abs(x_val) > _MAX_HYPR_POS or abs(y_val) > _MAX_HYPR_POS:
                raise ValueError(f"hyprland_pos coordinates out of range: {raw_pos!r}")
        normalized["hyprland_pos"] = raw_pos

    if data.get("hyprland_scale") is not None:
        raw_hscale = data["hyprland_scale"]
        if (
            not isinstance(raw_hscale, str)
            or len(raw_hscale) > 16
            or _has_control_chars(raw_hscale)
            or not _SAFE_HYPR_SCALE_RE.fullmatch(raw_hscale)
        ):
            raise ValueError(f"Invalid hyprland_scale: {raw_hscale!r}")
        if raw_hscale != "auto":
            hscale_val = float(raw_hscale)
            if not math.isfinite(hscale_val) or not (0.1 <= hscale_val <= 10.0):
                raise ValueError(f"hyprland_scale out of range (0.1-10.0): {raw_hscale!r}")
        normalized["hyprland_scale"] = raw_hscale

    if data.get("hyprland_transform") is not None:
        raw_transform = data["hyprland_transform"]
        if not isinstance(raw_transform, int) or isinstance(raw_transform, bool) or not (0 <= raw_transform <= 7):
            raise ValueError(f"hyprland_transform must be an integer 0-7, got {raw_transform!r}")
        normalized["hyprland_transform"] = raw_transform

    if data.get("hyprland_vrr") is not None:
        raw_hvrr = data["hyprland_vrr"]
        if not isinstance(raw_hvrr, bool):
            raise ValueError("hyprland_vrr must be a boolean")
        normalized["hyprland_vrr"] = raw_hvrr

    if data.get("hyprland_bitdepth") is not None:
        raw_bitdepth = data["hyprland_bitdepth"]
        if (
            not isinstance(raw_bitdepth, int)
            or isinstance(raw_bitdepth, bool)
            or raw_bitdepth not in _HYPR_ALLOWED_BITDEPTHS
        ):
            raise ValueError(f"hyprland_bitdepth must be 8 or 10, got {raw_bitdepth!r}")
        normalized["hyprland_bitdepth"] = raw_bitdepth

    for token_field in ("hyprland_color_management", "hyprland_current_format", "hyprland_mirror_of"):
        if data.get(token_field) is not None:
            normalized[token_field] = _validate_safe_token(token_field, data[token_field])

    return normalized


def validate_record_mode_switch_command(data: Any) -> dict[str, Any]:
    """Validate a 'record_mode_switch' live-session command envelope."""
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise ValueError("Live session command must be a dict with string keys")
    unexpected = set(data.keys()) - _RECORD_MODE_SWITCH_COMMAND_KEYS
    if unexpected:
        bad = ", ".join(sorted(repr(key) for key in unexpected))
        raise ValueError(f"Unexpected record_mode_switch field(s): {bad}")
    if data.get("command") != "record_mode_switch":
        raise ValueError(f"Expected command 'record_mode_switch', got {data.get('command')!r}")
    if "connector" not in data:
        raise ValueError("record_mode_switch missing required field: connector")
    connector = data["connector"]
    if not isinstance(connector, str) or _has_control_chars(connector):
        raise ValueError("record_mode_switch connector must be a control-char-free string")
    validate_connector(connector)

    raw_switch = data.get("mode_switch")
    if not isinstance(raw_switch, dict) or not all(isinstance(key, str) for key in raw_switch):
        raise ValueError("record_mode_switch.mode_switch must be a dict with string keys")
    inner_connector = raw_switch.get("connector")
    if inner_connector is not None and inner_connector != connector:
        raise ValueError(
            f"record_mode_switch connector mismatch: {connector!r} != {inner_connector!r}"
        )
    merged = {**raw_switch, "connector": connector}
    validated = validate_mode_switch_record(merged)
    return {
        "command": "record_mode_switch",
        "connector": validated["connector"],
        "mode_switch": validated,
    }


class PolkitRequest(TypedDict, total=False):
    """JSON payload sent over stdin to a scoped root-owned Polkit helper."""

    op: str
    payload: dict[str, Any]


class PolkitResponse(TypedDict, total=False):
    """JSON payload returned over stdout from a scoped root-owned Polkit helper."""

    ok: bool
    event: str
    status_code: int
    code: str
    error: str
    data: dict[str, Any]


@dataclass(frozen=True)
class PolkitStatus:
    """Discovery result for whether Polkit elevation is ready on this host."""

    available: bool
    reason: str
    pkexec_path: str | None = None
    policy_path: str | None = None
    policy_installed: bool = False
    live_helper_path: str | None = None
    persist_helper_path: str | None = None
    helpers_trusted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "pkexec_path": self.pkexec_path,
            "policy_path": self.policy_path,
            "policy_installed": self.policy_installed,
            "live_helper_path": self.live_helper_path,
            "persist_helper_path": self.persist_helper_path,
            "helpers_trusted": self.helpers_trusted,
        }


@dataclass(frozen=True)
class PolkitInstallResult:
    """Result of installing or removing Polkit policy and helper wrappers."""

    action: Literal["install", "uninstall"]
    dry_run: bool
    policy_path: str
    live_helper_path: str
    persist_helper_path: str
    python_path: str | None
    changed: bool
    paths: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "dry_run": self.dry_run,
            "policy_path": self.policy_path,
            "live_helper_path": self.live_helper_path,
            "persist_helper_path": self.persist_helper_path,
            "python_path": self.python_path,
            "changed": self.changed,
            "paths": list(self.paths),
        }


class PolkitCancelledError(PermissionError):
    """Raised when the desktop user dismisses or fails the Polkit authentication prompt."""


class PolkitHelperError(RuntimeError):
    """Raised when a scoped Polkit helper reports a structured application or protocol error."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "polkit_helper_error",
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.payload = payload or {}
