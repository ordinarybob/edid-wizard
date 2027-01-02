"""Pre-trial KMS/compositor layout capture and escalating post-rollback relight."""

from __future__ import annotations

import dataclasses
import errno
import json
import math
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._atomic import atomic_write
from ._logging import get_logger
from ._naming import extract_connector_suffix, validate_connector

logger = get_logger(__name__)

_MAX_LAYOUT_BYTES = 512 * 1024
_MAX_KSCREEN_FILES = 32
_MAX_KSCREEN_BYTES = 64 * 1024
_CMD_TIMEOUT = 5.0
_MAX_ENV_VALUE_LEN = 1024
_SESSION_ENV_ALLOWLIST: tuple[str, ...] = (
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
    "WAYLAND_DISPLAY",
    "DISPLAY",
    "XAUTHORITY",
    "SWAYSOCK",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CURRENT_DESKTOP",
)
_ABS_PATH_ENV_KEYS: frozenset[str] = frozenset({
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "SWAYSOCK",
    "XAUTHORITY",
})
SESSION_ENV_ALLOWLIST: tuple[str, ...] = _SESSION_ENV_ALLOWLIST
ABS_PATH_ENV_KEYS: frozenset[str] = _ABS_PATH_ENV_KEYS
_VALID_MODE_COMPOSITORS: frozenset[str] = frozenset({"kde", "sway", "hyprland", "gnome", "x11"})
_SAFE_PORT_TOKEN_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9-]{0,63}\Z", re.ASCII)
_SAFE_OUTPUT_TOKEN_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_SAFE_DECIMAL_RE = re.compile(r"\A\d{1,2}(?:\.\d{1,4})?\Z", re.ASCII)
_SAFE_HYPR_POS_RE = re.compile(r"\A(?:auto|(-?\d{1,6})x(-?\d{1,6}))\Z", re.ASCII)
_MAX_MODE_SWITCHES = 16
_MODE_DIM_MIN = 320
_MODE_DIM_MAX = 16384
_MODE_HZ_MIN = 10.0
_MODE_HZ_MAX = 1000.0
_MAX_HYPR_POS = 65536
_SAFE_HYPR_TOKEN_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z", re.ASCII)
_ALLOWED_MODE_SWITCH_KEYS: frozenset[str] = frozenset({
    "connector",
    "port",
    "compositor",
    "output_name",
    "compositor_output",
    "previous_mode",
    "applied_mode",
    "applied",
    "uncertain",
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
_ALLOWED_MODE_SPEC_KEYS: frozenset[str] = frozenset({"width", "height", "refresh_hz"})
_GDCTL_MONITOR_RE = re.compile(r"Monitor\s+([A-Za-z0-9-]+)\b")
_NAMED_LAYOUT_RELS = (
    Path(".config/monitors.xml"),
    Path(".config/xfce4/xfconf/xfce-perchannel-xml/displays.xml"),
)


@dataclass(frozen=True)
class SessionContext:
    uid: int
    gid: int
    home: Path
    env: dict[str, str]


@dataclass(frozen=True)
class ConnectorKmsState:
    enabled: str | None = None
    dpms: str | None = None
    status: str | None = None
    link_status: str | None = None
    preferred_mode: str | None = None


@dataclass(frozen=True)
class PreTrialDisplayState:
    kms: dict[str, ConnectorKmsState]
    layout_files: dict[str, bytes]
    layout_dirs: tuple[str, ...]
    captured_at: float
    session_context: SessionContext | None = None
    layout_meta: dict[str, tuple[int, int, int]] = field(default_factory=dict)
    mode_switches: tuple[dict[str, Any], ...] = ()


Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _valid_session_env_value(key: str, value: str) -> bool:
    if not value or len(value) > _MAX_ENV_VALUE_LEN:
        return False
    if any(ch in value for ch in ("\0", "\r", "\n")):
        return False
    if key in _ABS_PATH_ENV_KEYS:
        if not value.startswith("/") or ".." in Path(value).parts:
            return False
    elif key == "DBUS_SESSION_BUS_ADDRESS":
        if not value.startswith("unix:"):
            return False
    elif key == "DISPLAY":
        if any(ch.isspace() for ch in value) or ":" not in value:
            return False
    elif key == "WAYLAND_DISPLAY":
        if any(ch.isspace() for ch in value) or ".." in Path(value).parts:
            return False
    elif key == "HYPRLAND_INSTANCE_SIGNATURE":
        return not ("/" in value or ".." in value or any(ch.isspace() for ch in value))
    return True


valid_session_env_value = _valid_session_env_value


def _validate_mode_spec(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    if not set(raw.keys()).issubset(_ALLOWED_MODE_SPEC_KEYS):
        return None
    width = raw.get("width")
    height = raw.get("height")
    raw_hz = raw.get("refresh_hz")
    if not isinstance(width, int) or isinstance(width, bool) or not (_MODE_DIM_MIN <= width <= _MODE_DIM_MAX):
        return None
    if not isinstance(height, int) or isinstance(height, bool) or not (_MODE_DIM_MIN <= height <= _MODE_DIM_MAX):
        return None
    if not isinstance(raw_hz, (int, float)) or isinstance(raw_hz, bool):
        return None
    try:
        hz = float(raw_hz)
    except OverflowError:
        return None
    if not math.isfinite(hz) or not (_MODE_HZ_MIN <= hz <= _MODE_HZ_MAX):
        return None
    return {"width": width, "height": height, "refresh_hz": hz}


def validate_mode_switch_entry(raw: Any) -> dict[str, Any] | None:
    """Strictly validate a persisted watchdog/relight compositor mode-switch entry."""
    if not isinstance(raw, Mapping):
        return None
    if any(not isinstance(key, str) or key not in _ALLOWED_MODE_SWITCH_KEYS for key in raw):
        return None

    connector = raw.get("connector")
    if not isinstance(connector, str):
        return None
    try:
        validate_connector(connector)
    except ValueError:
        return None
    expected_port = extract_connector_suffix(connector)
    if not _SAFE_PORT_TOKEN_RE.fullmatch(expected_port):
        return None

    raw_port = raw.get("port")
    if raw_port is None:
        port = expected_port
    elif isinstance(raw_port, str) and _SAFE_PORT_TOKEN_RE.fullmatch(raw_port) and raw_port == expected_port:
        port = raw_port
    else:
        return None

    compositor = raw.get("compositor")
    if not isinstance(compositor, str) or compositor not in _VALID_MODE_COMPOSITORS:
        return None

    previous_mode = _validate_mode_spec(raw.get("previous_mode"))
    if previous_mode is None:
        return None

    raw_applied_mode = raw.get("applied_mode")
    applied_mode: dict[str, Any] | None = None
    if raw_applied_mode is not None:
        applied_mode = _validate_mode_spec(raw_applied_mode)
        if applied_mode is None:
            return None

    has_applied = "applied" in raw and raw["applied"] is not None
    has_uncertain = "uncertain" in raw and raw["uncertain"] is not None
    if has_applied:
        if not isinstance(raw["applied"], bool):
            return None
        applied = raw["applied"]
    else:
        applied = not has_uncertain
    if has_uncertain:
        if not isinstance(raw["uncertain"], bool):
            return None
        uncertain = raw["uncertain"]
    else:
        uncertain = False
    if not (applied or uncertain):
        return None

    def _validate_output(val: Any) -> str | None:
        if val is None:
            return None
        if isinstance(val, str) and _SAFE_OUTPUT_TOKEN_RE.fullmatch(val) and ".." not in val:
            return val
        return ""

    out_a = _validate_output(raw.get("output_name"))
    out_b = _validate_output(raw.get("compositor_output"))
    if out_a == "" or out_b == "":
        return None
    if out_a is not None and out_b is not None and out_a != out_b:
        return None
    output_name = out_a if out_a is not None else out_b

    raw_gdctl_scale = raw.get("gdctl_scale")
    gdctl_scale: str | None = None
    if raw_gdctl_scale is not None:
        if not isinstance(raw_gdctl_scale, str) or not _SAFE_DECIMAL_RE.fullmatch(raw_gdctl_scale):
            return None
        scale_val = float(raw_gdctl_scale)
        if not math.isfinite(scale_val) or not (0.5 <= scale_val <= 4.0):
            return None
        gdctl_scale = raw_gdctl_scale

    raw_gdctl_vrr = raw.get("gdctl_vrr", False)
    if not isinstance(raw_gdctl_vrr, bool):
        return None

    raw_hypr_pos = raw.get("hyprland_pos")
    hyprland_pos: str | None = None
    if raw_hypr_pos is not None:
        if not isinstance(raw_hypr_pos, str):
            return None
        pos_m = _SAFE_HYPR_POS_RE.fullmatch(raw_hypr_pos)
        if pos_m is None:
            return None
        if (
            pos_m.group(1) is not None
            and pos_m.group(2) is not None
            and (abs(int(pos_m.group(1))) > _MAX_HYPR_POS or abs(int(pos_m.group(2))) > _MAX_HYPR_POS)
        ):
            return None
        hyprland_pos = raw_hypr_pos

    raw_hypr_scale = raw.get("hyprland_scale")
    hyprland_scale: str | None = None
    if raw_hypr_scale is not None:
        if not isinstance(raw_hypr_scale, str):
            return None
        if raw_hypr_scale == "auto":
            hyprland_scale = "auto"
        elif _SAFE_DECIMAL_RE.fullmatch(raw_hypr_scale):
            hscale_val = float(raw_hypr_scale)
            if not math.isfinite(hscale_val) or not (0.1 <= hscale_val <= 10.0):
                return None
            hyprland_scale = raw_hypr_scale
        else:
            return None

    raw_hypr_transform = raw.get("hyprland_transform")
    hyprland_transform: int | None = None
    if raw_hypr_transform is not None:
        if isinstance(raw_hypr_transform, bool) or not isinstance(raw_hypr_transform, int):
            return None
        if not (0 <= raw_hypr_transform <= 7):
            return None
        hyprland_transform = raw_hypr_transform

    raw_hypr_vrr = raw.get("hyprland_vrr")
    hyprland_vrr: bool | None = None
    if raw_hypr_vrr is not None:
        if not isinstance(raw_hypr_vrr, bool):
            return None
        hyprland_vrr = raw_hypr_vrr

    raw_hypr_bitdepth = raw.get("hyprland_bitdepth")
    hyprland_bitdepth: int | None = None
    if raw_hypr_bitdepth is not None:
        if isinstance(raw_hypr_bitdepth, bool) or not isinstance(raw_hypr_bitdepth, int):
            return None
        if raw_hypr_bitdepth not in (8, 10):
            return None
        hyprland_bitdepth = raw_hypr_bitdepth

    def _validate_hypr_token(val: Any) -> str | None:
        if val is None:
            return None
        if isinstance(val, str) and _SAFE_HYPR_TOKEN_RE.fullmatch(val) and ".." not in val:
            return val
        return ""

    hyprland_color_management = _validate_hypr_token(raw.get("hyprland_color_management"))
    hyprland_current_format = _validate_hypr_token(raw.get("hyprland_current_format"))
    hyprland_mirror_of = _validate_hypr_token(raw.get("hyprland_mirror_of"))
    if "" in (hyprland_color_management, hyprland_current_format, hyprland_mirror_of):
        return None

    normalized: dict[str, Any] = {
        "connector": connector,
        "port": port,
        "compositor": compositor,
        "previous_mode": previous_mode,
        "applied": applied,
        "uncertain": uncertain,
        "gdctl_vrr": raw_gdctl_vrr,
    }
    if output_name is not None:
        normalized["output_name"] = output_name
    if applied_mode is not None:
        normalized["applied_mode"] = applied_mode
    if gdctl_scale is not None:
        normalized["gdctl_scale"] = gdctl_scale
    if hyprland_pos is not None:
        normalized["hyprland_pos"] = hyprland_pos
    if hyprland_scale is not None:
        normalized["hyprland_scale"] = hyprland_scale
    if hyprland_transform is not None:
        normalized["hyprland_transform"] = hyprland_transform
    if hyprland_vrr is not None:
        normalized["hyprland_vrr"] = hyprland_vrr
    if hyprland_bitdepth is not None:
        normalized["hyprland_bitdepth"] = hyprland_bitdepth
    if hyprland_color_management is not None:
        normalized["hyprland_color_management"] = hyprland_color_management
    if hyprland_current_format is not None:
        normalized["hyprland_current_format"] = hyprland_current_format
    if hyprland_mirror_of is not None:
        normalized["hyprland_mirror_of"] = hyprland_mirror_of
    return normalized


def merge_mode_switch_entries(
    existing: Sequence[Mapping[str, Any]],
    entry: Mapping[str, Any],
) -> tuple[dict[str, Any], ...] | None:
    """Validate and upsert a mode-switch entry, deduplicating by connector."""
    validated = validate_mode_switch_entry(entry)
    if validated is None:
        return None
    kept: list[dict[str, Any]] = []
    for item in existing:
        clean = validate_mode_switch_entry(item)
        if clean is not None and clean["connector"] != validated["connector"]:
            kept.append(clean)
    if len(kept) >= _MAX_MODE_SWITCHES:
        return None
    kept.append(validated)
    return tuple(kept)


def _copy_mode_switch_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    copied = dict(entry)
    for mode_key in ("previous_mode", "applied_mode"):
        if isinstance(copied.get(mode_key), Mapping):
            copied[mode_key] = dict(copied[mode_key])
    return copied


def _filter_session_env(raw_env: Mapping[str, Any] | None) -> dict[str, str]:
    if not isinstance(raw_env, Mapping):
        return {}
    filtered: dict[str, str] = {}
    for key in _SESSION_ENV_ALLOWLIST:
        value = raw_env.get(key)
        if isinstance(value, str) and _valid_session_env_value(key, value):
            filtered[key] = value
    return filtered


def _parse_uid(value: Any, *, allow_zero: bool) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        uid = value
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped.isascii() or not stripped.isdigit():
            return None
        uid = int(stripped)
    else:
        return None
    if uid < 0 or (not allow_zero and uid == 0):
        return None
    return uid


def _synthesize_runtime_env(uid: int, env: dict[str, str]) -> dict[str, str]:
    if os.name != "posix" or uid <= 0:
        return env
    result = dict(env)
    if "XDG_RUNTIME_DIR" not in result:
        runtime_dir = Path(f"/run/user/{uid}")
        try:
            info = runtime_dir.lstat()
            if stat.S_ISDIR(info.st_mode) and info.st_uid == uid:
                result["XDG_RUNTIME_DIR"] = str(runtime_dir)
        except OSError:
            pass
    if "DBUS_SESSION_BUS_ADDRESS" not in result and "XDG_RUNTIME_DIR" in result:
        bus_path = Path(result["XDG_RUNTIME_DIR"]) / "bus"
        try:
            info = bus_path.lstat()
            if stat.S_ISSOCK(info.st_mode) and info.st_uid == uid:
                result["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus_path}"
        except OSError:
            pass
    return result


def resolve_authoritative_invoker_uid(
    env: Mapping[str, str] | None = None,
) -> tuple[int | None, bool]:
    """Resolve invoking non-root UID from PKEXEC_UID / SUDO_UID.

    Returns ``(uid, pkexec_blocked)``. When ``PKEXEC_UID`` is present in ``env``,
    it is strictly authoritative and never falls back to ``SUDO_UID``: a positive
    ASCII decimal UID returns ``(uid, False)``, while ``"0"``, empty, whitespace,
    non-ASCII digits, or any malformed value returns ``(None, True)``.
    """
    source = os.environ if env is None else env
    if "PKEXEC_UID" in source:
        raw = source["PKEXEC_UID"]
        if isinstance(raw, str) and 0 < len(raw) <= 20 and raw.isascii() and raw.isdigit():
            uid = int(raw)
            if uid > 0:
                return uid, False
        return None, True
    if "SUDO_UID" in source:
        raw = source["SUDO_UID"]
        if isinstance(raw, str) and 0 < len(raw) <= 20 and raw.isascii() and raw.isdigit():
            uid = int(raw)
            if uid > 0:
                return uid, False
    return None, False


def capture_session_context(raw: Mapping[str, Any] | None = None) -> SessionContext | None:
    """Resolve the desktop user's UID/GID, home, and allowlisted session environment."""
    if os.name != "posix":
        return None
    import pwd

    auth_uid, pkexec_blocked = resolve_authoritative_invoker_uid()
    if pkexec_blocked:
        return None
    uid: int | None = None
    if auth_uid is not None:
        if isinstance(raw, Mapping) and "session_uid" in raw and raw["session_uid"] is not None:
            supplied = _parse_uid(raw.get("session_uid"), allow_zero=False)
            if supplied is None or supplied != auth_uid:
                return None
        uid = auth_uid
    elif isinstance(raw, Mapping) and "session_uid" in raw:
        uid = _parse_uid(raw.get("session_uid"), allow_zero=False)
    if uid is None:
        return None
    try:
        pw = pwd.getpwuid(uid)
    except KeyError:
        return None
    if pw.pw_uid <= 0 or pw.pw_gid <= 0:
        return None
    home = Path(pw.pw_dir)
    try:
        if home.is_symlink() or not home.is_dir():
            return None
    except OSError:
        return None
    raw_env: Mapping[str, Any] | None
    if isinstance(raw, Mapping) and isinstance(raw.get("session_env"), Mapping):
        raw_env = raw["session_env"]
    else:
        raw_env = os.environ
    env = _synthesize_runtime_env(pw.pw_uid, _filter_session_env(raw_env))
    return SessionContext(uid=pw.pw_uid, gid=pw.pw_gid, home=home, env=env)


def _read_sysfs_text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None


def read_kms_state(connector: str, *, drm_base: str = "/sys/class/drm") -> ConnectorKmsState:
    from . import system

    root = Path(drm_base) / connector
    modes_raw = _read_sysfs_text(root / "modes")
    preferred = modes_raw.splitlines()[0].strip() if modes_raw else None
    link = system.read_connector_link_status(connector, drm_base=drm_base)
    return ConnectorKmsState(
        enabled=_read_sysfs_text(root / "enabled"),
        dpms=_read_sysfs_text(root / "dpms"),
        status=_read_sysfs_text(root / "status"),
        link_status=link,
        preferred_mode=preferred,
    )


def _discover_session_homes(
    drm_base: str,
    session_homes: Sequence[Path] | None,
    *,
    session_context: SessionContext | None = None,
) -> list[Path]:
    if session_homes is not None:
        return [Path(p) for p in session_homes]
    if os.path.abspath(drm_base) != "/sys/class/drm":
        return []
    if session_context is not None:
        if session_context.uid <= 0 or session_context.gid <= 0:
            return []
        try:
            if session_context.home.is_dir() and not session_context.home.is_symlink():
                return [session_context.home]
        except OSError:
            pass
        return []
    if os.name == "posix":
        import pwd

        uid, pkexec_blocked = resolve_authoritative_invoker_uid()
        if pkexec_blocked or uid is None:
            return []
        try:
            pw = pwd.getpwuid(uid)
            if pw.pw_uid <= 0 or pw.pw_gid <= 0:
                return []
            home = Path(pw.pw_dir)
            if home.is_dir() and not home.is_symlink():
                return [home]
        except (KeyError, OSError):
            pass
    return []


_LAYOUT_DIR_SUFFIXES = (
    (".config", "xfce4", "xfconf", "xfce-perchannel-xml"),
    (".local", "share", "kscreen"),
    (".config",),
)


def _open_dir_nofollow(root: Path, rel_parts: Sequence[str]) -> int | None:
    if os.name != "posix":
        return None
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        cur_fd = os.open(root, flags)
    except OSError:
        return None
    for part in rel_parts:
        if not part or part in (".", "..") or "/" in part or "\\" in part:
            os.close(cur_fd)
            return None
        try:
            next_fd = os.open(part, flags, dir_fd=cur_fd)
        except OSError:
            os.close(cur_fd)
            return None
        os.close(cur_fd)
        cur_fd = next_fd
    return cur_fd


def _split_layout_home_and_rel(target: Path, *, is_dir: bool = False) -> tuple[Path, tuple[str, ...]] | None:
    parts = target.parts
    if not is_dir:
        for rel in _NAMED_LAYOUT_RELS:
            rparts = rel.parts
            if len(parts) > len(rparts) and parts[-len(rparts):] == rparts:
                return Path(*parts[:-len(rparts)]), rparts
    for idx in range(len(parts) - 2):
        if parts[idx : idx + 3] == (".local", "share", "kscreen"):
            rest = parts[idx + 3 :]
            if is_dir or rest:
                return Path(*parts[:idx]), (".local", "share", "kscreen", *rest)
    if is_dir:
        for suffix in _LAYOUT_DIR_SUFFIXES:
            if len(parts) > len(suffix) and parts[-len(suffix):] == suffix:
                return Path(*parts[:-len(suffix)]), suffix
    return None


def _snapshot_nofollow(
    home: Path,
    rel_parts: tuple[str, ...],
    limit: int,
) -> tuple[bytes, tuple[int, int, int]] | None:
    if os.name != "posix":
        return _snapshot_regular(home.joinpath(*rel_parts), limit)
    dir_fd = _open_dir_nofollow(home, rel_parts[:-1])
    if dir_fd is None:
        return None
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(rel_parts[-1], flags, dir_fd=dir_fd)
    except OSError:
        os.close(dir_fd)
        return None
    os.close(dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            return None
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                return None
            chunks.append(chunk)
        meta = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode) & 0o777)
        return b"".join(chunks), meta
    except OSError:
        return None
    finally:
        os.close(fd)


def _iter_kscreen_rel_nofollow(
    home: Path,
    limit: int,
    base_rel: tuple[str, ...] = (".local", "share", "kscreen"),
) -> list[tuple[str, ...]]:
    if os.name != "posix":
        root = home.joinpath(*base_rel)
        return [
            base_rel + p.relative_to(root).parts
            for p in _iter_kscreen_files(root, limit)
        ]
    found: list[tuple[str, ...]] = []
    queue: list[tuple[str, ...]] = [base_rel]
    while queue and len(found) < limit:
        rel_dir = queue.pop(0)
        dfd = _open_dir_nofollow(home, rel_dir)
        if dfd is None:
            continue
        try:
            with os.scandir(dfd) as it:
                names = sorted(e.name for e in it)
        except OSError:
            os.close(dfd)
            continue
        try:
            for name in names:
                if name in (".", "..") or "/" in name:
                    continue
                try:
                    info = os.lstat(name, dir_fd=dfd)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    continue
                child = (*rel_dir, name)
                if stat.S_ISDIR(info.st_mode):
                    queue.append(child)
                elif stat.S_ISREG(info.st_mode):
                    found.append(child)
                    if len(found) >= limit:
                        break
        finally:
            os.close(dfd)
    return found


def _write_file_nofollow(
    home: Path,
    rel_parts: tuple[str, ...],
    data: bytes,
    *,
    mode: int,
    owner: tuple[int, int] | None,
) -> None:
    if os.name != "posix":
        atomic_write(home.joinpath(*rel_parts), data, mode=mode, owner=owner)
        return
    dfd = _open_dir_nofollow(home, rel_parts[:-1])
    if dfd is None:
        raise OSError(
            errno.ELOOP,
            "Refusing symlinked or missing layout directory",
            str(home.joinpath(*rel_parts[:-1])),
        )
    leaf = rel_parts[-1]
    tmp_name: str | None = None
    try:
        try:
            existing = os.lstat(leaf, dir_fd=dfd)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                raise OSError(errno.ELOOP, "Refusing to replace non-regular layout file", leaf)
            mode = stat.S_IMODE(existing.st_mode) & 0o777
            owner = (existing.st_uid, existing.st_gid)
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        for _ in range(16):
            candidate_name = f".edid-{os.getpid()}-{secrets.token_hex(6)}"
            try:
                fd = os.open(candidate_name, open_flags, 0o600, dir_fd=dfd)
                tmp_name = candidate_name
                break
            except FileExistsError:
                continue
        else:
            raise OSError(errno.EEXIST, "Could not allocate temporary layout file", leaf)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                if stream.write(data) != len(data):
                    raise OSError(errno.EIO, "Short write", leaf)
                stream.flush()
                if owner is not None:
                    staged = os.fstat(fd)
                    if (staged.st_uid, staged.st_gid) != owner:
                        os.fchown(fd, *owner)
                if stat.S_IMODE(os.fstat(fd).st_mode) != mode:
                    os.fchmod(fd, mode)
                os.fsync(fd)
        finally:
            os.close(fd)
        try:
            current = os.lstat(leaf, dir_fd=dfd)
        except FileNotFoundError:
            current = None
        same_inode = (
            current is not None
            and existing is not None
            and (current.st_dev, current.st_ino) == (existing.st_dev, existing.st_ino)
        )
        if (current is None) != (existing is None) or (
            current is not None and existing is not None and not same_inode
        ):
            raise OSError(errno.EBUSY, "Layout file changed during restore", leaf)
        os.replace(tmp_name, leaf, src_dir_fd=dfd, dst_dir_fd=dfd)
        tmp_name = None
        os.fsync(dfd)
    finally:
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name, dir_fd=dfd)
        os.close(dfd)


def _unlink_if_recent_nofollow(home: Path, rel_parts: tuple[str, ...], captured_at: float) -> bool:
    if os.name != "posix":
        entry = home.joinpath(*rel_parts)
        if entry.is_symlink() or not entry.is_file():
            return False
        if entry.lstat().st_mtime >= captured_at - 1.0:
            entry.unlink()
            return True
        return False
    dfd = _open_dir_nofollow(home, rel_parts[:-1])
    if dfd is None:
        return False
    leaf = rel_parts[-1]
    try:
        info = os.lstat(leaf, dir_fd=dfd)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return False
        if info.st_mtime >= captured_at - 1.0:
            os.unlink(leaf, dir_fd=dfd)
            return True
        return False
    finally:
        os.close(dfd)


def _snapshot_regular(path: Path, limit: int) -> tuple[bytes, tuple[int, int, int]] | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        info = path.lstat()
        if info.st_size > limit:
            return None
        meta = (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode) & 0o777)
        return path.read_bytes(), meta
    except OSError:
        return None


def _iter_kscreen_files(root: Path, limit: int) -> list[Path]:
    found: list[Path] = []
    queue = [root]
    while queue and len(found) < limit:
        current = queue.pop(0)
        try:
            entries = sorted(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir():
                    queue.append(entry)
                elif entry.is_file():
                    found.append(entry)
                    if len(found) >= limit:
                        break
            except OSError:
                continue
    return found


def capture_pre_trial_state(
    connectors: Sequence[str],
    *,
    drm_base: str = "/sys/class/drm",
    session_homes: Sequence[Path] | None = None,
    session_context: SessionContext | Mapping[str, Any] | None = None,
) -> PreTrialDisplayState:
    """Capture KMS state and desktop monitor-layout configs before a live trial."""
    resolved_ctx: SessionContext | None
    if isinstance(session_context, SessionContext):
        resolved_ctx = session_context
    else:
        resolved_ctx = capture_session_context(session_context)
    kms = {connector: read_kms_state(connector, drm_base=drm_base) for connector in connectors}
    layout_files: dict[str, bytes] = {}
    layout_meta: dict[str, tuple[int, int, int]] = {}
    layout_dirs: list[str] = []
    for home in _discover_session_homes(drm_base, session_homes, session_context=resolved_ctx):
        for rel in _NAMED_LAYOUT_RELS:
            target = home / rel
            snap = _snapshot_nofollow(home, rel.parts, _MAX_LAYOUT_BYTES)
            if snap is not None:
                layout_files[str(target)], layout_meta[str(target)] = snap
            if os.name == "posix":
                parent_fd = _open_dir_nofollow(home, rel.parent.parts)
                if parent_fd is not None:
                    os.close(parent_fd)
                    layout_dirs.append(str(target.parent))
            elif target.parent.is_dir() and not target.parent.is_symlink():
                layout_dirs.append(str(target.parent))
        kscreen_rel = (".local", "share", "kscreen")
        kscreen = home.joinpath(*kscreen_rel)
        if os.name == "posix":
            ks_fd = _open_dir_nofollow(home, kscreen_rel)
            kscreen_ok = ks_fd is not None
            if ks_fd is not None:
                os.close(ks_fd)
        else:
            kscreen_ok = kscreen.is_dir() and not kscreen.is_symlink()
        if kscreen_ok:
            layout_dirs.append(str(kscreen))
            for entry_rel in _iter_kscreen_rel_nofollow(home, _MAX_KSCREEN_FILES, kscreen_rel):
                entry = home.joinpath(*entry_rel)
                snap = _snapshot_nofollow(home, entry_rel, _MAX_KSCREEN_BYTES)
                if snap is not None:
                    layout_files[str(entry)], layout_meta[str(entry)] = snap
    return PreTrialDisplayState(
        kms=kms,
        layout_files=layout_files,
        layout_dirs=tuple(dict.fromkeys(layout_dirs)),
        captured_at=time.time(),
        session_context=resolved_ctx,
        layout_meta=layout_meta,
    )


def serialize_pre_trial_state(state: PreTrialDisplayState) -> dict[str, Any]:
    session_data: dict[str, Any] | None = None
    if state.session_context is not None:
        session_data = {
            "uid": state.session_context.uid,
            "gid": state.session_context.gid,
            "home": str(state.session_context.home),
            "env": dict(state.session_context.env),
        }
    return {
        "kms": {
            connector: {
                "enabled": item.enabled,
                "dpms": item.dpms,
                "status": item.status,
                "link_status": item.link_status,
                "preferred_mode": item.preferred_mode,
            }
            for connector, item in state.kms.items()
        },
        "layout_files": {path: data.hex() for path, data in state.layout_files.items()},
        "layout_meta": {path: list(meta) for path, meta in state.layout_meta.items()},
        "layout_dirs": list(state.layout_dirs),
        "captured_at": state.captured_at,
        "session_context": session_data,
        "mode_switches": [_copy_mode_switch_entry(item) for item in state.mode_switches],
    }


def _deserialize_session_context(raw: Any) -> SessionContext | None:
    if not isinstance(raw, dict):
        return None
    uid = _parse_uid(raw.get("uid"), allow_zero=False)
    gid = _parse_uid(raw.get("gid"), allow_zero=False)
    home_raw = raw.get("home")
    if uid is None or gid is None or not isinstance(home_raw, str) or not home_raw:
        return None
    return SessionContext(uid=uid, gid=gid, home=Path(home_raw), env=_filter_session_env(raw.get("env")))


def deserialize_pre_trial_state(raw: Any) -> PreTrialDisplayState | None:
    if not isinstance(raw, dict):
        return None
    try:
        kms = {
            str(conn): ConnectorKmsState(
                enabled=item.get("enabled"),
                dpms=item.get("dpms"),
                status=item.get("status"),
                link_status=item.get("link_status"),
                preferred_mode=item.get("preferred_mode"),
            )
            for conn, item in raw.get("kms", {}).items()
            if isinstance(item, dict)
        }
        layout_files = {
            str(path): bytes.fromhex(value)
            for path, value in raw.get("layout_files", {}).items()
            if isinstance(value, str)
        }
        layout_meta: dict[str, tuple[int, int, int]] = {}
        raw_meta = raw.get("layout_meta", {})
        if isinstance(raw_meta, dict):
            for path, values in raw_meta.items():
                if (
                    isinstance(values, list)
                    and len(values) == 3
                    and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in values)
                ):
                    layout_meta[str(path)] = (values[0], values[1], values[2] & 0o777)
        layout_dirs = tuple(str(item) for item in raw.get("layout_dirs", []))
        captured_at = float(raw.get("captured_at", 0.0))
    except (TypeError, ValueError):
        return None
    session_context = _deserialize_session_context(raw.get("session_context"))
    mode_switches_by_conn: dict[str, dict[str, Any]] = {}
    raw_switches = raw.get("mode_switches")
    if isinstance(raw_switches, list):
        for item in raw_switches:
            validated_ms = validate_mode_switch_entry(item)
            if validated_ms is None:
                continue
            conn_key = validated_ms["connector"]
            if conn_key not in mode_switches_by_conn and len(mode_switches_by_conn) >= _MAX_MODE_SWITCHES:
                continue
            mode_switches_by_conn[conn_key] = validated_ms
    return PreTrialDisplayState(
        kms=kms,
        layout_files=layout_files,
        layout_dirs=layout_dirs,
        captured_at=captured_at,
        session_context=session_context,
        layout_meta=layout_meta,
        mode_switches=tuple(mode_switches_by_conn.values()),
    )


def _restore_layout_configs(pre_state: PreTrialDisplayState) -> list[str]:
    actions: list[str] = []
    for path_str, original in pre_state.layout_files.items():
        target = Path(path_str)
        split = _split_layout_home_and_rel(target, is_dir=False)
        if split is None:
            continue
        home, rel_parts = split
        snap = _snapshot_nofollow(home, rel_parts, _MAX_LAYOUT_BYTES)
        current = snap[0] if snap is not None else None
        if current != original:
            meta = pre_state.layout_meta.get(path_str)
            owner = (meta[0], meta[1]) if meta is not None else None
            mode = meta[2] if meta is not None else 0o600
            if owner is None and pre_state.session_context is not None:
                owner = (pre_state.session_context.uid, pre_state.session_context.gid)
                mode = 0o644
            try:
                _write_file_nofollow(home, rel_parts, original, mode=mode, owner=owner)
                actions.append(f"restored_layout:{target.name}")
            except OSError as exc:
                logger.warning("Failed to restore desktop layout file %s: %s", target, exc)
    for directory_str in pre_state.layout_dirs:
        directory = Path(directory_str)
        dir_split = _split_layout_home_and_rel(directory, is_dir=True)
        if dir_split is None:
            continue
        home, dir_rel = dir_split
        candidate_rels: list[tuple[str, ...]]
        if directory.name == "kscreen":
            candidate_rels = _iter_kscreen_rel_nofollow(home, _MAX_KSCREEN_FILES, dir_rel)
        else:
            candidate_rels = [(*dir_rel, name) for name in ("monitors.xml", "displays.xml")]
        for rel_parts in candidate_rels:
            entry = home.joinpath(*rel_parts)
            if str(entry) in pre_state.layout_files:
                continue
            try:
                if _unlink_if_recent_nofollow(home, rel_parts, pre_state.captured_at):
                    actions.append(f"removed_trial_layout:{entry.name}")
            except OSError as exc:
                logger.warning("Failed to remove trial layout file %s: %s", entry, exc)
    return actions


_SAFE_SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
_XRANDR_ERROR_SUBSTRINGS: tuple[str, ...] = (
    "not found",
    "cannot find output",
    "cannot find mode",
    "ignoring",
)


def _merged_session_env(ctx: SessionContext) -> dict[str, str]:
    safe_keys = ("LANG", "LC_ALL", "LC_CTYPE", "TERM")
    merged = {key: os.environ[key] for key in safe_keys if key in os.environ}
    merged["PATH"] = _SAFE_SYSTEM_PATH
    if os.name == "posix":
        with suppress(ImportError, KeyError, AttributeError):
            import pwd

            pw_name = pwd.getpwuid(ctx.uid).pw_name
            if pw_name:
                merged["USER"] = pw_name
                merged["LOGNAME"] = pw_name
    merged.update(_filter_session_env(ctx.env))
    merged["HOME"] = str(ctx.home)
    return merged


def _run_subprocess(
    cmd: list[str],
    timeout: float,
    *,
    drop_to: SessionContext | None = None,
    allow_root: bool = False,
) -> subprocess.CompletedProcess[str]:
    if drop_to is not None and (drop_to.uid <= 0 or drop_to.gid <= 0):
        return subprocess.CompletedProcess(
            cmd,
            1,
            "",
            "Refusing to run subprocess with non-positive target UID or GID.",
        )
    is_root = os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0
    if is_root and drop_to is None and not allow_root:
        return subprocess.CompletedProcess(
            cmd,
            1,
            "",
            "Refusing to run subprocess as root without a non-root session context.",
        )
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "timeout": timeout,
        "check": False,
    }
    if is_root and drop_to is not None:
        kwargs["user"] = drop_to.uid
        kwargs["group"] = drop_to.gid
        kwargs["extra_groups"] = []
        kwargs["env"] = _merged_session_env(drop_to)
    elif is_root and allow_root:
        kwargs["env"] = {"PATH": _SAFE_SYSTEM_PATH, "LC_ALL": "C"}
    return subprocess.run(cmd, **kwargs)


def _default_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return _run_subprocess(cmd, timeout)


def _invoke_tool(
    cmd: list[str],
    *,
    runner: Runner | None,
    drop_to: SessionContext | None = None,
    allow_root: bool = False,
) -> subprocess.CompletedProcess[str]:
    if runner is not None:
        return runner(cmd, _CMD_TIMEOUT)
    return _run_subprocess(cmd, _CMD_TIMEOUT, drop_to=drop_to, allow_root=allow_root)


def _try_tool(
    cmd: list[str],
    *,
    runner: Runner | None,
    which: Callable[[str], str | None],
    label: str,
    drop_to: SessionContext | None = None,
) -> str | None:
    if which(cmd[0]) is None:
        return None
    try:
        completed = _invoke_tool(cmd, runner=runner, drop_to=drop_to)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    if cmd and os.path.basename(cmd[0]) == "xrandr":
        stderr_low = (completed.stderr or "").lower()
        if any(tok in stderr_low for tok in _XRANDR_ERROR_SUBSTRINGS):
            return None
    return label


def _run_capture(
    cmd: list[str],
    *,
    runner: Runner | None,
    drop_to: SessionContext | None = None,
) -> str:
    try:
        completed = _invoke_tool(cmd, runner=runner, drop_to=drop_to)
    except (OSError, subprocess.SubprocessError):
        return ""
    if completed.returncode != 0 or not isinstance(completed.stdout, str):
        return ""
    return completed.stdout


def _parse_gdctl_monitors(output: str) -> list[str]:
    return list(dict.fromkeys(_GDCTL_MONITOR_RE.findall(output)))


def _hyprland_monitor_spec(
    port: str,
    *,
    runner: Runner | None,
    which: Callable[[str], str | None],
    drop_to: SessionContext | None,
) -> str:
    if which("hyprctl") is not None:
        raw = _run_capture(["hyprctl", "monitors", "all", "-j"], runner=runner, drop_to=drop_to)
        if raw:
            try:
                monitors = json.loads(raw)
            except ValueError:
                monitors = None
            if isinstance(monitors, list):
                for entry in monitors:
                    if not isinstance(entry, dict) or entry.get("name") != port:
                        continue
                    pos = "auto"
                    x_pos, y_pos = entry.get("x"), entry.get("y")
                    if (
                        isinstance(x_pos, int)
                        and not isinstance(x_pos, bool)
                        and isinstance(y_pos, int)
                        and not isinstance(y_pos, bool)
                    ):
                        pos = f"{x_pos}x{y_pos}"
                    scale = entry.get("scale")
                    if isinstance(scale, (int, float)) and not isinstance(scale, bool) and scale > 0:
                        scale_str = str(int(scale)) if float(scale).is_integer() else f"{float(scale):.4g}"
                        return f"{port},preferred,{pos},{scale_str}"
                    return f"{port},preferred,{pos},auto"
    return f"{port},preferred,auto,auto"


def _try_gnome_relight(
    port: str,
    *,
    runner: Runner | None,
    which: Callable[[str], str | None],
    drop_to: SessionContext | None,
    has_dbus: bool,
) -> list[str]:
    hits: list[str] = []
    if has_dbus and which("gdbus") is not None:
        wake_cmd = [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "org.gnome.Mutter.DisplayConfig",
            "--object-path",
            "/org/gnome/Mutter/DisplayConfig",
            "--method",
            "org.freedesktop.DBus.Properties.Set",
            "org.gnome.Mutter.DisplayConfig",
            "PowerSaveMode",
            "<int32 0>",
        ]
        if hit := _try_tool(wake_cmd, runner=runner, which=which, label="relight_gnome_wake", drop_to=drop_to):
            hits.append(hit)
    if which("gdctl") is not None:
        show_out = _run_capture(["gdctl", "show"], runner=runner, drop_to=drop_to)
        monitors = _parse_gdctl_monitors(show_out) if show_out else []
        if monitors == [port] and (
            hit := _try_tool(
                ["gdctl", "set", "--logical-monitor", "--primary", "--monitor", port],
                runner=runner,
                which=which,
                label="relight_gdctl_set",
                drop_to=drop_to,
            )
        ):
            hits.append(hit)
    return hits


def _build_mode_switch_result(modeset_mod: Any, entry: Mapping[str, Any]) -> Any:
    converter = getattr(modeset_mod, "mode_switch_result_from_watchdog_dict", None)
    if callable(converter):
        return converter(entry)
    cls = getattr(modeset_mod, "ModeSwitchResult", None)
    if not isinstance(cls, type) or not dataclasses.is_dataclass(cls):
        return None
    field_names = {f.name for f in dataclasses.fields(cls)}
    kwargs: dict[str, Any] = {
        "applied": bool(entry.get("applied", True)),
        "compositor": entry.get("compositor"),
        "previous_mode": dict(entry["previous_mode"]) if isinstance(entry.get("previous_mode"), Mapping) else None,
        "uncertain": bool(entry.get("uncertain", False)),
    }
    if isinstance(entry.get("applied_mode"), Mapping) and "applied_mode" in field_names:
        kwargs["applied_mode"] = dict(entry["applied_mode"])
    if "gdctl_scale" in field_names and entry.get("gdctl_scale") is not None:
        kwargs["gdctl_scale"] = entry["gdctl_scale"]
    if "gdctl_vrr" in field_names and "gdctl_vrr" in entry:
        kwargs["gdctl_vrr"] = bool(entry["gdctl_vrr"])
    output_val = entry.get("output_name") or entry.get("compositor_output")
    if output_val is not None:
        if "output_name" in field_names:
            kwargs["output_name"] = output_val
        if "compositor_output" in field_names:
            kwargs["compositor_output"] = output_val
    if "hyprland_pos" in field_names and entry.get("hyprland_pos") is not None:
        kwargs["hyprland_pos"] = entry["hyprland_pos"]
    if "hyprland_scale" in field_names and entry.get("hyprland_scale") is not None:
        kwargs["hyprland_scale"] = entry["hyprland_scale"]
    ctor: Callable[..., Any] = cls
    return ctor(**kwargs)


def _revert_recorded_mode_switches(
    connector: str,
    entries: Sequence[Mapping[str, Any]],
    *,
    session_context: SessionContext | None,
    runner: Runner | None,
    which: Callable[[str], str | None],
) -> list[str]:
    if not entries:
        return []
    from . import _modeset

    actions: list[str] = []
    for entry in entries:
        validated = validate_mode_switch_entry(entry)
        if validated is None or validated["connector"] != connector:
            continue
        try:
            switch_result = _build_mode_switch_result(_modeset, validated)
            if switch_result is None:
                continue
            if runner is not None and which is not shutil.which:
                ok = _modeset.revert_compositor_mode(
                    connector,
                    switch_result,
                    session_context=session_context,
                    runner=runner,
                    which=which,
                )
            elif runner is not None:
                ok = _modeset.revert_compositor_mode(
                    connector,
                    switch_result,
                    session_context=session_context,
                    runner=runner,
                )
            elif which is not shutil.which:
                ok = _modeset.revert_compositor_mode(
                    connector,
                    switch_result,
                    session_context=session_context,
                    which=which,
                )
            else:
                ok = _modeset.revert_compositor_mode(
                    connector,
                    switch_result,
                    session_context=session_context,
                )
            if ok:
                actions.append(f"reverted_mode_switch:{validated['compositor']}")
            else:
                logger.warning(
                    "Post-rollback mode-switch revert did not succeed for %s (%s)",
                    connector,
                    validated["compositor"],
                )
        except BaseException as exc:
            logger.warning("Post-rollback mode-switch revert failed for %s: %s", connector, exc)
    return actions


def recover_display_output(
    connector: str,
    pre_state: PreTrialDisplayState | None,
    *,
    drm_base: str = "/sys/class/drm",
    link_wedged: bool = False,
    quiescent_seconds: float = 3.0,
    runner: Runner | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> list[str]:
    """Run the escalating desktop/compositor/DPMS/VT relight ladder after EDID rollback."""
    actions: list[str] = []
    if pre_state is not None:
        actions.extend(_restore_layout_configs(pre_state))

    ctx = pre_state.session_context if (pre_state is not None and pre_state.session_context is not None) else None
    if ctx is None:
        ctx = capture_session_context()
    if ctx is not None and (ctx.uid <= 0 or ctx.gid <= 0):
        ctx = None
    is_root = os.name == "posix" and hasattr(os, "geteuid") and os.geteuid() == 0
    can_run_compositor = not is_root or (ctx is not None and ctx.uid > 0 and ctx.gid > 0)
    matching_mode_switches = (
        [entry for entry in pre_state.mode_switches if entry.get("connector") == connector]
        if pre_state is not None and pre_state.mode_switches
        else []
    )

    host_drm = os.path.abspath(drm_base) == "/sys/class/drm"
    if not host_drm and runner is None:
        if matching_mode_switches and can_run_compositor:
            actions.extend(
                _revert_recorded_mode_switches(
                    connector,
                    matching_mode_switches,
                    session_context=ctx,
                    runner=runner,
                    which=which,
                )
            )
        return actions

    if ctx is not None:
        has_wayland = bool(ctx.env.get("WAYLAND_DISPLAY"))
        has_display = bool(ctx.env.get("DISPLAY")) and not has_wayland
        has_dbus = bool(ctx.env.get("DBUS_SESSION_BUS_ADDRESS"))
    elif not is_root:
        has_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        has_display = (bool(os.environ.get("DISPLAY")) or runner is not None) and not has_wayland
        has_dbus = bool(os.environ.get("DBUS_SESSION_BUS_ADDRESS")) or runner is not None
    else:
        has_display = False
        has_dbus = False
    port = extract_connector_suffix(connector)
    xrandr_port = port
    kscreen_port = port
    for ms_entry in matching_mode_switches:
        ms_out = ms_entry.get("output_name")
        if not isinstance(ms_out, str) or not ms_out:
            continue
        if ms_entry.get("compositor") == "x11":
            xrandr_port = ms_out
        elif ms_entry.get("compositor") == "kde":
            kscreen_port = ms_out

    prior_kms = pre_state.kms.get(connector) if pre_state is not None else None
    current_kms = read_kms_state(connector, drm_base=drm_base)
    was_enabled = prior_kms is None or prior_kms.enabled is None or prior_kms.enabled.lower() == "enabled"
    was_dpms_on = prior_kms is None or prior_kms.dpms is None or prior_kms.dpms.lower() == "on"
    needs_relight = (
        link_wedged
        or (was_enabled and current_kms.enabled is not None and current_kms.enabled.lower() != "enabled")
        or (was_dpms_on and current_kms.dpms is not None and current_kms.dpms.lower() != "on")
        or (current_kms.link_status is not None and current_kms.link_status.lower() == "bad")
    )
    if (link_wedged or needs_relight) and can_run_compositor:
        if xrandr_port == port and has_display and which("xrandr") is not None:
            raw_xrandr = _run_capture(["xrandr", "--query"], runner=runner, drop_to=ctx)
            if raw_xrandr:
                from . import _modeset

                resolved_x11 = _modeset._extract_xrandr_output_name(raw_xrandr, connector)
                if resolved_x11:
                    xrandr_port = resolved_x11
        if kscreen_port == port and which("kscreen-doctor") is not None:
            raw_kscreen = _run_capture(["kscreen-doctor", "-o"], runner=runner, drop_to=ctx)
            if raw_kscreen:
                from . import _modeset

                resolved_kde, _ = _modeset._parse_kscreen_output_and_modes(raw_kscreen, connector)
                if resolved_kde:
                    kscreen_port = resolved_kde

    # Part 10: Quiescent link-down PHY/TCON reset before re-enabling after bad link training.
    if link_wedged and can_run_compositor:
        quiescent_cmds: list[tuple[list[str], str]] = [
            (["swaymsg", "output", port, "dpms", "off"], "quiescent_sway_dpms_off"),
            (["kscreen-doctor", f"output.{kscreen_port}.disable"], "quiescent_kscreen_disable"),
        ]
        if has_display:
            quiescent_cmds.append((["xrandr", "--output", xrandr_port, "--off"], "quiescent_xrandr_off"))
        link_down_ran = False
        for cmd, label in quiescent_cmds:
            if hit := _try_tool(cmd, runner=runner, which=which, label=label, drop_to=ctx):
                actions.append(hit)
                link_down_ran = True
                break
        if link_down_ran and quiescent_seconds > 0:
            time.sleep(quiescent_seconds)
            actions.append("quiescent_link_down_wait")

    if needs_relight:
        # Step 4: Compositor output re-enable and preferred-mode recovery (as the desktop user).
        if can_run_compositor:
            actions.extend(_try_gnome_relight(port, runner=runner, which=which, drop_to=ctx, has_dbus=has_dbus))
            relight_cmds: list[tuple[list[str], str]] = [
                (
                    ["kscreen-doctor", f"output.{kscreen_port}.enable", f"output.{kscreen_port}.mode.preferred"],
                    "relight_kscreen",
                ),
                (["swaymsg", "output", port, "enable"], "relight_sway_enable"),
                (["swaymsg", "output", port, "dpms", "on"], "relight_sway_dpms_on"),
            ]
            if which("hyprctl") is not None:
                hypr_spec = _hyprland_monitor_spec(port, runner=runner, which=which, drop_to=ctx)
                relight_cmds.append((["hyprctl", "keyword", "monitor", hypr_spec], "relight_hyprland"))
            if has_display:
                relight_cmds.append((["xrandr", "--output", xrandr_port, "--auto"], "relight_xrandr"))
            for cmd, label in relight_cmds:
                if hit := _try_tool(cmd, runner=runner, which=which, label=label, drop_to=ctx):
                    actions.append(hit)

        # Step 5: VT bounce fallback if sysfs still shows a dark or disabled display that was live pre-trial.
        after_kms = read_kms_state(connector, drm_base=drm_base)
        was_active = prior_kms is None or (prior_kms.enabled != "disabled" and prior_kms.dpms != "Off")
        still_dark = (
            (after_kms.enabled is not None and after_kms.enabled.lower() != "enabled")
            or (after_kms.dpms is not None and after_kms.dpms.lower() != "on")
            or (after_kms.link_status is not None and after_kms.link_status.lower() == "bad")
        )
        vt_which: Callable[[str], str | None] = (
            (lambda name: shutil.which(name, path=_SAFE_SYSTEM_PATH))
            if (is_root and which is shutil.which)
            else which
        )
        if was_active and still_dark and vt_which("fgconsole") is not None and vt_which("chvt") is not None:
            try:
                vt_res = _invoke_tool(["fgconsole"], runner=runner, allow_root=True)
                vt_text = vt_res.stdout.strip() if vt_res.returncode == 0 else ""
                if vt_text.isascii() and vt_text.isdigit() and 1 <= int(vt_text) <= 63:
                    current_vt = int(vt_text)
                    helper_vt = 2 if current_vt == 1 else 1
                    if _invoke_tool(["chvt", str(helper_vt)], runner=runner, allow_root=True).returncode == 0:
                        if quiescent_seconds > 0:
                            time.sleep(min(0.25, quiescent_seconds))
                        if _invoke_tool(["chvt", str(current_vt)], runner=runner, allow_root=True).returncode == 0:
                            actions.append(f"vt_bounce:{current_vt}->{helper_vt}->{current_vt}")
            except (OSError, subprocess.SubprocessError):
                logger.debug("VT bounce fallback unavailable for %s", connector)
        if still_dark and not any(a.startswith(("relight_", "vt_bounce:")) for a in actions):
            logger.warning("Post-rollback relight could not re-enable %s (no compositor command succeeded)", connector)

    if matching_mode_switches and can_run_compositor:
        actions.extend(
            _revert_recorded_mode_switches(
                connector,
                matching_mode_switches,
                session_context=ctx,
                runner=runner,
                which=which,
            )
        )
    return actions
