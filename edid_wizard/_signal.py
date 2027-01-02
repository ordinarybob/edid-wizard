"""Live negotiated display signal telemetry, parsers, diffing, and formatting."""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, TypeVar

from . import _relight, system
from ._logging import get_logger
from ._naming import extract_card_number, extract_connector_suffix, validate_connector
from ._signal_contract import SignalChange, SignalDiff, SignalReading, SignalSeverity
from .format import format_mode_line

__all__ = [
    "SignalChange",
    "SignalDiff",
    "SignalReading",
    "SignalSeverity",
    "diff_signals",
    "format_signal_summary",
    "format_signal_table",
    "merge_signal_readings",
    "parse_amdgpu_debugfs",
    "parse_drm_atomic_state",
    "parse_gdctl_output",
    "parse_hyprctl_monitors",
    "parse_i915_display_info",
    "parse_kscreen_output",
    "parse_sway_outputs",
    "parse_xrandr_output",
    "read_all_live_signals",
    "read_live_signal",
    "read_local_compositor_signal",
    "read_local_compositor_signals",
]

logger = get_logger(__name__)

_T = TypeVar("_T")


class _CompositorParser(Protocol):
    def __call__(
        self,
        text: str,
        connector_suffix: str,
        *,
        require_card_match: bool = False,
    ) -> dict[str, Any]: ...


CompositorRunner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
_CompositorProbe = tuple[str, tuple[str, ...], _CompositorParser]

_DEFAULT_DRM_BASE = "/sys/class/drm"
_DEFAULT_DEBUG_BASE = "/sys/kernel/debug/dri"
_TRUSTED_SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
_SESSION_DISPLAY_ENV_KEYS = ("WAYLAND_DISPLAY", "DISPLAY", "SWAYSOCK", "HYPRLAND_INSTANCE_SIGNATURE")
_COMPOSITOR_TIMEOUT = 3.0
_MAX_SYSFS_BYTES = 64 * 1024
_MAX_DEBUGFS_BYTES = 2 * 1024 * 1024
_MAX_KERNEL_MODES = 256
_REFRESH_TOLERANCE_HZ = 0.15
_REFRESH_DOWNGRADE_HZ = 0.5

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_TREE_PREFIX_RE = re.compile(r"^(?:[\s│├└─|]|\\--|\+--|--)+")
_CARD_PREFIX_RE = re.compile(r"\Acard\d{1,6}-", re.ASCII | re.IGNORECASE)
_CARD_PREFIX_CAPTURE_RE = re.compile(r"\Acard(\d{1,6})-", re.ASCII | re.IGNORECASE)
_CONNECTOR_PARTS_RE = re.compile(r"\A([A-Za-z]+(?:-[A-Za-z]+)*)-?(\d{1,6})\Z", re.ASCII)
_DP_CONNECTOR_RE = re.compile(r"\A(?:e?dp|displayport)(?:-|\d|\Z)", re.ASCII | re.IGNORECASE)
_SYSFS_MODE_RE = re.compile(r"\A(\d{2,5})[xX](\d{2,5})[ip]?\Z", re.ASCII)

_MODE_AT_HZ_RE = re.compile(
    r"(?<!\d)(\d{2,5})[x×](\d{2,5})@(\d{1,4}(?:\.\d{1,6})?)(?!\d)(\+vrr)?",
    re.ASCII | re.IGNORECASE,
)
_KSCREEN_CURRENT_MODE_RE = re.compile(
    r"(?<!\d)(?:\d{1,6}:)?(\d{2,5})[x×](\d{2,5})@(\d{1,4}(?:\.\d{1,6})?)(?:!\*|\*!?)",
    re.ASCII,
)
_XRANDR_HEADER_RE = re.compile(r"^(\S+)\s+(connected|disconnected|unknown connection)\b(.*)$")
_XRANDR_COMPACT_MODE_RE = re.compile(r"^\s+(\d{2,5})x(\d{2,5})i?\s+(.*)$", re.ASCII)
_XRANDR_HEX_LINE_RE = re.compile(r"^\s+([0-9a-fA-F]{2}(?:\s*[0-9a-fA-F]{2})*)\s*$")
_DRM_STATE_MODE_RE = re.compile(
    r'mode\s*[:=]\s*(?:\d{1,6}:)?\s*"([^"]*)"\s*:?\s*'
    r"(\d{1,6})\s+(\d{1,10})\s+(\d{1,6})\s+(\d{1,6})\s+(\d{1,6})\s+(\d{1,6})\s+"
    r"(\d{1,6})\s+(\d{1,6})\s+(\d{1,6})\s+(\d{1,6})"
    r"(?:\s+(0x[0-9a-fA-F]{1,16})\s+(0x[0-9a-fA-F]{1,16}))?",
    re.ASCII,
)
_DRM_INTERLACE_FLAG = 0x10

_HDMI_FRL_CODE_GBPS: dict[int, int] = {
    1: 9,
    2: 18,
    3: 24,
    4: 32,
    5: 40,
    6: 48,
    7: 64,
    8: 80,
    9: 96,
}

_HDMI_FRL_RATE_LANES_MAP: dict[tuple[float, int], int] = {
    (3.0, 3): 1,
    (6.0, 3): 2,
    (6.0, 4): 3,
    (8.0, 4): 4,
    (10.0, 4): 5,
    (12.0, 4): 6,
    (16.0, 4): 7,
    (20.0, 4): 8,
    (24.0, 4): 9,
}

_DP_HEX_RATE_NAMES: dict[int, str] = {
    0x06: "RBR",
    0x0A: "HBR",
    0x14: "HBR2",
    0x1E: "HBR3",
    0x3E8: "UHBR10",
    0x546: "UHBR13.5",
    0x7D0: "UHBR20",
}

_DP_KHZ_RATE_NAMES: dict[int, str] = {
    162000: "RBR",
    270000: "HBR",
    540000: "HBR2",
    810000: "HBR3",
    1000000: "UHBR10",
    1350000: "UHBR13.5",
    2000000: "UHBR20",
}

_DP_LANE_RATE_GBPS: dict[str, float] = {
    "RBR": 1.62,
    "HBR": 2.7,
    "HBR2": 5.4,
    "HBR3": 8.1,
    "UHBR10": 10.0,
    "UHBR13.5": 13.5,
    "UHBR20": 20.0,
}

_DP_GBPS_RATE_NAMES: dict[float, str] = {gbps: name for name, gbps in _DP_LANE_RATE_GBPS.items()}

_NON_DP_LINK_TOKEN_RE = re.compile(
    r"\b(?:\d{1,3}(?:\.\d{1,3})?G\d{1,2}L|FRL(?:\s*\d{1,2})?|TMDS)\b",
    re.ASCII | re.IGNORECASE,
)

_SUPPORT_TRUTHY_RE = re.compile(r"^(?:supported|capable)\b", re.ASCII)
_SUPPORT_FALSY_RE = re.compile(r"^(?:unsupported|not\s+supported|incapable|not\s+capable)\b", re.ASCII)
_DP_FEC_CAP_KV_RE = re.compile(
    r"\bFEC(?:[_\s-]+|:\s*)"
    r"(?:sink(?:[_\s-]+(?:support(?:ed)?|capable|cap))?|support(?:ed)?|capable|cap)"
    r"\s*[:=]\s*([^,\r\n;]+)",
    re.ASCII | re.IGNORECASE,
)
_DP_FEC_CAP_PHRASE_RE = re.compile(
    r"\bFEC(?:[_\s-]+|:\s*)(?:sink(?:[_\s-]+(?:support|capable))?|support|capable)\s+"
    r"(not\s+supported|unsupported|supported|yes|no|true|false|1|0)\b",
    re.ASCII | re.IGNORECASE,
)
_DP_FEC_STATE_KV_RE = re.compile(
    r"\bFEC(?:[_\s-]+(?:enabled|active|state|status))?\s*[:=]\s*([^,\r\n;]+)",
    re.ASCII | re.IGNORECASE,
)
_DP_FEC_STATE_PHRASE_RE = re.compile(
    r"\bFEC\s+(not\s+supported|unsupported|incapable|not\s+capable|supported|capable|enabled|active)\b",
    re.ASCII | re.IGNORECASE,
)
_DP_DSC_CAP_KV_RE = re.compile(
    r"\bDSC(?:[_\s-]+|:\s*)"
    r"(?:sink(?:[_\s-]+(?:support(?:ed)?|capable|cap))?|support(?:ed)?|capable|cap)"
    r"\s*[:=]\s*([^,\r\n;]+)",
    re.ASCII | re.IGNORECASE,
)
_DP_DSC_CAP_PHRASE_RE = re.compile(
    r"\bDSC(?:[_\s-]+|:\s*)(?:sink(?:[_\s-]+(?:support|capable))?|support|capable)\s+"
    r"(not\s+supported|unsupported|supported|yes|no|true|false|1|0)\b",
    re.ASCII | re.IGNORECASE,
)
_DP_MST_KV_RE = re.compile(
    r"\b(?:(?:dp|is)[_\s-]+)?MST(?:[_\s-]+(?:enabled|active|mode|stream))?"
    r"\s*[:=]\s*([^,\r\n;]+)",
    re.ASCII | re.IGNORECASE,
)
_DP_MST_PHRASE_RE = re.compile(
    r"\b(?:(?:dp|is)[_\s-]+)?MST(?:[_\s-]+(?:mode|stream))?\s+"
    r"(enabled|disabled|active|inactive|on|off)\b",
    re.ASCII | re.IGNORECASE,
)
_DP_MST_ACTIVE_TOKEN_RE = re.compile(
    r"\bDP-MST\b(?!\s*(?:[:=]|capable|support|cap|disabled|inactive|off|no|false|0))",
    re.ASCII | re.IGNORECASE,
)

_FULL_CHROMA_FORMATS = frozenset({"rgb", "ycbcr 4:4:4", "ycbcr444"})
_SUBSAMPLED_FORMATS = frozenset({"ycbcr 4:2:2", "ycbcr422", "ycbcr 4:2:0", "ycbcr420"})
_TRUTHY_TOKENS = frozenset({"1", "y", "yes", "true", "on", "enabled", "active", "always"})
_FALSY_TOKENS = frozenset({"0", "n", "no", "false", "off", "disabled", "inactive", "never"})


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _connector_aliases(name: str) -> set[str]:
    if len(name) > 128:
        return set()
    cleaned = _CARD_PREFIX_RE.sub("", name.strip()).lower()
    if not cleaned:
        return set()
    aliases = {cleaned}
    match = _CONNECTOR_PARTS_RE.match(cleaned)
    if not match:
        return aliases
    kind, index = match.group(1), match.group(2)
    aliases.add(f"{kind}-{index}")
    aliases.add(f"{kind}{index}")
    if kind in {"hdmi-a", "hdmi"}:
        aliases.update({f"hdmi-a-{index}", f"hdmi-{index}", f"hdmi{index}", f"hdmi-a{index}"})
    elif kind in {"dp", "displayport"}:
        aliases.update({f"dp-{index}", f"dp{index}", f"displayport-{index}", f"displayport{index}"})
    return aliases


def _split_card_prefix(name: str) -> tuple[str | None, str]:
    stripped = name.strip()
    match = _CARD_PREFIX_CAPTURE_RE.match(stripped)
    if match:
        return match.group(1), stripped[match.end():].lower()
    return None, stripped.lower()


def _is_dp_connector_name(name: str | None) -> bool:
    if not name:
        return False
    _, clean = _split_card_prefix(name)
    return bool(_DP_CONNECTOR_RE.match(clean))


def _is_hdmi_connector_name(name: str | None) -> bool:
    if not name:
        return False
    _, clean = _split_card_prefix(name)
    return "hdmi" in clean


def _parse_positive_float(value: Any) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except OverflowError:
        return None
    return num if math.isfinite(num) and num > 0 else None


def _connector_match_rank(candidate: str, target: str, *, require_card_match: bool = False) -> int | None:
    cand_card, cand_clean = _split_card_prefix(candidate)
    targ_card, targ_clean = _split_card_prefix(target)
    if not cand_clean or not targ_clean:
        return None
    if cand_card is not None and targ_card is not None and cand_card != targ_card:
        return None
    exact_card = cand_card is not None and targ_card is not None and cand_card == targ_card
    if require_card_match and not exact_card:
        return None
    if cand_clean == targ_clean:
        return 0 if exact_card else 1
    if cand_clean in _connector_aliases(targ_clean):
        return 2 if exact_card else 3
    return None


def _select_unique_best_match(items: Sequence[tuple[int, _T]]) -> _T | None:
    if not items:
        return None
    best_rank = min(rank for rank, _ in items)
    best = [item for rank, item in items if rank == best_rank]
    return best[0] if len(best) == 1 else None


def _valid_bpc(value: int) -> int | None:
    return value if 6 <= value <= 16 else None


def _valid_dim(width: int, height: int) -> bool:
    return 64 <= width <= 32768 and 64 <= height <= 32768


def _parse_bool_token(value: str) -> bool | None:
    token = value.strip().lower().rstrip(",;.")
    if token in _TRUTHY_TOKENS:
        return True
    if token in _FALSY_TOKENS:
        return False
    return None


def _parse_support_bool(value: str) -> bool | None:
    token = value.strip().lower().rstrip(",;.")
    if not token:
        return None
    if _SUPPORT_FALSY_RE.match(token):
        return False
    if _SUPPORT_TRUTHY_RE.match(token):
        return True
    return _parse_bool_token(token.split()[0])


def _parse_active_bool(value: str) -> bool | None:
    token = value.strip().lower().rstrip(",;.")
    if not token:
        return None
    return _parse_bool_token(token.split()[0])


def _parse_fec_state_as_capability(value: str) -> bool | None:
    token = value.strip().lower().rstrip(",;.")
    if not token:
        return None
    if _SUPPORT_FALSY_RE.match(token):
        return False
    if _SUPPORT_TRUTHY_RE.match(token):
        return True
    first = token.split()[0]
    if first in _TRUTHY_TOKENS:
        return True
    return None


def _normalize_pixel_format(raw: str) -> str | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    low = cleaned.lower()
    if low in {"default", "unknown", "none"}:
        return None
    if "420" in low or "4:2:0" in low:
        return "YCbCr 4:2:0"
    if "422" in low or "4:2:2" in low:
        return "YCbCr 4:2:2"
    if "444" in low or "4:4:4" in low:
        return "YCbCr 4:4:4"
    if "rgb" in low:
        return "RGB"
    if "ycc" in low or "ycbcr" in low or "yuv" in low:
        return "YCbCr"
    return None


def _parse_hdr_blob_hex(hex_text: str) -> dict[str, Any]:
    compact = re.sub(r"\s+", "", hex_text)
    if len(compact) < 10 or len(compact) % 2 != 0:
        return {}
    try:
        raw = bytes.fromhex(compact)
    except ValueError:
        return {}
    if len(raw) < 5:
        return {}
    metadata_type = int.from_bytes(raw[0:4], "little")
    if metadata_type != 0:
        return {}
    eotf = raw[4]
    if eotf == 2:
        return {"hdr_active": True, "hdr_format": "HDR10"}
    if eotf == 3:
        return {"hdr_active": True, "hdr_format": "HLG"}
    if eotf == 1:
        return {"hdr_active": True, "hdr_format": "HDR"}
    if eotf == 0:
        return {"hdr_active": False}
    return {}


def _parse_hdr_eotf_text(text: str) -> dict[str, Any]:
    low = text.strip().lower()
    if not low:
        return {}
    if low in {"(null)", "null", "none", "0", "disabled", "inactive", "off", "false", "no", "sdr"}:
        return {"hdr_active": False}
    if low in {"active", "enabled", "on", "true", "yes"}:
        return {"hdr_active": True}
    eotf_match = re.search(r"\beotf\s*[:=]\s*([^\s,;]+(?:\s+[^\s,;]+){0,3})", low)
    if eotf_match:
        val = eotf_match.group(1).strip()
        if val.startswith("2") or "st2084" in val or "2084" in val or "pq" in val or "hdr10" in val:
            return {"hdr_active": True, "hdr_format": "HDR10"}
        if val.startswith("3") or "hlg" in val:
            return {"hdr_active": True, "hdr_format": "HLG"}
        if val.startswith("1") or ("traditional" in val and "hdr" in val):
            return {"hdr_active": True, "hdr_format": "HDR"}
        if val.startswith("0") or "sdr" in val:
            return {"hdr_active": False}
    if "hlg" in low:
        return {"hdr_active": True, "hdr_format": "HLG"}
    if "hdr10" in low or "st2084" in low or "st 2084" in low or "bt2100" in low or "bt.2100" in low or "pq" in low:
        return {"hdr_active": True, "hdr_format": "HDR10"}
    if re.fullmatch(r"[0-9a-f\s]+", low) and len(re.sub(r"\s+", "", low)) >= 10:
        return _parse_hdr_blob_hex(low)
    if re.search(r"\bblob\b|\bid\s*[:=]\s*[1-9]\d*", low) or re.fullmatch(r"[1-9]\d*", low):
        return {"hdr_active": True}
    if "hdr" in low:
        return {"hdr_active": True}
    return {}


def _parse_drm_mode_line(line: str) -> dict[str, Any]:
    match = _DRM_STATE_MODE_RE.search(line)
    if not match:
        return {}
    vrefresh = int(match.group(2))
    clock_khz = int(match.group(3))
    hdisplay = int(match.group(4))
    htotal = int(match.group(7))
    vdisplay = int(match.group(8))
    vtotal = int(match.group(11))
    flags = int(match.group(13), 16) if match.group(13) else 0
    if not _valid_dim(hdisplay, vdisplay):
        return {}
    result: dict[str, Any] = {"width": hdisplay, "height": vdisplay}
    if clock_khz > 0 and htotal > 0 and vtotal > 0:
        hz = (clock_khz * 1000.0) / (htotal * vtotal)
        if flags & _DRM_INTERLACE_FLAG:
            hz *= 2.0
        if math.isfinite(hz) and hz > 0:
            result["refresh_hz"] = round(hz, 3)
    elif vrefresh > 0:
        result["refresh_hz"] = float(vrefresh)
    return result


def _read_bounded_text(path: Path, max_bytes: int) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return None


def _read_debugfs_text(path: Path, max_bytes: int) -> tuple[str | None, bool]:
    try:
        if path.is_symlink() or not path.is_file():
            return None, False
        with path.open("rb") as fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None, False
        return raw.decode("utf-8", errors="replace"), False
    except PermissionError:
        return None, True
    except OSError:
        return None, False


def _suffix_ambiguous_across_cards(connector: str, drm_base: str) -> bool:
    target_card = extract_card_number(connector)
    target_aliases = _connector_aliases(extract_connector_suffix(connector))
    try:
        entries = list(Path(drm_base).iterdir())
    except OSError:
        return False
    for entry in entries:
        name = entry.name
        if name == connector or not _CARD_PREFIX_CAPTURE_RE.match(name):
            continue
        try:
            validate_connector(name)
        except ValueError:
            continue
        if extract_card_number(name) == target_card:
            continue
        if extract_connector_suffix(name).lower() not in target_aliases:
            continue
        status_text = _read_bounded_text(entry / "status", 128)
        if status_text is not None and status_text.strip().lower() == "connected":
            return True
    return False


def _read_connector_driver(connector: str, drm_base: str) -> str | None:
    card = extract_card_number(connector)
    candidates = (
        Path(drm_base) / f"card{card}" / "device" / "driver",
        Path(drm_base) / connector / "device" / "driver",
    )
    for link in candidates:
        try:
            name = link.readlink().name
        except OSError:
            continue
        if name:
            return name
    return None


def _parse_sysfs_first_mode(modes_text: str | None) -> tuple[int, int] | None:
    if not modes_text:
        return None
    for line in modes_text.splitlines():
        token = line.strip()
        if not token:
            continue
        match = _SYSFS_MODE_RE.match(token)
        if not match:
            return None
        width, height = int(match.group(1)), int(match.group(2))
        return (width, height) if _valid_dim(width, height) else None
    return None


def _parse_sysfs_modes(modes_text: str | None) -> tuple[str, ...]:
    if not modes_text:
        return ()
    seen: dict[str, None] = {}
    for line in modes_text.splitlines():
        token = line.strip()
        if not token or token in seen:
            continue
        seen[token] = None
        if len(seen) >= _MAX_KERNEL_MODES:
            break
    return tuple(seen)


def parse_gdctl_output(
    text: str,
    connector_suffix: str,
    *,
    require_card_match: bool = False,
) -> dict[str, Any]:
    """Parse GNOME `gdctl show` output for a single connector."""
    if not text or not connector_suffix:
        return {}
    cleaned_lines = [_TREE_PREFIX_RE.sub("", line).strip() for line in _strip_ansi(text).splitlines()]

    monitor_blocks: list[tuple[int, list[str]]] = []
    logical_blocks: list[list[str]] = []
    current_mon_rank: int | None = None
    current_mon_lines: list[str] = []
    current_log_lines: list[str] | None = None

    def _flush_monitor() -> None:
        nonlocal current_mon_rank, current_mon_lines
        if current_mon_rank is not None:
            monitor_blocks.append((current_mon_rank, current_mon_lines))
        current_mon_rank = None
        current_mon_lines = []

    def _flush_logical() -> None:
        nonlocal current_log_lines
        if current_log_lines is not None:
            logical_blocks.append(current_log_lines)
        current_log_lines = None

    for line in cleaned_lines:
        if not line:
            continue
        if line.lower().startswith("logical monitors:"):
            _flush_monitor()
            _flush_logical()
            continue
        if line.lower().startswith("logical monitor"):
            _flush_monitor()
            _flush_logical()
            current_log_lines = [line]
            continue
        mon_match = re.match(r"^Monitor\s+(\S+)(?:\s|$)", line)
        if mon_match and current_log_lines is None:
            _flush_monitor()
            current_mon_rank = _connector_match_rank(
                mon_match.group(1).rstrip(":,"),
                connector_suffix,
                require_card_match=require_card_match,
            )
            current_mon_lines = [line]
            continue
        if current_log_lines is not None:
            current_log_lines.append(line)
        elif current_mon_rank is not None:
            current_mon_lines.append(line)

    _flush_monitor()
    _flush_logical()

    result: dict[str, Any] = {}
    selected_block = _select_unique_best_match(monitor_blocks)
    if monitor_blocks and selected_block is None:
        return {}
    if selected_block is not None:
        block = selected_block
        expect_current_mode = False
        last_mode: tuple[int, int, float, bool] | None = None

        for line in block[1:]:
            low = line.lower()
            if low.startswith("current mode"):
                mode_match = _MODE_AT_HZ_RE.search(line)
                if mode_match:
                    w, h, hz = int(mode_match.group(1)), int(mode_match.group(2)), float(mode_match.group(3))
                    if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                        result["width"] = w
                        result["height"] = h
                        result["refresh_hz"] = round(hz, 3)
                        if mode_match.group(4):
                            result["vrr_active"] = True
                            result["vrr_capable"] = True
                    expect_current_mode = False
                else:
                    expect_current_mode = True
                continue

            if expect_current_mode:
                mode_match = _MODE_AT_HZ_RE.search(line)
                expect_current_mode = False
                if mode_match:
                    w, h, hz = int(mode_match.group(1)), int(mode_match.group(2)), float(mode_match.group(3))
                    if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                        result["width"] = w
                        result["height"] = h
                        result["refresh_hz"] = round(hz, 3)
                        if mode_match.group(4):
                            result["vrr_active"] = True
                            result["vrr_capable"] = True
                    continue

            mode_line = _MODE_AT_HZ_RE.match(line)
            if mode_line:
                w, h, hz = int(mode_line.group(1)), int(mode_line.group(2)), float(mode_line.group(3))
                has_vrr = bool(mode_line.group(4))
                if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                    last_mode = (w, h, round(hz, 3), has_vrr)
                    tail = line[mode_line.end():].lower()
                    if ("current" in tail or "*" in tail) and "width" not in result:
                        result["width"] = w
                        result["height"] = h
                        result["refresh_hz"] = round(hz, 3)
                        if has_vrr or "vrr" in tail:
                            result["vrr_active"] = True
                            result["vrr_capable"] = True
                continue

            if (
                re.match(r"^is-current\s*(?:=>|[:=])\s*true\b", low)
                and last_mode is not None
                and "width" not in result
            ):
                result["width"], result["height"], result["refresh_hz"] = last_mode[0], last_mode[1], last_mode[2]
                if last_mode[3]:
                    result["vrr_active"] = True
                    result["vrr_capable"] = True
                continue

            scale_match = re.match(r"^scale\s*[:=]\s*(\d{1,3}(?:\.\d{1,6})?)\b", low, re.ASCII)
            if scale_match:
                scale_val = float(scale_match.group(1))
                if math.isfinite(scale_val) and scale_val > 0:
                    result["scale"] = scale_val
                continue

            vrr_match = re.match(r"^(?:variable refresh rate|vrr)(?:\s+(capable|supported))?\s*[:=]\s*(.+)$", low)
            if vrr_match:
                is_cap = vrr_match.group(1) is not None
                raw_token = vrr_match.group(2).split()[0].strip().lower().rstrip(",;.")
                if not is_cap and raw_token in {"auto", "automatic"}:
                    result["vrr_capable"] = True
                    result["vrr_mode"] = "automatic"
                else:
                    parsed_bool = _parse_bool_token(raw_token)
                    if parsed_bool is not None:
                        if is_cap:
                            result["vrr_capable"] = parsed_bool
                        else:
                            result["vrr_active"] = parsed_bool
                            if parsed_bool:
                                result["vrr_capable"] = True
                continue

            color_match = re.match(r"^color mode\s*[:=]\s*(.+)$", low)
            if color_match:
                val = color_match.group(1).strip()
                if "hlg" in val:
                    result["hdr_active"] = True
                    result["hdr_format"] = "HLG"
                elif "bt2100" in val or "bt.2100" in val or "pq" in val or "hdr10" in val:
                    result["hdr_active"] = True
                    result["hdr_format"] = "HDR10"
                elif "hdr" in val:
                    result["hdr_active"] = True
                elif "default" in val or "sdr" in val:
                    result["hdr_active"] = False
                continue

            hdr_match = re.match(r"^hdr\s*[:=]\s*(.+)$", low)
            if hdr_match:
                val = hdr_match.group(1).strip()
                parsed_bool = _parse_bool_token(val.split()[0])
                if parsed_bool is not None:
                    result["hdr_active"] = parsed_bool
                if "hlg" in val:
                    result["hdr_active"] = True
                    result["hdr_format"] = "HLG"
                elif "hdr10" in val or "bt2100" in val or "pq" in val:
                    result["hdr_active"] = True
                    result["hdr_format"] = "HDR10"
                continue

            bpc_match = re.match(r"^(max\s+)?(?:bpc|bit depth|color depth)\s*[:=]\s*(\d{1,3})\b", low, re.ASCII)
            if bpc_match and (bpc := _valid_bpc(int(bpc_match.group(2)))) is not None:
                if bpc_match.group(1):
                    result["max_bpc"] = bpc
                else:
                    result["bpc"] = bpc

    logical_matches: list[tuple[int, float]] = []
    for block in logical_blocks:
        block_scale: float | None = None
        block_rank: int | None = None
        for line in block:
            scale_m = re.search(r"\bscale\s*[:=]\s*(\d{1,3}(?:\.\d{1,6})?)\b", line, re.ASCII | re.IGNORECASE)
            if scale_m:
                s_val = float(scale_m.group(1))
                if math.isfinite(s_val) and s_val > 0:
                    block_scale = s_val
            tokens = line.split()
            mon_tok = tokens[0] if tokens else ""
            if mon_tok.lower() == "monitor" and len(tokens) >= 2:
                mon_tok = tokens[1]
            rank = _connector_match_rank(
                mon_tok.rstrip(":,"),
                connector_suffix,
                require_card_match=require_card_match,
            )
            if rank is not None and (block_rank is None or rank < block_rank):
                block_rank = rank
        if block_rank is not None and block_scale is not None:
            logical_matches.append((block_rank, block_scale))

    logical_scale = _select_unique_best_match(logical_matches)
    if logical_scale is not None and "scale" not in result:
        result["scale"] = logical_scale
    return result


def parse_kscreen_output(
    text: str,
    connector_suffix: str,
    *,
    require_card_match: bool = False,
) -> dict[str, Any]:
    """Parse KDE `kscreen-doctor -o` output for a single connector."""
    if not text or not connector_suffix:
        return {}
    plain = _strip_ansi(text)
    sections: list[tuple[int, list[str]]] = []
    current_rank: int | None = None
    current_lines: list[str] = []

    for raw_line in plain.splitlines():
        header = re.match(r"^\s*Output:\s*\d{1,6}\s+(\S+)", raw_line, re.ASCII)
        if header:
            if current_rank is not None:
                sections.append((current_rank, current_lines))
            current_rank = _connector_match_rank(
                header.group(1).rstrip(":,"),
                connector_suffix,
                require_card_match=require_card_match,
            )
            current_lines = [raw_line]
        elif current_rank is not None:
            current_lines.append(raw_line)
    if current_rank is not None:
        sections.append((current_rank, current_lines))

    lines = _select_unique_best_match(sections)
    if lines is None:
        return {}

    result: dict[str, Any] = {}
    in_modes = False
    for raw_line in lines[1:]:
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()

        if low == "connected":
            result["connected"] = True
            in_modes = False
            continue
        if low == "disconnected":
            result["connected"] = False
            in_modes = False
            continue
        if low == "enabled":
            result["enabled"] = True
            in_modes = False
            continue
        if low == "disabled":
            result["enabled"] = False
            in_modes = False
            continue

        if low.startswith("modes:"):
            in_modes = True
            mode_match = _KSCREEN_CURRENT_MODE_RE.search(line[6:])
            if mode_match:
                w, h, hz = int(mode_match.group(1)), int(mode_match.group(2)), float(mode_match.group(3))
                if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                    result["width"] = w
                    result["height"] = h
                    result["refresh_hz"] = round(hz, 3)
            continue

        if in_modes:
            mode_match = _KSCREEN_CURRENT_MODE_RE.search(line)
            if mode_match and "width" not in result:
                w, h, hz = int(mode_match.group(1)), int(mode_match.group(2)), float(mode_match.group(3))
                if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                    result["width"] = w
                    result["height"] = h
                    result["refresh_hz"] = round(hz, 3)
                continue
            if ":" in line and not re.match(r"^\d{1,6}:\d{2,5}x\d{2,5}@", line, re.ASCII):
                in_modes = False

        scale_m = re.match(r"^scale\s*:\s*(\d{1,3}(?:\.\d{1,6})?)\b", low, re.ASCII)
        if scale_m:
            scale_val = float(scale_m.group(1))
            if math.isfinite(scale_val) and scale_val > 0:
                result["scale"] = scale_val
            continue

        hdr_m = re.match(r"^hdr\s*:\s*(\S+)", low)
        if hdr_m:
            val = hdr_m.group(1)
            if val in {"enabled", "on", "yes", "true"}:
                result["hdr_active"] = True
            elif val in {"disabled", "off", "no", "false", "incapable", "unsupported"}:
                result["hdr_active"] = False
            continue

        vrr_m = re.match(r"^vrr\s*:\s*(\S+)", low)
        if vrr_m:
            val = vrr_m.group(1)
            if val in {"incapable", "unsupported"}:
                result["vrr_capable"] = False
                result["vrr_active"] = False
                result["vrr_mode"] = "incapable"
            elif val in {"never", "disabled", "off", "no", "false"}:
                result["vrr_capable"] = True
                result["vrr_active"] = False
                result["vrr_mode"] = "never" if val == "never" else "off"
            elif val in {"automatic", "auto"}:
                result["vrr_capable"] = True
                result["vrr_mode"] = "automatic"
            elif val in {"always", "enabled", "on", "yes", "true"}:
                result["vrr_capable"] = True
                result["vrr_active"] = True
                if val == "always":
                    result["vrr_mode"] = "always"
            continue

        bpc_m = re.match(r"^color resolution\s*:\s*(?:automatic\s*\((\d{1,3})\)|(\d{1,3})\b)", low, re.ASCII)
        if bpc_m:
            raw_bpc = int(bpc_m.group(1) or bpc_m.group(2))
            if (bpc := _valid_bpc(raw_bpc)) is not None:
                result["max_bpc"] = bpc
            continue

        bpc_alt = re.match(r"^(?:max\s+)?bpc\s*:\s*(\d{1,3})\b", low, re.ASCII)
        if bpc_alt and (bpc := _valid_bpc(int(bpc_alt.group(1)))) is not None:
            result["max_bpc"] = bpc
            continue

        rgb_m = re.match(r"^rgb\s*range\s*:\s*(\S+)", line, re.IGNORECASE)
        if rgb_m:
            result["rgb_range"] = rgb_m.group(1)
            continue

    return result


def parse_sway_outputs(
    text: str,
    connector_suffix: str,
    *,
    require_card_match: bool = False,
) -> dict[str, Any]:
    """Parse `swaymsg -t get_outputs` JSON for a single connector."""
    if not text or not connector_suffix:
        return {}
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(payload, list):
        return {}

    matches: list[tuple[int, dict[str, Any]]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        rank = _connector_match_rank(name, connector_suffix, require_card_match=require_card_match)
        if rank is not None:
            matches.append((rank, entry))

    entry = _select_unique_best_match(matches)
    if entry is None:
        return {}
    result: dict[str, Any] = {}

    active = entry.get("active")
    if isinstance(active, bool):
        result["enabled"] = active

    dpms = entry.get("dpms")
    if not isinstance(dpms, bool):
        dpms = entry.get("power")
    if isinstance(dpms, bool):
        result["dpms"] = "On" if dpms else "Off"

    mode = entry.get("current_mode")
    if isinstance(mode, dict):
        w = mode.get("width")
        h = mode.get("height")
        if (
            isinstance(w, int)
            and not isinstance(w, bool)
            and isinstance(h, int)
            and not isinstance(h, bool)
            and _valid_dim(w, h)
        ):
            result["width"] = w
            result["height"] = h
        refresh_val = _parse_positive_float(mode.get("refresh"))
        if refresh_val is not None:
            hz = refresh_val / 1000.0 if refresh_val >= 1000 else refresh_val
            result["refresh_hz"] = round(hz, 3)

    scale_val = _parse_positive_float(entry.get("scale"))
    if scale_val is not None:
        result["scale"] = scale_val

    vrr = entry.get("adaptive_sync_status")
    if isinstance(vrr, str):
        parsed_vrr = _parse_bool_token(vrr)
        if parsed_vrr is not None:
            result["vrr_active"] = parsed_vrr
            if parsed_vrr:
                result["vrr_capable"] = True
    elif isinstance(vrr, bool):
        result["vrr_active"] = vrr
        if vrr:
            result["vrr_capable"] = True

    hdr = entry.get("hdr")
    if isinstance(hdr, bool):
        result["hdr_active"] = hdr

    return result


def parse_hyprctl_monitors(
    text: str,
    connector_suffix: str,
    *,
    require_card_match: bool = False,
) -> dict[str, Any]:
    """Parse `hyprctl monitors -j` JSON for a single connector."""
    if not text or not connector_suffix:
        return {}
    try:
        payload = json.loads(text)
    except (ValueError, TypeError):
        return {}
    if not isinstance(payload, list):
        return {}

    matches: list[tuple[int, dict[str, Any]]] = []
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        if not isinstance(name, str):
            continue
        rank = _connector_match_rank(name, connector_suffix, require_card_match=require_card_match)
        if rank is not None:
            matches.append((rank, entry))

    entry = _select_unique_best_match(matches)
    if entry is None:
        return {}
    result: dict[str, Any] = {}

    disabled = entry.get("disabled")
    if isinstance(disabled, bool):
        result["enabled"] = not disabled

    dpms = entry.get("dpmsStatus")
    if isinstance(dpms, bool):
        result["dpms"] = "On" if dpms else "Off"

    w = entry.get("width")
    h = entry.get("height")
    if (
        isinstance(w, int)
        and not isinstance(w, bool)
        and isinstance(h, int)
        and not isinstance(h, bool)
        and _valid_dim(w, h)
    ):
        result["width"] = w
        result["height"] = h

    refresh_val = _parse_positive_float(entry.get("refreshRate"))
    if refresh_val is not None:
        result["refresh_hz"] = round(refresh_val, 3)

    scale_val = _parse_positive_float(entry.get("scale"))
    if scale_val is not None:
        result["scale"] = scale_val

    vrr = entry.get("vrr")
    if isinstance(vrr, bool):
        result["vrr_active"] = vrr
        if vrr:
            result["vrr_capable"] = True

    cm_preset = entry.get("colorManagementPreset")
    if isinstance(cm_preset, str):
        preset_low = cm_preset.strip().lower()
        if "hdr" in preset_low:
            result["hdr_active"] = True
            result["hdr_format"] = "HDR10"
        elif preset_low in {"srgb", "default", "sdr", "wide"}:
            result["hdr_active"] = False

    fmt = entry.get("currentFormat")
    if isinstance(fmt, str):
        fmt_clean = fmt.strip()
        if fmt_clean:
            result["framebuffer_format"] = fmt_clean

    return result


def parse_xrandr_output(
    text: str,
    connector_suffix: str,
    *,
    require_card_match: bool = False,
) -> dict[str, Any]:
    """Parse X11 `xrandr --verbose` (or compact `xrandr`) output for a single connector."""
    if not text or not connector_suffix:
        return {}
    sections: list[tuple[int, tuple[str, list[str]]]] = []
    current_rank: int | None = None
    current_status = ""
    current_lines: list[str] = []

    for line in text.splitlines():
        if line and not line[0].isspace():
            if current_rank is not None:
                sections.append((current_rank, (current_status, current_lines)))
            current_rank = None
            current_status = ""
            current_lines = []
            if line.startswith("Screen "):
                continue
            header = _XRANDR_HEADER_RE.match(line)
            if header:
                rank = _connector_match_rank(
                    header.group(1),
                    connector_suffix,
                    require_card_match=require_card_match,
                )
                if rank is not None:
                    current_rank = rank
                    current_status = header.group(2)
                    current_lines = [line]
        elif current_rank is not None:
            current_lines.append(line)

    if current_rank is not None:
        sections.append((current_rank, (current_status, current_lines)))

    selected = _select_unique_best_match(sections)
    if selected is None:
        return {}
    status_str, lines = selected

    result: dict[str, Any] = {}
    if status_str == "connected":
        result["connected"] = True
    elif status_str == "disconnected":
        result["connected"] = False

    in_current_mode = False
    in_hdr_metadata = False
    hdr_hex_parts: list[str] = []

    for line in lines[1:]:
        if in_hdr_metadata:
            hex_match = _XRANDR_HEX_LINE_RE.match(line)
            if hex_match:
                hdr_hex_parts.append(hex_match.group(1))
                continue
            in_hdr_metadata = False
            if hdr_hex_parts:
                result.update(_parse_hdr_blob_hex("".join(hdr_hex_parts)))
                hdr_hex_parts = []

        if in_current_mode:
            h_match = re.match(r"^\s+h:\s*width\s+(\d{1,6})\b", line, re.ASCII)
            if h_match:
                w = int(h_match.group(1))
                if 64 <= w <= 32768:
                    result["width"] = w
                continue
            v_match = re.match(
                r"^\s+v:\s*height\s+(\d{1,6})\b(?:.*?\bclock\s+(\d{1,4}(?:\.\d{1,6})?)\s*Hz)?",
                line,
                re.ASCII | re.IGNORECASE,
            )
            if v_match:
                h = int(v_match.group(1))
                if 64 <= h <= 32768:
                    result["height"] = h
                if v_match.group(2):
                    v_hz = float(v_match.group(2))
                    if math.isfinite(v_hz) and v_hz > 0:
                        result["refresh_hz"] = round(v_hz, 3)
                in_current_mode = False
                continue
            in_current_mode = False

        if "*current" in line:
            in_current_mode = True
            result["enabled"] = True
            dim_m = re.search(r"\b(\d{2,5})x(\d{2,5})\b", line, re.ASCII)
            if dim_m:
                w, h = int(dim_m.group(1)), int(dim_m.group(2))
                if _valid_dim(w, h):
                    result["width"] = w
                    result["height"] = h
            continue

        if "refresh_hz" not in result:
            compact_m = _XRANDR_COMPACT_MODE_RE.match(line)
            if compact_m:
                rate_m = re.search(r"(?<![\d.])(\d{1,4}(?:\.\d{1,6})?)\*", compact_m.group(3), re.ASCII)
                if rate_m:
                    w, h, hz = int(compact_m.group(1)), int(compact_m.group(2)), float(rate_m.group(1))
                    if _valid_dim(w, h) and math.isfinite(hz) and hz > 0:
                        result["width"] = w
                        result["height"] = h
                        result["refresh_hz"] = round(hz, 3)
                        result["enabled"] = True
                continue

        stripped = line.strip()
        crtc_m = re.match(r"^CRTC:\s*(\d{1,6})\s*$", stripped, re.ASCII)
        if crtc_m:
            result["enabled"] = True
            continue

        bpc_m = re.match(r"^max bpc:\s*(\d{1,3})\b", stripped, re.ASCII | re.IGNORECASE)
        if bpc_m and (bpc := _valid_bpc(int(bpc_m.group(1)))) is not None:
            result["max_bpc"] = bpc
            continue

        vrr_m = re.match(r"^vrr_capable:\s*(\S+)", stripped, re.IGNORECASE)
        if vrr_m and (vrr_cap := _parse_bool_token(vrr_m.group(1))) is not None:
            result["vrr_capable"] = vrr_cap
            continue

        link_m = re.match(r"^link[-_]status:\s*(\S+)", stripped, re.IGNORECASE)
        if link_m:
            result["link_status"] = link_m.group(1)
            continue

        cs_m = re.match(r"^Colorspace:\s*(.+)$", stripped, re.IGNORECASE)
        if cs_m:
            cs_val = cs_m.group(1).strip()
            if cs_val:
                result["colorspace"] = cs_val
            continue

        hdr_m = re.match(r"^HDR_OUTPUT_METADATA:\s*(.*)$", stripped, re.IGNORECASE)
        if hdr_m:
            inline_val = hdr_m.group(1).strip()
            if inline_val:
                result.update(_parse_hdr_eotf_text(inline_val))
            else:
                in_hdr_metadata = True
                hdr_hex_parts = []
            continue

    if in_hdr_metadata and hdr_hex_parts:
        result.update(_parse_hdr_blob_hex("".join(hdr_hex_parts)))

    return result


def parse_drm_atomic_state(text: str, connector_suffix: str) -> dict[str, Any]:
    """Parse `/sys/kernel/debug/dri/<card>/state` for a single connector."""
    if not text or not connector_suffix:
        return {}

    crtcs: dict[str, dict[str, Any]] = {}
    connectors: list[tuple[int, list[str]]] = []

    kind: str | None = None
    crtc_keys: tuple[str, ...] = ()
    current_lines: list[str] = []
    conn_rank: int | None = None

    def _flush() -> None:
        nonlocal kind, crtc_keys, current_lines, conn_rank
        if kind == "crtc" and crtc_keys:
            parsed_crtc = _parse_drm_crtc_block(current_lines)
            for key in crtc_keys:
                crtcs[key] = parsed_crtc
        elif kind == "connector" and conn_rank is not None:
            connectors.append((conn_rank, current_lines))
        kind = None
        crtc_keys = ()
        current_lines = []
        conn_rank = None

    for line in text.splitlines():
        if line and not line[0].isspace():
            _flush()
            crtc_m = re.match(r"^crtc\[(\d{1,6})\]:\s*(.+?)\s*$", line, re.ASCII)
            if crtc_m:
                kind = "crtc"
                cid, cname = crtc_m.group(1), crtc_m.group(2)
                crtc_keys = (cname, cid, f"crtc[{cid}]")
                current_lines = [line]
                continue
            conn_m = re.match(r"^connector\[(\d{1,6})\]:\s*(\S+)", line, re.ASCII)
            if conn_m:
                kind = "connector"
                conn_rank = _connector_match_rank(conn_m.group(2).rstrip(":,"), connector_suffix)
                current_lines = [line]
                continue
        elif kind is not None:
            current_lines.append(line)
    _flush()

    conn_lines = _select_unique_best_match(connectors)
    if conn_lines is None:
        return {}

    result: dict[str, Any] = {}
    attached_crtc: str | None = None
    in_hdr_block = False
    hdr_header_indent = 0
    hdr_block_lines: list[str] = []

    def _flush_hdr() -> None:
        nonlocal in_hdr_block, hdr_block_lines
        if in_hdr_block and hdr_block_lines:
            result.update(_parse_hdr_eotf_text(" ".join(hdr_block_lines)))
        in_hdr_block = False
        hdr_block_lines = []

    for raw_line in conn_lines[1:]:
        line = raw_line.strip()
        if not line:
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" \t"))
        if in_hdr_block:
            if (
                indent > hdr_header_indent
                or re.match(r"^(?:eotf|metadata_type)\s*[:=]", line, re.IGNORECASE)
                or _XRANDR_HEX_LINE_RE.match(raw_line)
            ):
                hdr_block_lines.append(line)
                continue
            _flush_hdr()

        crtc_ref = re.match(r"^crtc\s*=\s*(.+?)\s*$", line)
        if crtc_ref:
            ref = crtc_ref.group(1).strip()
            if ref.lower() in {"(null)", "null", "none", "0"}:
                result["enabled"] = False
            else:
                attached_crtc = ref
            continue

        bpc_m = re.match(r"^(?:max_requested_bpc|max[_\s]+bpc)\s*[:=]\s*(\d{1,3})\b", line, re.ASCII | re.IGNORECASE)
        if bpc_m and (bpc := _valid_bpc(int(bpc_m.group(1)))) is not None:
            result["max_bpc"] = bpc
            continue

        cs_m = re.match(r"^colorspace\s*[:=]\s*(.+)$", line, re.IGNORECASE)
        if cs_m:
            cs_val = cs_m.group(1).strip()
            if cs_val:
                result["colorspace"] = cs_val
            continue

        vrr_cap_m = re.match(r"^vrr_capable\s*[:=]\s*(\S+)", line, re.IGNORECASE)
        if vrr_cap_m and (cap := _parse_bool_token(vrr_cap_m.group(1))) is not None:
            result["vrr_capable"] = cap
            continue

        hdr_m = re.match(r"^hdr_output_metadata(?:\s*[:=]\s*|\s+|$)(.*)$", line, re.IGNORECASE)
        if hdr_m:
            inline_val = hdr_m.group(1).strip()
            if inline_val:
                result.update(_parse_hdr_eotf_text(inline_val))
            else:
                in_hdr_block = True
                hdr_header_indent = indent
                hdr_block_lines = []
            continue

    _flush_hdr()

    if attached_crtc is not None and attached_crtc in crtcs:
        crtc_data = crtcs[attached_crtc]
        if "enabled" in crtc_data:
            result["enabled"] = crtc_data["enabled"]
        if crtc_data.get("enabled") is not False and crtc_data.get("active") is not False:
            for key in ("width", "height", "refresh_hz"):
                if key in crtc_data:
                    result[key] = crtc_data[key]
        if "vrr_active" in crtc_data:
            result["vrr_active"] = crtc_data["vrr_active"]
            if crtc_data["vrr_active"] is True:
                result.setdefault("vrr_capable", True)

    return result


def _parse_drm_crtc_block(lines: list[str]) -> dict[str, Any]:
    data: dict[str, Any] = {}
    for raw_line in lines[1:]:
        line = raw_line.strip()
        if not line:
            continue
        en_m = re.match(r"^enable\s*[:=]\s*(\S+)", line)
        if en_m and (en := _parse_bool_token(en_m.group(1))) is not None:
            data["enabled"] = en
            continue
        act_m = re.match(r"^active\s*[:=]\s*(\S+)", line)
        if act_m and (act := _parse_bool_token(act_m.group(1))) is not None:
            data["active"] = act
            continue
        vrr_m = re.match(r"^vrr_enabled\s*[:=]\s*(\S+)", line)
        if vrr_m and (vrr := _parse_bool_token(vrr_m.group(1))) is not None:
            data["vrr_active"] = vrr
            continue
        if line.startswith(("mode:", "mode=")):
            data.update(_parse_drm_mode_line(line))
    return data


def _format_link_rate(rate_label: str, lanes: int | None) -> str:
    if lanes is not None and lanes > 0 and not _NON_DP_LINK_TOKEN_RE.search(rate_label):
        return f"{rate_label} ({lanes} lanes)"
    return rate_label


def _format_mhz(val_khz: int) -> str:
    if val_khz % 1000 == 0:
        return f"{val_khz // 1000} MHz"
    mhz = val_khz / 1000.0
    return f"{mhz:.3f}".rstrip("0").rstrip(".") + " MHz"


def _format_hdmi_gbps_rate(gbps_text: str, gbps_val: float, lanes: int | None) -> str:
    if lanes is not None:
        frl_code = _HDMI_FRL_RATE_LANES_MAP.get((round(gbps_val, 2), lanes))
        if frl_code is not None:
            return f"FRL{frl_code} ({_HDMI_FRL_CODE_GBPS[frl_code]} Gbps)"
        if gbps_val <= 24.0 and lanes in (3, 4):
            return f"{gbps_text}G{lanes}L"
    return f"{gbps_text} Gbps"


def _parse_link_rate_segment(
    segment: str,
    *,
    is_hdmi: bool = False,
    lanes: int | None = None,
) -> str | None:
    text = segment.strip()
    if not text or text.lower() in {"0", "none", "unknown", "n/a", "off"}:
        return None

    # Raw amdgpu dp_link_settings tuple: "<lanes> 0x<rate> <spread>"
    raw_dp = re.match(r"^(\d{1,2})\s+0x([0-9a-fA-F]{1,8})\b", text, re.ASCII)
    if raw_dp:
        raw_lanes = int(raw_dp.group(1))
        code = int(raw_dp.group(2), 16)
        if raw_lanes <= 0 or code <= 0:
            return None
        rate_name = _DP_HEX_RATE_NAMES.get(code, f"0x{code:x}")
        return _format_link_rate(rate_name, raw_lanes)

    # HDMI FRL explicit level token such as FRL5, FRL 6 (not "FRL 12 Gbps")
    frl_label_m = re.search(
        r"\bFRL\s*(\d{1,2})\b(?!\s*(?:Gbps|Gbit/s|GT/s|MHz|kHz))",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if frl_label_m:
        frl_code = int(frl_label_m.group(1))
        return f"FRL{frl_code}" if frl_code in _HDMI_FRL_CODE_GBPS else None

    # HDMI FRL rate+lanes token such as 12G4L, 10G4L, 6G4L, 3G3L
    frl_m = re.search(r"\b(\d{1,3}(?:\.\d{1,3})?)G(\d{1,2})L\b", text, re.ASCII | re.IGNORECASE)
    if frl_m:
        per_lane = float(frl_m.group(1))
        frl_lanes = int(frl_m.group(2))
        if math.isfinite(per_lane) and per_lane > 0 and 1 <= frl_lanes <= 8:
            return f"{frl_m.group(1)}G{frl_lanes}L".upper()
        return None

    # HDMI TMDS clock in MHz (e.g. "TMDS 594 MHz", "594 MHz") or bare "TMDS"
    mhz_m = re.search(
        r"\b(TMDS(?:\s*[:=]?\s*))?(\d{1,6}(?:\.\d{1,4})?)\s*MHz\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if mhz_m:
        mhz_val = float(mhz_m.group(2))
        if not math.isfinite(mhz_val) or mhz_val <= 0:
            return None
        prefix = "TMDS " if (mhz_m.group(1) or is_hdmi) else ""
        return f"{prefix}{mhz_m.group(2)} MHz"

    if re.search(r"\bTMDS\b", text, re.ASCII | re.IGNORECASE):
        return "TMDS"

    effective_lanes = lanes if (lanes is not None and 1 <= lanes <= 8) else None
    lanes_m = re.search(
        r"\b(\d{1,2})\s*lanes?\b|\bx\s*(\d{1,2})\b|\b(\d{1,2})\s*x\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if lanes_m:
        lane_val = int(lanes_m.group(1) or lanes_m.group(2) or lanes_m.group(3))
        if 1 <= lane_val <= 8:
            effective_lanes = lane_val

    dp_named = re.search(r"\b(UHBR20|UHBR13\.5|UHBR10|HBR3|HBR2|HBR|RBR)\b", text, re.ASCII | re.IGNORECASE)
    if dp_named:
        return _format_link_rate(dp_named.group(1).upper(), effective_lanes)

    gbps_m = re.search(
        r"\b(\d{1,4}(?:\.\d{1,4})?)\s*(?:Gbps|Gbit/s|GT/s)\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if gbps_m:
        gbps_val = float(gbps_m.group(1))
        if not math.isfinite(gbps_val) or gbps_val <= 0:
            return None
        if is_hdmi:
            return _format_hdmi_gbps_rate(gbps_m.group(1), gbps_val, effective_lanes)
        return _format_link_rate(f"{gbps_m.group(1)} Gbps", effective_lanes)

    khz_m = re.fullmatch(r"(\d{1,9})", text, re.ASCII)
    if khz_m:
        val = int(khz_m.group(1))
        if val <= 0:
            return None
        if val in _DP_KHZ_RATE_NAMES:
            return _format_link_rate(_DP_KHZ_RATE_NAMES[val], effective_lanes)
        if is_hdmi:
            return f"TMDS {_format_mhz(val)}" if val >= 1000 else f"{val} kHz"
        if val >= 100000:
            return _format_link_rate(f"{val / 100000:.2f} Gbps", effective_lanes)
        return _format_link_rate(f"{val} kHz", effective_lanes)

    return None


def _extract_amdgpu_current_link_segment(link_settings: str) -> str:
    curr_m = re.search(
        r"(?i)\bCurrent:\s*(.+?)(?=\s+(?:Verified|Reported|Preferred|Max(?:imum)?):|\r?\n|\Z)",
        link_settings,
    )
    return curr_m.group(1) if curr_m else link_settings


def _parse_dp_link_fields(segment: str) -> tuple[int | None, str | None]:
    text = segment.strip()
    if not text or text.lower() in {"0", "none", "unknown", "n/a", "off"}:
        return None, None

    raw_dp = re.match(r"^(\d{1,2})\s+0x([0-9a-fA-F]{1,8})\b", text, re.ASCII | re.IGNORECASE)
    if raw_dp:
        raw_lanes = int(raw_dp.group(1))
        code = int(raw_dp.group(2), 16)
        if raw_lanes <= 0 or code <= 0:
            return None, None
        dp_lanes = raw_lanes if 1 <= raw_lanes <= 4 else None
        return dp_lanes, _DP_HEX_RATE_NAMES.get(code)

    if _NON_DP_LINK_TOKEN_RE.search(text):
        return None, None

    lanes: int | None = None
    lanes_m = re.search(
        r"\b(\d{1,2})\s*lanes?\b|\bx\s*(\d{1,2})\b|\b(\d{1,2})\s*x\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if lanes_m:
        lane_val = int(lanes_m.group(1) or lanes_m.group(2) or lanes_m.group(3))
        if 1 <= lane_val <= 4:
            lanes = lane_val

    dp_named = re.search(r"\b(UHBR20|UHBR13\.5|UHBR10|HBR3|HBR2|HBR|RBR)\b", text, re.ASCII | re.IGNORECASE)
    if dp_named:
        return lanes, dp_named.group(1).upper()

    gbps_m = re.search(
        r"\b(\d{1,4}(?:\.\d{1,4})?)\s*(?:Gbps|Gbit/s|GT/s)\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if gbps_m:
        gbps_raw = float(gbps_m.group(1))
        if not math.isfinite(gbps_raw) or gbps_raw <= 0:
            return lanes, None
        gbps_val = round(gbps_raw, 2)
        return lanes, _DP_GBPS_RATE_NAMES.get(gbps_val)

    for num_m in re.finditer(r"\b(\d{1,9})\b", text, re.ASCII):
        khz_name = _DP_KHZ_RATE_NAMES.get(int(num_m.group(1)))
        if khz_name is not None:
            return lanes, khz_name

    return lanes, None


def _parse_dp_capabilities(text: str) -> dict[str, bool]:
    if not text:
        return {}
    caps: dict[str, bool] = {}

    fec_parsed: bool | None = None
    for match in _DP_FEC_CAP_KV_RE.finditer(text):
        fec_parsed = _parse_support_bool(match.group(1))
        if fec_parsed is not None:
            break
    if fec_parsed is None:
        for match in _DP_FEC_CAP_PHRASE_RE.finditer(text):
            fec_parsed = _parse_support_bool(match.group(1))
            if fec_parsed is not None:
                break
    if fec_parsed is None:
        for match in _DP_FEC_STATE_KV_RE.finditer(text):
            fec_parsed = _parse_fec_state_as_capability(match.group(1))
            if fec_parsed is not None:
                break
    if fec_parsed is None:
        for match in _DP_FEC_STATE_PHRASE_RE.finditer(text):
            fec_parsed = _parse_fec_state_as_capability(match.group(1))
            if fec_parsed is not None:
                break
    if fec_parsed is not None:
        caps["dp_fec_capable"] = fec_parsed

    dsc_parsed: bool | None = None
    for match in _DP_DSC_CAP_KV_RE.finditer(text):
        dsc_parsed = _parse_support_bool(match.group(1))
        if dsc_parsed is not None:
            break
    if dsc_parsed is None:
        for match in _DP_DSC_CAP_PHRASE_RE.finditer(text):
            dsc_parsed = _parse_support_bool(match.group(1))
            if dsc_parsed is not None:
                break
    if dsc_parsed is not None:
        caps["dp_dsc_capable"] = dsc_parsed

    mst_parsed: bool | None = None
    for match in _DP_MST_KV_RE.finditer(text):
        mst_parsed = _parse_active_bool(match.group(1))
        if mst_parsed is not None:
            break
    if mst_parsed is None:
        for match in _DP_MST_PHRASE_RE.finditer(text):
            mst_parsed = _parse_active_bool(match.group(1))
            if mst_parsed is not None:
                break
    if mst_parsed is None and _DP_MST_ACTIVE_TOKEN_RE.search(text):
        mst_parsed = True
    if mst_parsed is not None:
        caps["dp_mst"] = mst_parsed

    return caps


def parse_amdgpu_debugfs(
    output_bpc: str | None,
    link_settings: str | None,
    dsc_info: str | None,
    *,
    connector_type: str | None = None,
) -> dict[str, Any]:
    """Parse amdgpu per-connector debugfs files (`output_bpc`, `dp_link_settings`, `dsc_fec_support`)."""
    result: dict[str, Any] = {}
    is_hdmi = _is_hdmi_connector_name(connector_type)

    if output_bpc:
        bpc_m = re.search(r"^\s*Current:\s*(\d{1,3})\b", output_bpc, re.ASCII | re.IGNORECASE | re.MULTILINE)
        if bpc_m and (bpc := _valid_bpc(int(bpc_m.group(1)))) is not None:
            result["bpc"] = bpc

    if link_settings:
        segment = _extract_amdgpu_current_link_segment(link_settings)
        parsed_rate = _parse_link_rate_segment(segment, is_hdmi=is_hdmi)
        if parsed_rate is not None:
            result["link_rate"] = parsed_rate

    if dsc_info:
        stripped = dsc_info.strip()
        dsc_en_m = re.search(
            r"^\s*(?:DSC_Enabled|DSC(?:\s+enabled|\s+status)?|Enabled)\s*[:=]\s*(\S+)",
            dsc_info,
            re.ASCII | re.IGNORECASE | re.MULTILINE,
        )
        dsc_phrase_m = re.search(
            r"^\s*DSC\s+(enabled|disabled|on|off)\b",
            dsc_info,
            re.ASCII | re.IGNORECASE | re.MULTILINE,
        )
        dsc_candidates: list[str] = []
        if dsc_en_m:
            dsc_candidates.append(dsc_en_m.group(1))
        if dsc_phrase_m:
            dsc_candidates.append(dsc_phrase_m.group(1))
        if stripped and "\n" not in stripped:
            dsc_candidates.append(stripped)
        for token in dsc_candidates:
            if (dsc_val := _parse_bool_token(token)) is not None:
                result["dsc_active"] = dsc_val
                break

    return result


def _parse_i915_block_fields(lines: list[str], *, connector_type: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {}
    link_rate_raw: str | None = None
    lane_count: int | None = None
    crtc_enabled: bool | None = None
    crtc_active: bool | None = None
    is_hdmi = _is_hdmi_connector_name(connector_type)
    allow_dp_fields = _is_dp_connector_name(connector_type) if connector_type is not None else True

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        status_m = re.search(r"\bstatus:\s*(connected|disconnected)\b", line, re.IGNORECASE)
        if status_m:
            data["connected"] = status_m.group(1).lower() == "connected"

        uapi_m = re.search(r"\buapi:\s*enable=(\S+?)(?:,\s*active=(\S+?))?(?:,|\s|$)", line, re.IGNORECASE)
        if uapi_m:
            en = _parse_bool_token(uapi_m.group(1))
            if en is not None:
                crtc_enabled = en
                data["enabled"] = en
            if uapi_m.group(2):
                act = _parse_bool_token(uapi_m.group(2))
                if act is not None:
                    crtc_active = act

        if "mode=" in line or "mode:" in line:
            mode_data = _parse_drm_mode_line(line)
            if mode_data and "width" not in data:
                data.update(mode_data)

        pipe_bpp_m = re.search(r"\bpipe\s+bpp\s*[:=]\s*(\d{1,3})\b", line, re.ASCII | re.IGNORECASE)
        bpp_m = pipe_bpp_m or re.search(r"(?<!compressed_)\bbpp\s*[:=]\s*(\d{1,3})\b", line, re.ASCII | re.IGNORECASE)
        if bpp_m:
            bpp = int(bpp_m.group(1))
            if bpp >= 18 and bpp % 3 == 0 and (bpc := _valid_bpc(bpp // 3)) is not None:
                data["bpc"] = bpc

        bpc_m = re.search(
            r"(?<!max )(?<!max_)\b(?:output\s+)?bpc\s*[:=]\s*(\d{1,3})\b",
            line,
            re.ASCII | re.IGNORECASE,
        )
        if bpc_m and "bpc" not in data and (bpc := _valid_bpc(int(bpc_m.group(1)))) is not None:
            data["bpc"] = bpc

        fmt_m = re.search(r"\boutput[_\s]+format\s*[:=]\s*([^,\r\n]+)", line, re.IGNORECASE)
        if fmt_m and (pf := _normalize_pixel_format(fmt_m.group(1))) is not None:
            data["pixel_format"] = pf

        rate_m = re.search(r"\blink[_\s]+rate\s*[:=]\s*([^,\r\n]+)", line, re.IGNORECASE)
        if rate_m:
            link_rate_raw = rate_m.group(1).strip()

        lanes_m = re.search(r"\b(?:lane[_\s]+count|lanes)\s*[:=]\s*(\d{1,2})\b", line, re.ASCII | re.IGNORECASE)
        if lanes_m:
            val = int(lanes_m.group(1))
            if 1 <= val <= 8:
                lane_count = val

        dsc_m = re.search(
            r"\bdsc\s*:\s*(?:enabled\s*=\s*)?(yes|no|enabled|disabled|true|false|on|off|1|0)\b",
            line,
            re.ASCII | re.IGNORECASE,
        )
        if dsc_m and (dsc_val := _parse_bool_token(dsc_m.group(1))) is not None:
            data["dsc_active"] = dsc_val

        if re.match(r"^vrr\s*:", line, re.IGNORECASE):
            cap_m = re.search(r"\bcapable\s*[:=]\s*(\S+)", line, re.IGNORECASE)
            if cap_m and (cap := _parse_bool_token(cap_m.group(1))) is not None:
                data["vrr_capable"] = cap
            en_m = re.search(r"\benable(?:d)?\s*[:=]\s*(\S+)", line, re.IGNORECASE)
            if en_m and (en := _parse_bool_token(en_m.group(1))) is not None:
                data["vrr_active"] = en

        if allow_dp_fields:
            for cap_key, cap_val in _parse_dp_capabilities(line).items():
                data[cap_key] = cap_val

    if crtc_enabled is False or crtc_active is False:
        data.pop("width", None)
        data.pop("height", None)
        data.pop("refresh_hz", None)

    dp_lanes: int | None = None
    dp_rate: str | None = None
    if link_rate_raw is not None:
        parsed_rate = _parse_link_rate_segment(link_rate_raw, is_hdmi=is_hdmi, lanes=lane_count)
        if parsed_rate is not None:
            data["link_rate"] = parsed_rate
        if allow_dp_fields:
            dp_lanes, dp_rate = _parse_dp_link_fields(link_rate_raw)

    if allow_dp_fields:
        is_non_dp_rate = link_rate_raw is not None and bool(_NON_DP_LINK_TOKEN_RE.search(link_rate_raw))
        if not is_non_dp_rate and lane_count is not None and 1 <= lane_count <= 4:
            dp_lanes = lane_count
        if dp_lanes is not None:
            data["dp_lanes"] = dp_lanes
        if dp_rate is not None:
            data["dp_rate"] = dp_rate

    return data


def parse_i915_display_info(text: str, connector_suffix: str) -> dict[str, Any]:
    """Parse Intel `i915_display_info` / `display_info` for a single connector."""
    if not text or not connector_suffix:
        return {}

    conn_blocks: list[tuple[int, list[str]]] = []
    crtc_blocks: list[tuple[int, list[str]]] = []

    current_kind: str | None = None
    current_lines: list[str] = []
    current_conn_rank: int | None = None

    def _flush() -> None:
        nonlocal current_kind, current_lines, current_conn_rank
        if current_kind == "connector" and current_conn_rank is not None:
            conn_blocks.append((current_conn_rank, current_lines))
        elif current_kind == "crtc":
            best_rank: int | None = None
            for line in current_lines:
                for m in re.finditer(r"\[CONNECTOR:\d{1,6}:([^\]]+)\]", line, re.ASCII):
                    rank = _connector_match_rank(m.group(1), connector_suffix)
                    if rank is not None and (best_rank is None or rank < best_rank):
                        best_rank = rank
            if best_rank is not None:
                crtc_blocks.append((best_rank, current_lines))
        current_kind = None
        current_lines = []
        current_conn_rank = None

    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"^\[CRTC:[^\]]+\]:?", stripped):
            _flush()
            current_kind = "crtc"
            current_lines = [line]
            continue
        modern_conn_hdr = (
            re.match(r"^\[CONNECTOR:\d{1,6}:([^\]]+)\]:?", line, re.ASCII)
            if line and not line[0].isspace()
            else re.match(r"^\[CONNECTOR:\d{1,6}:([^\]]+)\]:", stripped, re.ASCII)
            if current_kind != "crtc"
            else None
        )
        legacy_conn_hdr = re.match(r"^connector\s+\d{1,6}:\s+type\s+([^\s,]+)", stripped, re.ASCII | re.IGNORECASE)
        conn_hdr = modern_conn_hdr or legacy_conn_hdr
        if conn_hdr:
            _flush()
            current_kind = "connector"
            current_conn_rank = _connector_match_rank(conn_hdr.group(1), connector_suffix)
            current_lines = [line]
            continue
        if stripped in {"CRTC info", "Connector info"} or (stripped and set(stripped) == {"-"}):
            _flush()
            continue
        if current_kind is not None:
            current_lines.append(line)
    _flush()

    result: dict[str, Any] = {}
    selected_conn = _select_unique_best_match(conn_blocks)
    if selected_conn is not None:
        result.update(_parse_i915_block_fields(selected_conn, connector_type=connector_suffix))
    selected_crtc = _select_unique_best_match(crtc_blocks)
    if selected_crtc is not None:
        result.update(_parse_i915_block_fields(selected_crtc, connector_type=connector_suffix))
    return result


def _run_cmd(cmd: list[str], timeout: float = _COMPOSITOR_TIMEOUT) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _is_root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _has_graphical_session(env: Mapping[str, str]) -> bool:
    return any(env.get(key, "").strip() for key in _SESSION_DISPLAY_ENV_KEYS)


def _find_compositor_binary(name: str, *, sanitized_path: bool) -> str | None:
    if sanitized_path:
        try:
            return shutil.which(name, path=_TRUSTED_SYSTEM_PATH)
        except TypeError:
            return shutil.which(name)
    return shutil.which(name)


_COMPOSITOR_PROBES: tuple[_CompositorProbe, ...] = (
    ("gnome", ("gdctl", "show"), parse_gdctl_output),
    ("kde", ("kscreen-doctor", "-o"), parse_kscreen_output),
    ("sway", ("swaymsg", "-t", "get_outputs"), parse_sway_outputs),
    ("hyprland", ("hyprctl", "monitors", "-j"), parse_hyprctl_monitors),
    ("x11", ("xrandr", "--verbose"), parse_xrandr_output),
)


def _ordered_compositor_probes(
    *,
    use_env_filter: bool,
    env: Mapping[str, str] | None = None,
) -> list[_CompositorProbe]:
    source = os.environ if env is None else env
    by_name: dict[str, _CompositorProbe] = {probe[0]: probe for probe in _COMPOSITOR_PROBES}
    desktop = source.get("XDG_CURRENT_DESKTOP", "").lower()
    wayland = bool(source.get("WAYLAND_DISPLAY", "").strip())
    display = bool(source.get("DISPLAY", "").strip())
    swaysock = bool(source.get("SWAYSOCK", "").strip())
    hyprsig = bool(source.get("HYPRLAND_INSTANCE_SIGNATURE", "").strip())

    priority: list[str] = []
    if "gnome" in desktop:
        priority.append("gnome")
    if "kde" in desktop or "plasma" in desktop:
        priority.append("kde")
    if swaysock or "sway" in desktop:
        priority.append("sway")
    if hyprsig or "hyprland" in desktop:
        priority.append("hyprland")

    if use_env_filter:
        if wayland or not display:
            for name in ("gnome", "kde", "sway", "hyprland"):
                if name not in priority:
                    priority.append(name)
        if display and "x11" not in priority:
            priority.append("x11")
    else:
        for name in ("gnome", "kde", "sway", "hyprland", "x11"):
            if name not in priority:
                priority.append(name)

    return [by_name[name] for name in priority if name in by_name]


def _probe_compositor_batch(
    connectors: Sequence[str],
    *,
    compositor_runner: CompositorRunner | None,
    require_card_match_by_connector: Mapping[str, bool] | None = None,
    session_context: _relight.SessionContext | None = None,
) -> tuple[str | None, dict[str, dict[str, Any]]]:
    if not connectors:
        return None, {}
    use_env_filter = compositor_runner is None
    drop_to: _relight.SessionContext | None = None
    probe_env: Mapping[str, str] = os.environ
    sanitized_path = False

    if use_env_filter and _is_root():
        ctx = session_context if session_context is not None else _relight.capture_session_context()
        if ctx is None or ctx.uid <= 0 or ctx.gid <= 0 or not _has_graphical_session(ctx.env):
            return None, {}
        drop_to = ctx
        probe_env = ctx.env
        sanitized_path = True

    require_map = require_card_match_by_connector or {}
    for name, cmd, parser in _ordered_compositor_probes(use_env_filter=use_env_filter, env=probe_env):
        if use_env_filter:
            resolved = _find_compositor_binary(cmd[0], sanitized_path=sanitized_path)
            if resolved is None:
                continue
            exec_cmd = [resolved, *cmd[1:]] if sanitized_path else list(cmd)
        else:
            exec_cmd = list(cmd)
        try:
            if compositor_runner is not None:
                completed = compositor_runner(exec_cmd, _COMPOSITOR_TIMEOUT)
            elif drop_to is not None:
                completed = _relight._run_subprocess(exec_cmd, _COMPOSITOR_TIMEOUT, drop_to=drop_to)
            else:
                completed = _run_cmd(exec_cmd, _COMPOSITOR_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            logger.debug("Compositor probe %s failed: %s", name, exc)
            continue
        if completed.returncode != 0 or not completed.stdout:
            continue
        parsed_by_conn: dict[str, dict[str, Any]] = {}
        for conn in connectors:
            parsed = parser(
                completed.stdout,
                conn,
                require_card_match=require_map.get(conn, False),
            )
            if parsed:
                parsed_by_conn[conn] = parsed
        if parsed_by_conn:
            return name, parsed_by_conn
    return None, {}


def _probe_compositor(
    connector_suffix: str,
    *,
    compositor_runner: CompositorRunner | None,
    require_card_match: bool = False,
    session_context: _relight.SessionContext | None = None,
) -> tuple[str | None, dict[str, Any]]:
    comp_name, parsed_by_conn = _probe_compositor_batch(
        (connector_suffix,),
        compositor_runner=compositor_runner,
        require_card_match_by_connector={connector_suffix: require_card_match},
        session_context=session_context,
    )
    if comp_name is None:
        return None, {}
    return comp_name, parsed_by_conn.get(connector_suffix, {})


def _read_debugfs_layers(
    connector: str,
    *,
    debug_base: str,
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    card_num = extract_card_number(connector)
    suffix = extract_connector_suffix(connector)
    is_dp = _is_dp_connector_name(suffix)
    try:
        root = Path(debug_base).resolve(strict=True)
        card_dir = (root / card_num).resolve(strict=True)
        is_card_dir = card_dir.is_relative_to(root) and card_dir.is_dir()
    except PermissionError:
        return {}, {}, True
    except OSError:
        return {}, {}, False
    if not is_card_dir:
        return {}, {}, False

    access_limited = False
    atomic_data: dict[str, Any] = {}
    state_text, denied = _read_debugfs_text(card_dir / "state", _MAX_DEBUGFS_BYTES)
    if denied:
        access_limited = True
    if state_text:
        atomic_data = parse_drm_atomic_state(state_text, suffix)

    driver_data: dict[str, Any] = {}
    conn_dir = card_dir / suffix
    try:
        has_conn_dir = not conn_dir.is_symlink() and conn_dir.is_dir()
    except PermissionError:
        access_limited = True
        has_conn_dir = False
    except OSError:
        has_conn_dir = False
    if has_conn_dir:
        output_bpc, denied = _read_debugfs_text(conn_dir / "output_bpc", _MAX_SYSFS_BYTES)
        if denied:
            access_limited = True
        link_settings: str | None = None
        for link_name in ("dp_link_settings", "link_settings"):
            candidate_text, denied = _read_debugfs_text(conn_dir / link_name, _MAX_SYSFS_BYTES)
            if denied:
                access_limited = True
            if candidate_text:
                link_settings = candidate_text
                break
        amdgpu_parsed = parse_amdgpu_debugfs(output_bpc, link_settings, None, connector_type=suffix)
        for dsc_name in ("i915_dsc_fec_support", "dsc_fec_support", "dsc_info", "dsc_clock_en"):
            dsc_text, denied = _read_debugfs_text(conn_dir / dsc_name, _MAX_SYSFS_BYTES)
            if denied:
                access_limited = True
            if not dsc_text:
                continue
            dsc_parsed = parse_amdgpu_debugfs(None, None, dsc_text)
            if "dsc_active" not in amdgpu_parsed and "dsc_active" in dsc_parsed:
                amdgpu_parsed["dsc_active"] = dsc_parsed["dsc_active"]
            if is_dp:
                for cap_key, cap_val in _parse_dp_capabilities(dsc_text).items():
                    amdgpu_parsed.setdefault(cap_key, cap_val)
        if link_settings and is_dp:
            dp_lanes, dp_rate = _parse_dp_link_fields(_extract_amdgpu_current_link_segment(link_settings))
            if dp_lanes is not None:
                amdgpu_parsed["dp_lanes"] = dp_lanes
            if dp_rate is not None:
                amdgpu_parsed["dp_rate"] = dp_rate
            for cap_key, cap_val in _parse_dp_capabilities(link_settings).items():
                amdgpu_parsed.setdefault(cap_key, cap_val)
        if amdgpu_parsed:
            driver_data.update(amdgpu_parsed)

    for info_name in ("i915_display_info", "display_info"):
        info_text, denied = _read_debugfs_text(card_dir / info_name, _MAX_DEBUGFS_BYTES)
        if denied:
            access_limited = True
        if info_text:
            i915_parsed = parse_i915_display_info(info_text, suffix)
            if i915_parsed:
                driver_data.update(i915_parsed)
                break

    if not is_dp:
        for dp_key in ("dp_lanes", "dp_rate", "dp_fec_capable", "dp_dsc_capable", "dp_mst"):
            driver_data.pop(dp_key, None)

    return atomic_data, driver_data, access_limited


def _opt_bool(data: dict[str, Any], key: str) -> bool | None:
    value = data.get(key)
    return value if isinstance(value, bool) else None


def _opt_int(data: dict[str, Any], key: str) -> int | None:
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _opt_float(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            num = float(value)
        except OverflowError:
            return None
        if math.isfinite(num):
            return num
    return None


def _opt_str(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    return value if isinstance(value, str) and value else None


def merge_signal_readings(base: SignalReading, overlay: SignalReading) -> SignalReading:
    """Merge non-None fields from `overlay` onto `base`, combining sources and summary."""
    hdr_active = overlay.hdr_active if overlay.hdr_active is not None else base.hdr_active
    hdr_format = overlay.hdr_format if overlay.hdr_format is not None else base.hdr_format
    if overlay.hdr_active is False and overlay.hdr_format is None:
        hdr_format = None
    vrr_active = overlay.vrr_active if overlay.vrr_active is not None else base.vrr_active
    vrr_capable = overlay.vrr_capable if overlay.vrr_capable is not None else base.vrr_capable
    if vrr_active is True and vrr_capable is None:
        vrr_capable = True
    kernel_modes_present = bool(base.kernel_modes_present or overlay.kernel_modes_present)
    kernel_modes = (
        overlay.kernel_modes if (overlay.kernel_modes_present or overlay.kernel_modes) else base.kernel_modes
    )
    debugfs_enriched = bool(base.debugfs_enriched or overlay.debugfs_enriched)
    debugfs_access_limited = (
        False if debugfs_enriched else bool(base.debugfs_access_limited or overlay.debugfs_access_limited)
    )
    merged = SignalReading(
        connector=base.connector or overlay.connector,
        connected=overlay.connected if overlay.connected is not None else base.connected,
        enabled=overlay.enabled if overlay.enabled is not None else base.enabled,
        dpms=overlay.dpms if overlay.dpms is not None else base.dpms,
        driver=overlay.driver if overlay.driver is not None else base.driver,
        width=overlay.width if overlay.width is not None else base.width,
        height=overlay.height if overlay.height is not None else base.height,
        refresh_hz=overlay.refresh_hz if overlay.refresh_hz is not None else base.refresh_hz,
        bpc=overlay.bpc if overlay.bpc is not None else base.bpc,
        max_bpc=overlay.max_bpc if overlay.max_bpc is not None else base.max_bpc,
        pixel_format=overlay.pixel_format if overlay.pixel_format is not None else base.pixel_format,
        colorspace=overlay.colorspace if overlay.colorspace is not None else base.colorspace,
        framebuffer_format=(
            overlay.framebuffer_format if overlay.framebuffer_format is not None else base.framebuffer_format
        ),
        hdr_active=hdr_active,
        hdr_format=hdr_format,
        vrr_capable=vrr_capable,
        vrr_active=vrr_active,
        vrr_mode=overlay.vrr_mode if overlay.vrr_mode is not None else base.vrr_mode,
        link_status=overlay.link_status if overlay.link_status is not None else base.link_status,
        link_rate=overlay.link_rate if overlay.link_rate is not None else base.link_rate,
        dsc_active=overlay.dsc_active if overlay.dsc_active is not None else base.dsc_active,
        scale=overlay.scale if overlay.scale is not None else base.scale,
        preferred_mode=overlay.preferred_mode if overlay.preferred_mode is not None else base.preferred_mode,
        compositor=overlay.compositor if overlay.compositor is not None else base.compositor,
        dp_lanes=overlay.dp_lanes if overlay.dp_lanes is not None else base.dp_lanes,
        dp_rate=overlay.dp_rate if overlay.dp_rate is not None else base.dp_rate,
        dp_fec_capable=overlay.dp_fec_capable if overlay.dp_fec_capable is not None else base.dp_fec_capable,
        dp_dsc_capable=overlay.dp_dsc_capable if overlay.dp_dsc_capable is not None else base.dp_dsc_capable,
        dp_mst=overlay.dp_mst if overlay.dp_mst is not None else base.dp_mst,
        kernel_modes=kernel_modes,
        kernel_modes_present=kernel_modes_present,
        sources=tuple(dict.fromkeys((*base.sources, *overlay.sources))),
        debugfs_enriched=debugfs_enriched,
        debugfs_access_limited=debugfs_access_limited,
    )
    return replace(merged, summary=format_signal_summary(merged))


@dataclass
class _SignalAccumulator:
    sources: list[str] = field(default_factory=list)
    connected: bool | None = None
    enabled: bool | None = None
    dpms: str | None = None
    driver: str | None = None
    width: int | None = None
    height: int | None = None
    refresh_hz: float | None = None
    bpc: int | None = None
    max_bpc: int | None = None
    pixel_format: str | None = None
    colorspace: str | None = None
    framebuffer_format: str | None = None
    hdr_active: bool | None = None
    hdr_format: str | None = None
    vrr_capable: bool | None = None
    vrr_active: bool | None = None
    vrr_mode: str | None = None
    link_status: str | None = None
    link_rate: str | None = None
    dsc_active: bool | None = None
    scale: float | None = None
    preferred_mode: str | None = None
    compositor: str | None = None
    dp_lanes: int | None = None
    dp_rate: str | None = None
    dp_fec_capable: bool | None = None
    dp_dsc_capable: bool | None = None
    dp_mst: bool | None = None
    kernel_modes: tuple[str, ...] = ()
    kernel_modes_present: bool = False
    debugfs_enriched: bool = False
    debugfs_access_limited: bool = False


def _read_sysfs_layer(connector: str, drm_base: str) -> _SignalAccumulator:
    state = _SignalAccumulator()
    sysfs_preferred_mode: tuple[int, int] | None = None
    conn_dir = Path(drm_base) / connector
    if conn_dir.is_dir():
        state.sources.append("sysfs")
        status_text = _read_bounded_text(conn_dir / "status", 128)
        if status_text is not None:
            status_val = status_text.strip().lower()
            if status_val == "connected":
                state.connected = True
            elif status_val == "disconnected":
                state.connected = False

        enabled_text = _read_bounded_text(conn_dir / "enabled", 128)
        if enabled_text is not None:
            en_val = enabled_text.strip().lower()
            if en_val == "enabled":
                state.enabled = True
            elif en_val == "disabled":
                state.enabled = False

        dpms_text = _read_bounded_text(conn_dir / "dpms", 128)
        if dpms_text is not None and dpms_text.strip():
            state.dpms = dpms_text.strip()

        link_text = _read_bounded_text(conn_dir / "link_status", 128) or _read_bounded_text(
            conn_dir / "link-status", 128
        )
        if link_text is not None and link_text.strip():
            state.link_status = link_text.strip()

        state.driver = _read_connector_driver(connector, drm_base)
        modes_text = _read_bounded_text(conn_dir / "modes", _MAX_SYSFS_BYTES)
        state.kernel_modes_present = modes_text is not None
        sysfs_preferred_mode = _parse_sysfs_first_mode(modes_text)
        state.kernel_modes = _parse_sysfs_modes(modes_text)

    if state.connected is not False and sysfs_preferred_mode is not None:
        state.preferred_mode = f"{sysfs_preferred_mode[0]}x{sysfs_preferred_mode[1]}"
    return state


def _apply_compositor_layer(state: _SignalAccumulator, comp_name: str, comp_data: dict[str, Any]) -> None:
    state.compositor = comp_name
    state.sources.append("compositor")
    if state.connected is None:
        state.connected = _opt_bool(comp_data, "connected")
    if state.enabled is None:
        state.enabled = _opt_bool(comp_data, "enabled")
    if state.dpms is None:
        state.dpms = _opt_str(comp_data, "dpms")
    if state.link_status is None:
        state.link_status = _opt_str(comp_data, "link_status")
    state.width = _opt_int(comp_data, "width")
    state.height = _opt_int(comp_data, "height")
    state.refresh_hz = _opt_float(comp_data, "refresh_hz")
    state.bpc = _opt_int(comp_data, "bpc")
    state.max_bpc = _opt_int(comp_data, "max_bpc")
    state.pixel_format = _opt_str(comp_data, "pixel_format")
    state.colorspace = _opt_str(comp_data, "colorspace")
    state.framebuffer_format = _opt_str(comp_data, "framebuffer_format")
    state.hdr_active = _opt_bool(comp_data, "hdr_active")
    state.hdr_format = _opt_str(comp_data, "hdr_format")
    state.vrr_capable = _opt_bool(comp_data, "vrr_capable")
    state.vrr_active = _opt_bool(comp_data, "vrr_active")
    state.vrr_mode = _opt_str(comp_data, "vrr_mode")
    state.scale = _opt_float(comp_data, "scale")


def _build_signal_reading(connector: str, state: _SignalAccumulator) -> SignalReading:
    vrr_capable = True if (state.vrr_active is True and state.vrr_capable is None) else state.vrr_capable
    reading = SignalReading(
        connector=connector,
        connected=state.connected,
        enabled=state.enabled,
        dpms=state.dpms,
        driver=state.driver,
        width=state.width,
        height=state.height,
        refresh_hz=state.refresh_hz,
        bpc=state.bpc,
        max_bpc=state.max_bpc,
        pixel_format=state.pixel_format,
        colorspace=state.colorspace,
        framebuffer_format=state.framebuffer_format,
        hdr_active=state.hdr_active,
        hdr_format=state.hdr_format,
        vrr_capable=vrr_capable,
        vrr_active=state.vrr_active,
        vrr_mode=state.vrr_mode,
        link_status=state.link_status,
        link_rate=state.link_rate,
        dsc_active=state.dsc_active,
        scale=state.scale,
        preferred_mode=state.preferred_mode,
        compositor=state.compositor,
        dp_lanes=state.dp_lanes,
        dp_rate=state.dp_rate,
        dp_fec_capable=state.dp_fec_capable,
        dp_dsc_capable=state.dp_dsc_capable,
        dp_mst=state.dp_mst,
        kernel_modes=state.kernel_modes,
        kernel_modes_present=state.kernel_modes_present,
        sources=tuple(dict.fromkeys(state.sources)),
        debugfs_enriched=state.debugfs_enriched,
        debugfs_access_limited=state.debugfs_access_limited,
    )
    return replace(reading, summary=format_signal_summary(reading))


def _resolve_root_compositor_gate(
    *,
    drm_base: str,
    compositor_runner: CompositorRunner | None,
) -> tuple[bool, _relight.SessionContext | None]:
    if compositor_runner is not None:
        return True, None
    if os.path.abspath(drm_base) != _DEFAULT_DRM_BASE:
        return False, None
    if _is_root():
        ctx = _relight.capture_session_context()
        if ctx is None or ctx.uid <= 0 or ctx.gid <= 0 or not _has_graphical_session(ctx.env):
            return False, None
        return True, ctx
    return True, None


def read_local_compositor_signals(
    connectors: Sequence[str],
    *,
    drm_base: str = _DEFAULT_DRM_BASE,
    compositor_runner: CompositorRunner | None = None,
) -> dict[str, SignalReading]:
    """Read sysfs + compositor telemetry for multiple connectors using a single compositor CLI probe."""
    ordered: list[str] = []
    seen: set[str] = set()
    for connector in connectors:
        validate_connector(connector)
        if connector not in seen:
            seen.add(connector)
            ordered.append(connector)
    if not ordered:
        return {}

    states = {conn: _read_sysfs_layer(conn, drm_base) for conn in ordered}
    probe_targets = [conn for conn in ordered if states[conn].connected is not False]
    can_probe, root_ctx = _resolve_root_compositor_gate(
        drm_base=drm_base,
        compositor_runner=compositor_runner,
    )
    if probe_targets and can_probe:
        require_map = {conn: _suffix_ambiguous_across_cards(conn, drm_base) for conn in probe_targets}
        comp_name, parsed_by_conn = _probe_compositor_batch(
            probe_targets,
            compositor_runner=compositor_runner,
            require_card_match_by_connector=require_map,
            session_context=root_ctx,
        )
        if comp_name is not None:
            for conn, comp_data in parsed_by_conn.items():
                if comp_data:
                    _apply_compositor_layer(states[conn], comp_name, comp_data)

    return {conn: _build_signal_reading(conn, states[conn]) for conn in ordered}


def read_local_compositor_signal(
    connector: str,
    *,
    drm_base: str = _DEFAULT_DRM_BASE,
    compositor_runner: CompositorRunner | None = None,
) -> SignalReading:
    """Read sysfs + compositor telemetry for one connector without debugfs."""
    return read_local_compositor_signals(
        (connector,),
        drm_base=drm_base,
        compositor_runner=compositor_runner,
    )[connector]


def read_live_signal(
    connector: str,
    *,
    drm_base: str = _DEFAULT_DRM_BASE,
    debug_base: str = _DEFAULT_DEBUG_BASE,
    compositor_runner: CompositorRunner | None = None,
    allow_debugfs: bool | None = None,
    allow_compositor: bool = True,
    include_debugfs: bool = True,
) -> SignalReading:
    """Collect best-effort negotiated signal telemetry for one DRM connector."""
    validate_connector(connector)

    # Layer 1: Sysfs
    state = _read_sysfs_layer(connector, drm_base)

    # Layer 2: Compositor (unprivileged, or privilege-dropped when root; skipped when
    # disabled, non-host drm_base, or root without a valid non-root desktop session
    # unless a runner is injected)
    can_probe_compositor = False
    root_ctx: _relight.SessionContext | None = None
    if allow_compositor and state.connected is not False:
        can_probe_compositor, root_ctx = _resolve_root_compositor_gate(
            drm_base=drm_base,
            compositor_runner=compositor_runner,
        )
    if can_probe_compositor:
        suffix_ambiguous = _suffix_ambiguous_across_cards(connector, drm_base)
        if root_ctx is not None:
            try:
                comp_name, comp_data = _probe_compositor(
                    connector,
                    compositor_runner=compositor_runner,
                    require_card_match=suffix_ambiguous,
                    session_context=root_ctx,
                )
            except TypeError:
                comp_name, comp_data = _probe_compositor(
                    connector,
                    compositor_runner=compositor_runner,
                    require_card_match=suffix_ambiguous,
                )
        else:
            comp_name, comp_data = _probe_compositor(
                connector,
                compositor_runner=compositor_runner,
                require_card_match=suffix_ambiguous,
            )
        if comp_name is not None and comp_data:
            _apply_compositor_layer(state, comp_name, comp_data)

    # Layer 3: DRM / Driver debugfs enrichment (attempted when enabled; records PermissionError cleanly)
    should_read_debugfs = include_debugfs and allow_debugfs is not False
    if state.connected is not False and should_read_debugfs:
        try:
            atomic_data, driver_data, debugfs_perm_error = _read_debugfs_layers(
                connector,
                debug_base=debug_base,
            )
        except PermissionError:
            atomic_data, driver_data, debugfs_perm_error = {}, {}, True

        if atomic_data or driver_data:
            state.debugfs_enriched = True
            state.sources.append("debugfs")
        elif debugfs_perm_error:
            state.debugfs_access_limited = True

        mode_from_atomic = False
        if atomic_data:
            if state.enabled is None:
                state.enabled = _opt_bool(atomic_data, "enabled")
            aw = _opt_int(atomic_data, "width")
            ah = _opt_int(atomic_data, "height")
            if aw is not None and ah is not None:
                state.width, state.height = aw, ah
                mode_from_atomic = True
            if (ahz := _opt_float(atomic_data, "refresh_hz")) is not None:
                state.refresh_hz = ahz
                mode_from_atomic = True
            if (amax_bpc := _opt_int(atomic_data, "max_bpc")) is not None:
                state.max_bpc = amax_bpc
            if (acs := _opt_str(atomic_data, "colorspace")) is not None:
                state.colorspace = acs
            if (ahdr := _opt_bool(atomic_data, "hdr_active")) is not None:
                state.hdr_active = ahdr
                if not ahdr and _opt_str(atomic_data, "hdr_format") is None:
                    state.hdr_format = None
            if (ahdr_fmt := _opt_str(atomic_data, "hdr_format")) is not None:
                state.hdr_format = ahdr_fmt
            if (avrr_cap := _opt_bool(atomic_data, "vrr_capable")) is not None:
                state.vrr_capable = avrr_cap
            if (avrr := _opt_bool(atomic_data, "vrr_active")) is not None:
                state.vrr_active = avrr

        if driver_data:
            if state.connected is None:
                state.connected = _opt_bool(driver_data, "connected")
            if state.enabled is None:
                state.enabled = _opt_bool(driver_data, "enabled")
            dw = _opt_int(driver_data, "width")
            dh = _opt_int(driver_data, "height")
            if not mode_from_atomic and dw is not None and dh is not None:
                state.width, state.height = dw, dh
            if not mode_from_atomic and (dhz := _opt_float(driver_data, "refresh_hz")) is not None:
                state.refresh_hz = dhz
            if (dbpc := _opt_int(driver_data, "bpc")) is not None:
                state.bpc = dbpc
            if (dpf := _opt_str(driver_data, "pixel_format")) is not None:
                state.pixel_format = dpf
            if (drate := _opt_str(driver_data, "link_rate")) is not None:
                state.link_rate = drate
            if (ddsc := _opt_bool(driver_data, "dsc_active")) is not None:
                state.dsc_active = ddsc
            if (dvrr_cap := _opt_bool(driver_data, "vrr_capable")) is not None:
                state.vrr_capable = dvrr_cap
            if (dvrr := _opt_bool(driver_data, "vrr_active")) is not None:
                state.vrr_active = dvrr
            if _is_dp_connector_name(connector):
                if (ddp_lanes := _opt_int(driver_data, "dp_lanes")) is not None and 1 <= ddp_lanes <= 4:
                    state.dp_lanes = ddp_lanes
                if (ddp_rate := _opt_str(driver_data, "dp_rate")) is not None:
                    state.dp_rate = ddp_rate
                if (ddp_fec := _opt_bool(driver_data, "dp_fec_capable")) is not None:
                    state.dp_fec_capable = ddp_fec
                if (ddp_dsc := _opt_bool(driver_data, "dp_dsc_capable")) is not None:
                    state.dp_dsc_capable = ddp_dsc
                if (ddp_mst := _opt_bool(driver_data, "dp_mst")) is not None:
                    state.dp_mst = ddp_mst

    return _build_signal_reading(connector, state)


def read_all_live_signals(
    *,
    drm_base: str = _DEFAULT_DRM_BASE,
    debug_base: str = _DEFAULT_DEBUG_BASE,
    compositor_runner: CompositorRunner | None = None,
    allow_debugfs: bool | None = None,
    allow_compositor: bool = True,
    connected_only: bool = False,
) -> list[SignalReading]:
    """Read live negotiated signals across all DRM connectors in `drm_base`."""
    readings: list[SignalReading] = []
    for connector in system.list_drm_connectors(drm_base=drm_base):
        reading = read_live_signal(
            connector,
            drm_base=drm_base,
            debug_base=debug_base,
            compositor_runner=compositor_runner,
            allow_debugfs=allow_debugfs,
            allow_compositor=allow_compositor,
        )
        if connected_only and reading.connected is not True:
            continue
        readings.append(reading)
    return readings


def _link_rate_bandwidth_gbps(rate: str | None) -> tuple[float, bool] | None:
    if not rate:
        return None
    text = rate.strip()
    frl_label_m = re.search(
        r"\bFRL\s*(\d{1,2})\b(?!\s*(?:Gbps|Gbit/s|GT/s|MHz|kHz))",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if frl_label_m:
        gbps = _HDMI_FRL_CODE_GBPS.get(int(frl_label_m.group(1)))
        if gbps is not None:
            return float(gbps), True

    frl_m = re.search(r"\b(\d{1,3}(?:\.\d{1,3})?)G(\d{1,2})L\b", text, re.ASCII | re.IGNORECASE)
    if frl_m:
        per_lane = float(frl_m.group(1))
        frl_lanes = int(frl_m.group(2))
        if math.isfinite(per_lane) and per_lane > 0 and 1 <= frl_lanes <= 8:
            return per_lane * frl_lanes, True

    lanes: int | None = None
    lanes_m = re.search(r"\b(\d{1,2})\s*lanes?\b|\bx\s*(\d{1,2})\b", text, re.ASCII | re.IGNORECASE)
    if lanes_m:
        lane_val = int(lanes_m.group(1) or lanes_m.group(2))
        if 1 <= lane_val <= 8:
            lanes = lane_val

    dp_m = re.search(r"\b(UHBR20|UHBR13\.5|UHBR10|HBR3|HBR2|HBR|RBR)\b", text, re.ASCII | re.IGNORECASE)
    if dp_m:
        per_lane = _DP_LANE_RATE_GBPS[dp_m.group(1).upper()]
        return (per_lane * lanes, True) if lanes is not None else (per_lane, False)

    gbps_m = re.search(
        r"\b(\d{1,4}(?:\.\d{1,4})?)\s*(?:Gbps|Gbit/s|GT/s)\b",
        text,
        re.ASCII | re.IGNORECASE,
    )
    if gbps_m:
        val = float(gbps_m.group(1))
        if math.isfinite(val) and val > 0:
            return (val * lanes, True) if lanes is not None else (val, False)

    mhz_m = re.search(r"\b(\d{1,6}(?:\.\d{1,4})?)\s*MHz\b", text, re.ASCII | re.IGNORECASE)
    if mhz_m:
        mhz_val = float(mhz_m.group(1))
        if math.isfinite(mhz_val) and mhz_val > 0:
            return mhz_val * 30.0 / 1000.0, True

    return None


def diff_signals(before: SignalReading, after: SignalReading) -> SignalDiff:
    """Compare two negotiated signal snapshots and flag regressions or downgrades."""
    changes: list[SignalChange] = []
    downgrades: list[str] = []

    def _add(
        field_name: str,
        label: str,
        old: Any,
        new: Any,
        severity: SignalSeverity,
        message: str,
        *,
        is_downgrade: bool = False,
    ) -> None:
        changes.append(
            SignalChange(
                field=field_name,
                label=label,
                before=old,
                after=new,
                severity=severity,
                message=message,
            )
        )
        if is_downgrade:
            downgrades.append(message)

    # Connection / active status
    if after.connected is False and before.connected is not False:
        _add(
            "connected",
            "Connection",
            before.connected,
            after.connected,
            "danger",
            "Output became disconnected",
            is_downgrade=True,
        )
    elif before.connected is not None and after.connected is not None and before.connected != after.connected:
        _add("connected", "Connection", before.connected, after.connected, "info", "Output connected")

    if after.enabled is False and before.enabled is not False:
        _add(
            "enabled",
            "Output state",
            before.enabled,
            after.enabled,
            "danger",
            "Output became disabled",
            is_downgrade=True,
        )
    elif before.enabled is not None and after.enabled is not None and before.enabled != after.enabled:
        _add("enabled", "Output state", before.enabled, after.enabled, "info", "Output enabled")

    before_dpms = before.dpms.lower() if before.dpms is not None else None
    after_dpms = after.dpms.lower() if after.dpms is not None else None
    if after_dpms == "off" and before_dpms != "off":
        msg = (
            f"DPMS changed from {before.dpms} to {after.dpms} (display off)"
            if before.dpms is not None
            else f"DPMS entered {after.dpms} state (display off)"
        )
        _add("dpms", "DPMS", before.dpms, after.dpms, "danger", msg, is_downgrade=True)
    elif before_dpms is not None and after_dpms is not None and before_dpms != after_dpms:
        _add("dpms", "DPMS", before.dpms, after.dpms, "info", f"DPMS changed from {before.dpms} to {after.dpms}")

    # Resolution
    if (
        before.width is not None
        and before.height is not None
        and after.width is not None
        and after.height is not None
        and (before.width, before.height) != (after.width, after.height)
    ):
        old_res = f"{before.width}×{before.height}"
        new_res = f"{after.width}×{after.height}"
        if after.width * after.height < before.width * before.height:
            _add(
                "resolution",
                "Resolution",
                old_res,
                new_res,
                "warning",
                f"Resolution dropped from {old_res} to {new_res}",
                is_downgrade=True,
            )
        else:
            _add(
                "resolution",
                "Resolution",
                old_res,
                new_res,
                "info",
                f"Resolution changed from {old_res} to {new_res}",
            )

    # Refresh rate (0.15 Hz jitter tolerance; > 0.5 Hz drop is a downgrade)
    if before.refresh_hz is not None and after.refresh_hz is not None:
        delta_hz = after.refresh_hz - before.refresh_hz
        if abs(delta_hz) > _REFRESH_TOLERANCE_HZ:
            if before.refresh_hz - after.refresh_hz > _REFRESH_DOWNGRADE_HZ:
                _add(
                    "refresh_hz",
                    "Refresh rate",
                    before.refresh_hz,
                    after.refresh_hz,
                    "warning",
                    f"Refresh rate dropped from {before.refresh_hz:.2f} Hz to {after.refresh_hz:.2f} Hz",
                    is_downgrade=True,
                )
            else:
                verb = "increased" if delta_hz > 0 else "changed"
                _add(
                    "refresh_hz",
                    "Refresh rate",
                    before.refresh_hz,
                    after.refresh_hz,
                    "info",
                    f"Refresh rate {verb} from {before.refresh_hz:.2f} Hz to {after.refresh_hz:.2f} Hz",
                )

    # Bit depth
    if before.bpc is not None and after.bpc is not None and before.bpc != after.bpc:
        if after.bpc < before.bpc:
            _add(
                "bpc",
                "Bit depth",
                before.bpc,
                after.bpc,
                "warning",
                f"Color depth dropped from {before.bpc}-bit to {after.bpc}-bit",
                is_downgrade=True,
            )
        else:
            _add(
                "bpc",
                "Bit depth",
                before.bpc,
                after.bpc,
                "info",
                f"Color depth increased from {before.bpc}-bit to {after.bpc}-bit",
            )

    # Pixel format
    if before.pixel_format is not None and after.pixel_format is not None:
        old_pf = before.pixel_format.strip().lower()
        new_pf = after.pixel_format.strip().lower()
        if old_pf != new_pf:
            degraded = (old_pf in _FULL_CHROMA_FORMATS and new_pf in _SUBSAMPLED_FORMATS) or (
                old_pf in {"ycbcr 4:2:2", "ycbcr422"} and new_pf in {"ycbcr 4:2:0", "ycbcr420"}
            )
            if degraded:
                _add(
                    "pixel_format",
                    "Pixel format",
                    before.pixel_format,
                    after.pixel_format,
                    "warning",
                    f"Pixel format degraded from {before.pixel_format} to {after.pixel_format} (chroma subsampling)",
                    is_downgrade=True,
                )
            else:
                _add(
                    "pixel_format",
                    "Pixel format",
                    before.pixel_format,
                    after.pixel_format,
                    "info",
                    f"Pixel format changed from {before.pixel_format} to {after.pixel_format}",
                )

    # HDR
    if before.hdr_active is not None and after.hdr_active is not None and before.hdr_active != after.hdr_active:
        if before.hdr_active and not after.hdr_active:
            prior_hdr = before.hdr_format or "HDR"
            _add(
                "hdr_active",
                "HDR",
                before.hdr_active,
                after.hdr_active,
                "warning",
                f"HDR turned off (was {prior_hdr})",
                is_downgrade=True,
            )
        else:
            next_hdr = after.hdr_format or "HDR"
            _add(
                "hdr_active",
                "HDR",
                before.hdr_active,
                after.hdr_active,
                "info",
                f"HDR turned on ({next_hdr})",
            )
    elif (
        before.hdr_active is not False
        and after.hdr_active is not False
        and before.hdr_format is not None
        and after.hdr_format is not None
        and before.hdr_format != after.hdr_format
    ):
        _add(
            "hdr_format",
            "HDR format",
            before.hdr_format,
            after.hdr_format,
            "info",
            f"HDR format changed from {before.hdr_format} to {after.hdr_format}",
        )

    # VRR
    if before.vrr_active is not None and after.vrr_active is not None and before.vrr_active != after.vrr_active:
        if before.vrr_active and not after.vrr_active:
            _add(
                "vrr_active",
                "VRR",
                before.vrr_active,
                after.vrr_active,
                "warning",
                "VRR turned off (was on)",
                is_downgrade=True,
            )
        else:
            _add("vrr_active", "VRR", before.vrr_active, after.vrr_active, "info", "VRR turned on")

    # Link status
    before_link = before.link_status.lower() if before.link_status is not None else None
    after_link = after.link_status.lower() if after.link_status is not None else None
    if after_link == "bad" and before_link != "bad":
        msg = (
            f"Link status degraded from {before.link_status} to {after.link_status}"
            if before.link_status is not None
            else f"Link status is {after.link_status}"
        )
        _add("link_status", "Link status", before.link_status, after.link_status, "danger", msg, is_downgrade=True)
    elif before_link is not None and after_link is not None and before_link != after_link:
        _add(
            "link_status",
            "Link status",
            before.link_status,
            after.link_status,
            "info",
            f"Link status changed from {before.link_status} to {after.link_status}",
        )

    # Link rate
    if before.link_rate is not None and after.link_rate is not None and before.link_rate != after.link_rate:
        before_bw = _link_rate_bandwidth_gbps(before.link_rate)
        after_bw = _link_rate_bandwidth_gbps(after.link_rate)
        rate_dropped = (
            before_bw is not None
            and after_bw is not None
            and before_bw[1] == after_bw[1]
            and after_bw[0] < before_bw[0] - 1e-6
        )
        if rate_dropped:
            _add(
                "link_rate",
                "Link rate",
                before.link_rate,
                after.link_rate,
                "warning",
                f"Link rate dropped from {before.link_rate} to {after.link_rate}",
                is_downgrade=True,
            )
        else:
            _add(
                "link_rate",
                "Link rate",
                before.link_rate,
                after.link_rate,
                "info",
                f"Link rate changed from {before.link_rate} to {after.link_rate}",
            )

    # DSC
    if before.dsc_active is not None and after.dsc_active is not None and before.dsc_active != after.dsc_active:
        _add(
            "dsc_active",
            "DSC",
            before.dsc_active,
            after.dsc_active,
            "info",
            "DSC enabled" if after.dsc_active else "DSC disabled",
        )

    return SignalDiff(
        connector=after.connector or before.connector,
        changed=bool(changes),
        changes=tuple(changes),
        downgrades=tuple(downgrades),
    )


def format_signal_summary(reading: SignalReading) -> str:
    """Format a concise one-line summary of the live negotiated signal."""
    if reading.connected is False:
        return "Disconnected"
    if reading.enabled is False:
        disabled_parts: list[str] = ["Disabled"]
        if reading.dpms and reading.dpms.lower() != "on":
            disabled_parts.append(f"DPMS {reading.dpms}")
        if reading.link_status and reading.link_status.lower() != "good":
            disabled_parts.append(f"Link {reading.link_status}")
        return " · ".join(disabled_parts)

    parts: list[str] = []

    if reading.width is not None and reading.height is not None:
        if reading.refresh_hz is not None:
            parts.append(
                format_mode_line(reading.width, reading.height, False, reading.refresh_hz).replace("x", "×", 1)
            )
        else:
            parts.append(f"{reading.width}×{reading.height}")
    elif reading.refresh_hz is not None:
        parts.append(f"{reading.refresh_hz:.2f} Hz")

    if reading.bpc is not None and reading.pixel_format:
        parts.append(f"{reading.bpc}-bit {reading.pixel_format}")
    elif reading.bpc is not None:
        parts.append(f"{reading.bpc}-bit")
    elif reading.pixel_format:
        parts.append(reading.pixel_format)
    else:
        if reading.max_bpc is not None:
            parts.append(f"max {reading.max_bpc}-bit")
        if reading.colorspace and reading.colorspace.strip().lower() not in {"default", "unknown", "none"}:
            parts.append(f"colorspace {reading.colorspace}")
        if reading.max_bpc is None and reading.framebuffer_format:
            parts.append(f"fb {reading.framebuffer_format}")

    if reading.vrr_active is True:
        parts.append("VRR on")
    elif reading.vrr_mode and reading.vrr_mode.lower() in {"auto", "automatic"}:
        parts.append("VRR auto (fullscreen)")
    elif reading.vrr_active is False:
        parts.append("VRR off")

    if reading.hdr_active is True:
        parts.append(reading.hdr_format or "HDR")
    elif reading.hdr_active is False:
        parts.append("SDR")
    elif reading.hdr_format:
        parts.append(reading.hdr_format)

    if reading.dsc_active is True:
        parts.append("DSC")

    if reading.link_rate:
        parts.append(reading.link_rate)

    if reading.link_status:
        parts.append(f"Link {reading.link_status}")

    if reading.dpms and reading.dpms.lower() != "on":
        parts.append(f"DPMS {reading.dpms}")

    return " · ".join(parts) if parts else "No mode reported"


def _status_label(reading: SignalReading) -> str:
    if reading.connected is False:
        return "disconnected"
    if reading.enabled is False:
        return "disabled"
    if reading.dpms and reading.dpms.lower() != "on":
        return f"dpms:{reading.dpms.lower()}"
    if reading.connected is True:
        return "connected"
    return "unknown"


def format_signal_table(readings: Sequence[SignalReading]) -> str:
    """Format an aligned multi-column CLI table for `edid-wizard signal`."""
    if not readings:
        return "No DRM connectors found."

    headers = ("CONNECTOR", "STATUS", "DRIVER", "SIGNAL", "SOURCES")
    rows: list[tuple[str, str, str, str, str]] = []
    for reading in readings:
        summary = reading.summary or format_signal_summary(reading)
        sources = ", ".join(reading.sources) if reading.sources else "-"
        rows.append(
            (
                reading.connector,
                _status_label(reading),
                reading.driver or "-",
                summary,
                sources,
            )
        )

    widths = [max(len(headers[col]), *(len(row[col]) for row in rows)) for col in range(len(headers))]

    def _fmt_row(values: tuple[str, ...]) -> str:
        padded = [values[i].ljust(widths[i]) for i in range(len(values) - 1)]
        padded.append(values[-1])
        return "  ".join(padded).rstrip()

    lines = [
        _fmt_row(headers),
        _fmt_row(tuple("-" * w for w in widths)),
        *(_fmt_row(row) for row in rows),
    ]
    return "\n".join(lines)
