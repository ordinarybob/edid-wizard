"""Pre-trial KMS/compositor layout capture and escalating post-rollback relight."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._atomic import atomic_write
from ._logging import get_logger
from ._naming import extract_connector_suffix

logger = get_logger(__name__)

_MAX_LAYOUT_BYTES = 512 * 1024
_MAX_KSCREEN_FILES = 32
_MAX_KSCREEN_BYTES = 64 * 1024
_CMD_TIMEOUT = 5.0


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


Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _read_sysfs_text(path: Path) -> str | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None


def read_kms_state(connector: str, *, drm_base: str = "/sys/class/drm") -> ConnectorKmsState:
    root = Path(drm_base) / connector
    modes_raw = _read_sysfs_text(root / "modes")
    preferred = modes_raw.splitlines()[0].strip() if modes_raw else None
    link = _read_sysfs_text(root / "link_status") or _read_sysfs_text(root / "link-status")
    return ConnectorKmsState(
        enabled=_read_sysfs_text(root / "enabled"),
        dpms=_read_sysfs_text(root / "dpms"),
        status=_read_sysfs_text(root / "status"),
        link_status=link,
        preferred_mode=preferred,
    )


def _discover_session_homes(drm_base: str, session_homes: Sequence[Path] | None) -> list[Path]:
    if session_homes is not None:
        return [Path(p) for p in session_homes]
    if os.path.abspath(drm_base) != "/sys/class/drm":
        return []
    homes: list[Path] = []
    sudo_uid = os.environ.get("SUDO_UID", "").strip()
    if sudo_uid.isdigit() and os.name == "posix":
        import pwd

        try:
            home = Path(pwd.getpwuid(int(sudo_uid)).pw_dir)
            if home.is_dir() and not home.is_symlink():
                homes.append(home)
        except KeyError:
            pass
    return homes


def _snapshot_regular(path: Path, limit: int) -> bytes | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        info = path.lstat()
        if info.st_size > limit:
            return None
        return path.read_bytes()
    except OSError:
        return None


def capture_pre_trial_state(
    connectors: Sequence[str],
    *,
    drm_base: str = "/sys/class/drm",
    session_homes: Sequence[Path] | None = None,
) -> PreTrialDisplayState:
    """Capture KMS state and desktop monitor-layout configs before a live trial."""
    kms = {connector: read_kms_state(connector, drm_base=drm_base) for connector in connectors}
    layout_files: dict[str, bytes] = {}
    layout_dirs: list[str] = []
    for home in _discover_session_homes(drm_base, session_homes):
        for rel in (
            Path(".config/monitors.xml"),
            Path(".config/xfce4/xfconf/xfce-perchannel-xml/displays.xml"),
        ):
            target = home / rel
            raw = _snapshot_regular(target, _MAX_LAYOUT_BYTES)
            if raw is not None:
                layout_files[str(target)] = raw
            if target.parent.is_dir() and not target.parent.is_symlink():
                layout_dirs.append(str(target.parent))
        kscreen = home / ".local/share/kscreen"
        if kscreen.is_dir() and not kscreen.is_symlink():
            layout_dirs.append(str(kscreen))
            count = 0
            for entry in sorted(kscreen.iterdir()):
                if count >= _MAX_KSCREEN_FILES:
                    break
                raw = _snapshot_regular(entry, _MAX_KSCREEN_BYTES)
                if raw is not None:
                    layout_files[str(entry)] = raw
                    count += 1
    return PreTrialDisplayState(
        kms=kms,
        layout_files=layout_files,
        layout_dirs=tuple(dict.fromkeys(layout_dirs)),
        captured_at=time.time(),
    )


def serialize_pre_trial_state(state: PreTrialDisplayState) -> dict[str, Any]:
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
        "layout_dirs": list(state.layout_dirs),
        "captured_at": state.captured_at,
    }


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
        layout_dirs = tuple(str(item) for item in raw.get("layout_dirs", []))
        captured_at = float(raw.get("captured_at", 0.0))
    except (TypeError, ValueError):
        return None
    return PreTrialDisplayState(kms=kms, layout_files=layout_files, layout_dirs=layout_dirs, captured_at=captured_at)


def _restore_layout_configs(pre_state: PreTrialDisplayState) -> list[str]:
    actions: list[str] = []
    for path_str, original in pre_state.layout_files.items():
        target = Path(path_str)
        if target.is_symlink():
            continue
        current = _snapshot_regular(target, _MAX_LAYOUT_BYTES)
        if current != original:
            try:
                atomic_write(target, original)
                actions.append(f"restored_layout:{target.name}")
            except OSError:
                continue
    for directory_str in pre_state.layout_dirs:
        directory = Path(directory_str)
        if directory.is_symlink() or not directory.is_dir():
            continue
        if directory.name != "kscreen":
            continue
        for entry in sorted(directory.iterdir()):
            if str(entry) in pre_state.layout_files or entry.is_symlink() or not entry.is_file():
                continue
            try:
                if entry.lstat().st_mtime >= pre_state.captured_at - 1.0:
                    entry.unlink()
                    actions.append(f"removed_trial_layout:{entry.name}")
            except OSError:
                continue
    return actions


def _default_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _try_tool(
    cmd: list[str],
    *,
    runner: Runner,
    which: Callable[[str], str | None],
    label: str,
) -> str | None:
    if which(cmd[0]) is None:
        return None
    try:
        completed = runner(cmd, _CMD_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return label if completed.returncode == 0 else None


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

    host_drm = os.path.abspath(drm_base) == "/sys/class/drm"
    if not host_drm and runner is None:
        return actions

    exec_cmd = _default_runner if runner is None else runner
    port = extract_connector_suffix(connector)

    # Part 10: Quiescent link-down PHY/TCON reset before re-enabling after bad link training.
    if link_wedged:
        quiescent_cmds = [
            (["swaymsg", "output", port, "dpms", "off"], "quiescent_sway_dpms_off"),
            (["kscreen-doctor", f"output.{port}.disable"], "quiescent_kscreen_disable"),
            (["xrandr", "--output", port, "--off"], "quiescent_xrandr_off"),
        ]
        for cmd, label in quiescent_cmds:
            if hit := _try_tool(cmd, runner=exec_cmd, which=which, label=label):
                actions.append(hit)
                break
        if quiescent_seconds > 0:
            time.sleep(quiescent_seconds)
            actions.append("quiescent_link_down_wait")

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
    if not needs_relight:
        return actions

    # Step 4: Compositor output re-enable and preferred-mode recovery.
    relight_cmds: list[tuple[list[str], str]] = [
        (["gdctl", "show"], "relight_gdctl_probe"),
        (["kscreen-doctor", f"output.{port}.enable", f"output.{port}.mode.preferred"], "relight_kscreen"),
        (["swaymsg", "output", port, "enable"], "relight_sway_enable"),
        (["swaymsg", "output", port, "dpms", "on"], "relight_sway_dpms_on"),
        (["hyprctl", "keyword", "monitor", f"{port},preferred,auto,1"], "relight_hyprland"),
    ]
    if os.environ.get("DISPLAY") or runner is not None:
        relight_cmds.append((["xrandr", "--output", port, "--auto"], "relight_xrandr"))
    for cmd, label in relight_cmds:
        if hit := _try_tool(cmd, runner=exec_cmd, which=which, label=label):
            actions.append(hit)

    # Step 5: VT bounce fallback if sysfs still shows a dark or disabled display that was live pre-trial.
    after_kms = read_kms_state(connector, drm_base=drm_base)
    was_active = prior_kms is None or (prior_kms.enabled != "disabled" and prior_kms.dpms != "Off")
    still_dark = (
        (after_kms.enabled is not None and after_kms.enabled.lower() != "enabled")
        or (after_kms.dpms is not None and after_kms.dpms.lower() != "on")
        or (after_kms.link_status is not None and after_kms.link_status.lower() == "bad")
    )
    if was_active and still_dark and which("fgconsole") is not None and which("chvt") is not None:
        try:
            vt_res = exec_cmd(["fgconsole"], _CMD_TIMEOUT)
            vt_text = vt_res.stdout.strip() if vt_res.returncode == 0 else ""
            if vt_text.isdigit() and 1 <= int(vt_text) <= 63:
                current_vt = int(vt_text)
                helper_vt = 2 if current_vt == 1 else 1
                if exec_cmd(["chvt", str(helper_vt)], _CMD_TIMEOUT).returncode == 0:
                    if quiescent_seconds > 0:
                        time.sleep(min(0.25, quiescent_seconds))
                    if exec_cmd(["chvt", str(current_vt)], _CMD_TIMEOUT).returncode == 0:
                        actions.append(f"vt_bounce:{current_vt}->{helper_vt}->{current_vt}")
        except (OSError, subprocess.SubprocessError):
            logger.debug("VT bounce fallback unavailable for %s", connector)
    return actions
