"""Immutable Linux host and handheld platform detection for EDID Wizard."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

from ._errors import PersistError
from ._logging import get_logger
from ._platform_contract import (
    OSTREE_FIRMWARE_DIR,
    OSTREE_MARKER_PATH,
    STEAMOS_INSTALL_PREFIX,
    HostEnvironment,
    HostKind,
)

logger = get_logger(__name__)

_STANDARD_INSTALL_PREFIX = "/opt/edid-wizard"
_OSTREE_INSTALL_PREFIX = "/usr"

_STEAMOS_FIRMWARE_REFUSAL = (
    "SteamOS uses an A/B read-only root filesystem that overwrites /lib/firmware and GRUB on OS updates. "
    "Install under /var/opt/edid-wizard so overrides can survive updates without disabling steamos-readonly."
)
_IMMUTABLE_OTHER_FIRMWARE_REFUSAL = (
    "This system mounts /usr or /lib/firmware read-only without rpm-ostree, so firmware persistence is unavailable."
)

_OS_RELEASE_UNESCAPE_RE = re.compile(r'\\([\\"$`])')


def _standard_install_prefix() -> str:
    """Derive the active install prefix on standard hosts when invoked as edid-wizard."""
    try:
        candidate = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else None
        if candidate is not None and candidate.name == "edid-wizard" and candidate.is_file():
            for prefix in (STEAMOS_INSTALL_PREFIX, _STANDARD_INSTALL_PREFIX, "/usr/local", "/usr"):
                if candidate.is_relative_to(Path(prefix)):
                    return prefix
    except (OSError, RuntimeError, ValueError):
        pass
    return _STANDARD_INSTALL_PREFIX


def _with_lockdown_context(base_reason: str) -> str:
    from ._lockdown import detect_lockdown_mode

    mode = detect_lockdown_mode()
    if mode == "unknown":
        return (
            f"{base_reason} Live methods (systemd/udev) also require debugfs access, "
            "and kernel lockdown status could not be verified at /sys/kernel/security/lockdown."
        )
    if mode is not None:
        return (
            f"{base_reason} Live methods (systemd/udev) are also blocked while kernel lockdown "
            f"(mode: {mode}) restricts debugfs writes. Disable Secure Boot/lockdown or use a writable "
            "supported host to persist an EDID override."
        )
    return base_reason


def is_path_readonly(path: str | Path) -> bool:
    """Return True if ``path`` (or its nearest existing ancestor) is on a read-only mount.

    Uses ``os.statvfs`` when available on the host platform. Returns False on
    ``OSError`` or on platforms without ``os.statvfs`` (such as Windows).
    """
    statvfs_fn = getattr(os, "statvfs", None)
    if statvfs_fn is None:
        return False
    st_rdonly = int(getattr(os, "ST_RDONLY", 1))
    current = Path(path)
    while True:
        try:
            st = statvfs_fn(current)
            return bool(int(st.f_flag) & st_rdonly)
        except FileNotFoundError:
            parent = current.parent
            if parent == current:
                return False
            current = parent
        except OSError:
            return False


def parse_os_release(text: str) -> dict[str, str]:
    """Parse ``KEY=VALUE`` pairs from ``/etc/os-release`` text.

    Ignores blank lines, comment lines starting with ``#``, and malformed lines
    without ``=``. Strips matching single or double quotes around values.
    """
    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        raw_key, _, raw_value = line.partition("=")
        key = raw_key.strip()
        if not key:
            continue
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            quote = value[0]
            inner = value[1:-1]
            value = _OS_RELEASE_UNESCAPE_RE.sub(r"\1", inner) if quote == '"' else inner
        parsed[key] = value
    return parsed


def detect_host_environment(
    *,
    ostree_marker: str = OSTREE_MARKER_PATH,
    os_release_path: str = "/etc/os-release",
    usr_path: str = "/usr",
    firmware_path: str = "/lib/firmware",
    steamos_readonly_bin: str | None = None,
    rpm_ostree_bin: str | None = None,
) -> HostEnvironment:
    """Classify the host filesystem immutability profile and firmware support."""
    ostree_booted = Path(ostree_marker).exists()

    os_release: dict[str, str] = {}
    try:
        os_release = parse_os_release(Path(os_release_path).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        os_release = {}

    os_id = os_release.get("ID", "").strip().lower()
    os_id_like = os_release.get("ID_LIKE", "").strip().lower()
    variant_id = os_release.get("VARIANT_ID", "").strip().lower()
    logger.debug(
        "Host os-release probe: id=%r id_like=%r variant_id=%r ostree_booted=%s",
        os_id,
        os_id_like,
        variant_id,
        ostree_booted,
    )

    which_steamos = shutil.which("steamos-readonly") if steamos_readonly_bin is None else steamos_readonly_bin
    if steamos_readonly_bin is None and which_steamos and Path(which_steamos).name != "steamos-readonly":
        which_steamos = None
    steamos = (os_id == "steamos") or bool(which_steamos)

    usr_ro = is_path_readonly(usr_path)
    fw_ro = is_path_readonly(firmware_path)

    which_ostree = shutil.which("rpm-ostree") if rpm_ostree_bin is None else rpm_ostree_bin
    if rpm_ostree_bin is None and which_ostree and Path(which_ostree).name != "rpm-ostree":
        which_ostree = None
    has_rpm_ostree = bool(which_ostree)

    if steamos:
        kind: HostKind = "steamos"
        recommended_prefix = STEAMOS_INSTALL_PREFIX
        firmware_supported = False
        refusal_reason: str | None = _with_lockdown_context(_STEAMOS_FIRMWARE_REFUSAL)
    elif ostree_booted and has_rpm_ostree:
        kind = "rpm-ostree"
        recommended_prefix = _OSTREE_INSTALL_PREFIX
        firmware_supported = True
        refusal_reason = None
    elif usr_ro or fw_ro:
        kind = "immutable-other"
        recommended_prefix = STEAMOS_INSTALL_PREFIX
        firmware_supported = False
        refusal_reason = _with_lockdown_context(_IMMUTABLE_OTHER_FIRMWARE_REFUSAL)
    else:
        kind = "standard"
        recommended_prefix = _standard_install_prefix()
        firmware_supported = True
        refusal_reason = None

    return HostEnvironment(
        kind=kind,
        ostree_booted=ostree_booted,
        steamos=steamos,
        usr_readonly=usr_ro,
        firmware_dir_readonly=fw_ro,
        recommended_install_prefix=recommended_prefix,
        firmware_supported=firmware_supported,
        firmware_refusal_reason=refusal_reason,
    )


def check_firmware_host_allowed(env: HostEnvironment | None = None) -> HostEnvironment:
    """Ensure firmware persistence is supported on the current host, else raise PersistError."""
    resolved = env if env is not None else detect_host_environment()
    if not resolved.firmware_supported:
        base = resolved.firmware_refusal_reason or "Firmware persistence is not supported on this read-only host."
        if "Live methods (systemd/udev)" not in base:
            from .persist.cascade import format_live_alternatives_advice

            advice = format_live_alternatives_advice()
            if advice:
                base = f"{base} {advice}"
        raise PersistError(base)
    return resolved


__all__ = [
    "HostKind",
    "HostEnvironment",
    "STEAMOS_INSTALL_PREFIX",
    "OSTREE_FIRMWARE_DIR",
    "OSTREE_MARKER_PATH",
    "is_path_readonly",
    "parse_os_release",
    "detect_host_environment",
    "check_firmware_host_allowed",
]
