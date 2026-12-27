"""EDID Wizard persistence facade — re-exports the decomposed submodules.

The legacy single-file ``edid_wizard.persist`` lives on as this package.
Every public (and historically-public-private) name is re-bound here so
imports of the form ``from edid_wizard.persist import X`` and patch
targets of the form ``edid_wizard.persist.X`` keep working unchanged.
"""

from __future__ import annotations

# `shutil` and `subprocess` stay imported here as module-bound names so
# test code that monkeypatches ``edid_wizard.persist.shutil.which`` /
# ``edid_wizard.persist.subprocess.run`` continues to hit the same
# lookup site that the implementation modules read through.
import shutil  # noqa: F401 - patched by tests via edid_wizard.persist.shutil
import subprocess  # noqa: F401 - patched by tests via edid_wizard.persist.subprocess

from .._bootloader_backends import (
    BootloaderBackend,
    GrubbyBackend,
    GrubMkconfigBackend,
    SystemdBootBackend,
    UpdateGrubBackend,
)
from .._errors import (
    BootloaderInvocationError,
    ConfirmGateError,
    InitramfsRegenerateError,
    LockdownActiveError,
    NoSupportedBootloaderError,
    NoSupportedInitramfsError,
)
from .._extra_bootloaders import LimineBackend, RefindBackend
from .._initramfs_backends import (
    BoosterBackend,
    DracutBackend,
    InitramfsBackend,
    MkinitcpioBackend,
    UpdateInitramfsBackend,
)
from .._lockdown import (
    detect_lockdown_mode,
    lockdown_diagnostic_text,
    probe_debugfs_writable,
)
from .._ostree_backends import RpmOstreeBootBackend, RpmOstreeInitramfsBackend
from .._subprocess import run as _run
from .._uki_backends import UkiBootBackend, UkiInitramfsBackend
from ..system import list_drm_connectors, read_edid_from_drm, require_root
from ._io import (
    _SUBPROCESS_TIMEOUT,
    _atomic_write_bytes,
    _atomic_write_text,
    _install_transaction,
)
from ._kernel import firmware_kernel_support, require_firmware_support
from ._manage import install_group, preflight_group, preflight_removal, remove_group
from ._paths import (
    GRACE_REVERT_BINARY,
    GRACE_SCRIPT_DIR,
    GRACE_STATE_DIR,
    REHEARSAL_MARKER_DIR,
    _debugfs_path_for_connector,
    _grace_bootid_path,
    _grace_marker_path,
    _grace_script_name,
    _grace_script_path,
    _grace_test_bootid_path,
    _grace_unit_name,
    _install_lock_path,
    _installed_override_paths,
    _service_name,
    _udev_apply_script_name,
    _udev_apply_service_name,
    _udev_install_bootid_path,
    _udev_last_apply_bootid_path,
    _udev_oneshot_rule_name,
    _udev_pending_path,
    _udev_permanent_path,
    _udev_rule_name,
    effective_firmware_dir,
    planned_paths,
)
from ._reload import retry_service_reload, service_reload_id
from ._result import InstallResult
from ._safety import (
    _guarded_join,
    _validate_edid_data,
)
from ._state import installed_method, list_installations
from ._trial_witness import (
    has_live_trial_witness,
    record_live_trial_witness,
    require_permanent_persist_safety,
    witness_path,
)
from .cascade import (
    _BOOTLOADER_BACKEND_CASCADE,
    _INITRAMFS_BACKEND_CASCADE,
    _resolve_status_bootloader_backend,
    _resolve_status_initramfs_backend,
    _status_construct_err,
    _status_probe_err,
    auto_select_method,
    firmware_backends,
    installation_review,
    preflight_candidate,
    preflight_install,
)
from .desktop import detect_desktop_environment
from .firmware import (
    check_firmware_selector,
    get_firmware_kernel_param,
    install_firmware_edid,
    list_firmware_edids,
    remove_firmware_edid,
)
from .grace import (
    _GRACE_UNIT_TEMPLATE,
    GRACE_CONFIRM_DEADLINE_SECONDS,
    _check_no_other_grace_pending,
    _current_boot_id,
    _parse_grace_marker_method,
    _write_rehearsal_log,
    confirm_grace,
    emergency_quarantine_to_native,
    install_grace_rehearsal_unit,
    remove_grace_unit,
    render_grace_unit,
    run_grace_deadline,
    run_grace_revert,
    unwind_interrupted_journal,
)
from .oneshot import confirm_oneshot, is_oneshot_install_pending
from .reset import preflight_reset_all, reset_all
from .status import _compute_state_label, get_persistence_status
from .systemd import (
    _SYSTEMD_SERVICE_TEMPLATE,
    install_systemd_override,
    remove_systemd_override,
)
from .udev import (
    _UDEV_APPLY_SERVICE_UNIT_TEMPLATE,
    _UDEV_ONESHOT_RULE_TEMPLATE,
    _UDEV_RULE_TEMPLATE,
    install_udev_override,
    remove_udev_override,
    render_udev_apply_script,
    render_udev_apply_service_unit,
    render_udev_oneshot_rule,
)

__all__ = [
    # _io
    "_SUBPROCESS_TIMEOUT",
    "_atomic_write_bytes",
    "_atomic_write_text",
    "_install_transaction",
    "retry_service_reload",
    "service_reload_id",
    # _result
    "InstallResult",
    # _safety
    "_guarded_join",
    "_validate_edid_data",
    # _paths
    "GRACE_REVERT_BINARY",
    "GRACE_SCRIPT_DIR",
    "GRACE_STATE_DIR",
    "REHEARSAL_MARKER_DIR",
    "_debugfs_path_for_connector",
    "_grace_bootid_path",
    "_grace_marker_path",
    "_grace_script_name",
    "_grace_script_path",
    "_grace_test_bootid_path",
    "_grace_unit_name",
    "_install_lock_path",
    "_installed_override_paths",
    "_service_name",
    "_udev_apply_script_name",
    "_udev_apply_service_name",
    "_udev_install_bootid_path",
    "_udev_last_apply_bootid_path",
    "_udev_oneshot_rule_name",
    "_udev_pending_path",
    "_udev_permanent_path",
    "_udev_rule_name",
    # cascade
    "_BOOTLOADER_BACKEND_CASCADE",
    "_INITRAMFS_BACKEND_CASCADE",
    "_resolve_status_bootloader_backend",
    "_resolve_status_initramfs_backend",
    "_status_construct_err",
    "_status_probe_err",
    "auto_select_method",
    "installation_review",
    "preflight_candidate",
    "preflight_install",
    # firmware
    "check_firmware_selector",
    "firmware_backends",
    "firmware_kernel_support",
    "require_firmware_support",
    "effective_firmware_dir",
    "planned_paths",
    "installed_method",
    "list_installations",
    "list_drm_connectors",
    "get_firmware_kernel_param",
    "install_firmware_edid",
    "list_firmware_edids",
    "remove_firmware_edid",
    # grace
    "_GRACE_UNIT_TEMPLATE",
    "GRACE_CONFIRM_DEADLINE_SECONDS",
    "_check_no_other_grace_pending",
    "_current_boot_id",
    "_parse_grace_marker_method",
    "_write_rehearsal_log",
    "confirm_grace",
    "emergency_quarantine_to_native",
    "install_grace_rehearsal_unit",
    "remove_grace_unit",
    "render_grace_unit",
    "run_grace_deadline",
    "run_grace_revert",
    "unwind_interrupted_journal",
    # trial witness
    "has_live_trial_witness",
    "record_live_trial_witness",
    "require_permanent_persist_safety",
    "witness_path",
    # oneshot
    "confirm_oneshot",
    "is_oneshot_install_pending",
    # desktop
    "detect_desktop_environment",
    # status
    "_compute_state_label",
    "get_persistence_status",
    # systemd
    "_SYSTEMD_SERVICE_TEMPLATE",
    "install_group",
    "preflight_group",
    "preflight_removal",
    "remove_group",
    "preflight_reset_all",
    "reset_all",
    "install_systemd_override",
    "remove_systemd_override",
    # udev
    "_UDEV_APPLY_SERVICE_UNIT_TEMPLATE",
    "_UDEV_ONESHOT_RULE_TEMPLATE",
    "_UDEV_RULE_TEMPLATE",
    "install_udev_override",
    "remove_udev_override",
    "render_udev_apply_script",
    "render_udev_apply_service_unit",
    "render_udev_oneshot_rule",
    # bootloader backends
    "BootloaderBackend",
    "GrubbyBackend",
    "GrubMkconfigBackend",
    "LimineBackend",
    "RefindBackend",
    "RpmOstreeBootBackend",
    "SystemdBootBackend",
    "UkiBootBackend",
    "UpdateGrubBackend",
    # initramfs backends
    "BoosterBackend",
    "DracutBackend",
    "InitramfsBackend",
    "MkinitcpioBackend",
    "RpmOstreeInitramfsBackend",
    "UkiInitramfsBackend",
    "UpdateInitramfsBackend",
    # errors
    "BootloaderInvocationError",
    "ConfirmGateError",
    "InitramfsRegenerateError",
    "LockdownActiveError",
    "NoSupportedBootloaderError",
    "NoSupportedInitramfsError",
    # lockdown
    "detect_lockdown_mode",
    "lockdown_diagnostic_text",
    "probe_debugfs_writable",
    # system / subprocess
    "_run",
    "read_edid_from_drm",
    "require_root",
]
