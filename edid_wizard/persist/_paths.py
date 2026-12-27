"""
Path constants + filename helpers for the persistence subpackage.

Extracted from persist.py in W2-c (subpackage decomposition).

Holds the well-known on-disk locations (state dir, script dir, rehearsal
marker dir, grace-revert binary) and the per-connector filename / Path
builders used by every backend (firmware, systemd, udev) and by the
grace-revert + udev-oneshot install paths.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .._naming import (
    extract_card_number,
    extract_connector_suffix,
    validate_connector,
)

if TYPE_CHECKING:
    from .._bootloader_backends import BootloaderBackend
    from .._initramfs_backends import InitramfsBackend

GRACE_STATE_DIR = "/var/lib/edid-wizard"
GRACE_SCRIPT_DIR = "/usr/local/sbin"
REHEARSAL_MARKER_DIR = "/var/log/edid-wizard"
# Retained for source compatibility. Boot commands use a verified interpreter.
GRACE_REVERT_BINARY = "/usr/local/bin/edid-wizard"


def _grace_unit_name(connector: str) -> str:
    """Return the systemd unit filename for the grace-revert helper."""
    return f"edid-wizard-grace-revert-{connector}.service"


def _grace_script_name(connector: str) -> str:
    """Return the basename of the standalone POSIX revert script."""
    return f"edid-wizard-grace-revert-{connector}"


def _grace_marker_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Return the pending-confirm marker file path."""
    return Path(os.path.abspath(state_dir)) / f"pending-{connector}"


def _grace_bootid_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Return the install-boot-id record file path."""
    return Path(os.path.abspath(state_dir)) / f"install-bootid-{connector}"


def _udev_pending_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Claimed before the first live write and removed after verified readback."""
    return Path(os.path.abspath(state_dir)) / f"udev-pending-{connector}"


def _udev_install_bootid_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """One-shot identity at installation."""
    return Path(os.path.abspath(state_dir)) / f"udev-install-bootid-{connector}"


def _udev_last_apply_bootid_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Application witness including generation, digest and boot ID."""
    return Path(os.path.abspath(state_dir)) / f"udev-last-apply-bootid-{connector}"


def _udev_permanent_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Generation kept by the user after successful activation."""
    return Path(os.path.abspath(state_dir)) / f"udev-permanent-{connector}"


def _udev_apply_script_name(connector: str) -> str:
    """Per-connector helper script."""
    return f"edid-wizard-apply-{connector}"


def _udev_apply_service_name(connector: str) -> str:
    """Each connector owns its complete unit."""
    return f"edid-wizard-apply@{connector}.service"


def _install_lock_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Stable lock shared by install, apply, confirm and removal."""
    return Path(os.path.abspath(state_dir)) / f".install-lock-{connector}"


def _grace_test_bootid_path(
    connector: str, *, state_dir: str = GRACE_STATE_DIR,
) -> Path:
    """Return the test-boot-id record file path (W8.G two-witness).

    Distinct from :func:`_grace_bootid_path` which records the boot the
    install happened on.  The test-boot-id file is written by the
    standalone revert script on its FIRST non-install-boot run, marking
    the boot during which the user can validate the new EDID.  Action on
    the marker (revert vs cleanup) is deferred until a subsequent boot
    whose boot_id differs from BOTH the install and test boot ids.

    This gives the user a full boot of test time before any auto-revert.
    """
    return Path(os.path.abspath(state_dir)) / f"test-bootid-{connector}"


def _grace_script_path(
    connector: str, *, script_dir: str = GRACE_SCRIPT_DIR,
) -> Path:
    """Return the standalone revert script path."""
    return Path(os.path.abspath(script_dir)) / _grace_script_name(connector)


def _service_name(connector: str) -> str:
    """Return the systemd service unit name for a connector."""
    return f"edid-wizard-{connector}.service"


def _udev_rule_name(connector: str) -> str:
    """Return the udev rule filename for a connector."""
    return f"90-edid-wizard-{connector}.rules"


def _udev_oneshot_rule_name(connector: str) -> str:
    """One-shot rules cannot coexist with ordinary rules."""
    return f"91-edid-wizard-oneshot-{connector}.rules"


def _installed_override_paths(
    method: str,
    connector: str,
    *,
    firmware_dir: str = "/lib/firmware/edid",
    edid_dir: str = "/etc/edid-wizard/overrides",
    service_dir: str = "/etc/systemd/system",
    rules_dir: str = "/etc/udev/rules.d",
) -> list[Path]:
    """Primary files common to the API and the ownership record."""
    if method == "firmware":
        return [Path(os.path.abspath(firmware_dir)) / f"{connector}.bin"]
    if method == "systemd":
        return [
            Path(os.path.abspath(edid_dir)) / f"{connector}.bin",
            Path(os.path.abspath(service_dir)) / _service_name(connector),
        ]
    if method == "udev":
        return [
            Path(os.path.abspath(edid_dir)) / f"{connector}.bin",
            Path(os.path.abspath(rules_dir)) / _udev_rule_name(connector),
        ]
    raise ValueError(f"unknown persist method: {method!r}")


def _debugfs_path_for_connector(connector: str) -> str:
    """Connector-specific debugfs endpoint."""
    card_num = extract_card_number(connector)
    suffix = extract_connector_suffix(connector)
    return f"/sys/kernel/debug/dri/{card_num}/{suffix}/edid_override"

FIRMWARE_DIR = "/lib/firmware/edid"
OVERRIDE_DIR = "/etc/edid-wizard/overrides"
RULES_DIR = "/etc/udev/rules.d"
SERVICE_DIR = "/etc/systemd/system"


@dataclass(frozen=True)
class Paths:
    """Every persisted path is derived from validated roots, including during recovery."""

    state: str = GRACE_STATE_DIR
    firmware: str = FIRMWARE_DIR
    overrides: str = OVERRIDE_DIR
    rules: str = RULES_DIR
    services: str = SERVICE_DIR
    scripts: str = GRACE_SCRIPT_DIR
    rehearsal: str = REHEARSAL_MARKER_DIR

    def __post_init__(self) -> None:
        for name, path in vars(self).items():
            if not isinstance(path, str) or not path or "\x00" in path:
                raise ValueError(f"Invalid persistence directory {name}")
            object.__setattr__(self, name, os.path.abspath(path))

    def record(self, connector: str) -> Path:
        return Path(self.state) / f"installation-{connector}.json"

    def journal(self, connector: str) -> Path:
        return Path(self.state) / f"transaction-{connector}.json"

    def backup(self, connector: str, installation_id: str) -> Path:
        return Path(self.state) / "backups" / f"{connector}-{installation_id}.json"

    def grace_files(self, connector: str) -> list[Path]:
        return [
            _grace_marker_path(connector, state_dir=self.state),
            _grace_bootid_path(connector, state_dir=self.state),
            _grace_test_bootid_path(connector, state_dir=self.state),
            Path(self.services) / _grace_unit_name(connector),
        ]

    def trial_files(self, connector: str) -> list[Path]:
        pending = _udev_pending_path(connector, state_dir=self.state)
        return [
            pending,
            _udev_install_bootid_path(connector, state_dir=self.state),
            _udev_last_apply_bootid_path(connector, state_dir=self.state),
            _udev_permanent_path(connector, state_dir=self.state),
            pending.with_name(pending.name + ".consuming"),
        ]

    def primary(self, connector: str, method: str, *, oneshot: bool = False) -> list[Path]:
        files = _installed_override_paths(
            method, connector, firmware_dir=self.firmware, edid_dir=self.overrides,
            service_dir=self.services, rules_dir=self.rules,
        )
        if method == "udev":
            if oneshot:
                files[1] = Path(self.rules) / _udev_oneshot_rule_name(connector)
            files.extend([
                Path(self.scripts) / _udev_apply_script_name(connector),
                Path(self.services) / _udev_apply_service_name(connector),
            ])
        return files


def effective_firmware_dir(
    firmware_dir: str = FIRMWARE_DIR,
    *,
    bootloader: BootloaderBackend | None = None,
    initramfs: InitramfsBackend | None = None,
) -> str:
    """Resolve the firmware staging directory, using /etc/edid-wizard/firmware on rpm-ostree."""
    if firmware_dir != FIRMWARE_DIR:
        return firmware_dir
    from .._immutable import detect_host_environment
    from .._ostree_backends import RpmOstreeBootBackend, RpmOstreeInitramfsBackend
    from .._platform_contract import OSTREE_FIRMWARE_DIR

    if isinstance(bootloader, RpmOstreeBootBackend) or isinstance(initramfs, RpmOstreeInitramfsBackend):
        return OSTREE_FIRMWARE_DIR
    if bootloader is None and initramfs is None and detect_host_environment().kind == "rpm-ostree":
        return OSTREE_FIRMWARE_DIR
    return FIRMWARE_DIR


def uses_systemd_udev() -> bool:
    return Path("/run/systemd/system").is_dir() and os.access("/usr/bin/systemctl", os.X_OK)


def planned_paths(
    connector: str, method: str, *, grace: bool = False, oneshot: bool = False,
) -> list[Path]:
    """Static application paths only. Boot configuration and backup IDs are resolved at install."""
    validate_connector(connector)
    if oneshot and (grace or method != "udev"):
        raise ValueError("One-shot applies to udev only and cannot be combined with grace")
    roots = Paths()
    if method == "firmware":
        resolved_fw = effective_firmware_dir(roots.firmware)
        if resolved_fw != roots.firmware:
            roots = replace(roots, firmware=resolved_fw)
    files = roots.primary(connector, method, oneshot=oneshot)
    if method == "udev" and not uses_systemd_udev():
        files.pop()
    if grace:
        marker, boot, _, unit = roots.grace_files(connector)
        files.extend([marker, boot, unit])
    if oneshot:
        # The pending claim is created before the write and consumed on successful readback.
        files.extend(roots.trial_files(connector)[:3])
    return [*files, roots.record(connector)]
