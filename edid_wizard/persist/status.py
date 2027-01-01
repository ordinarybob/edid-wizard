"""Report installed, current and next-boot evidence separately."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .. import system
from .._bootloader_backends import kernel_arg_present
from .._errors import PersistError
from .._extra_bootloaders import assess_uki_safety
from .._immutable import detect_host_environment
from .._naming import validate_connector
from ._io import pending_group, regular_file, service_enabled
from ._kernel import running_firmware_mapping, running_kernel_support
from ._paths import (
    FIRMWARE_DIR,
    GRACE_STATE_DIR,
    OVERRIDE_DIR,
    RULES_DIR,
    SERVICE_DIR,
    Paths,
    effective_firmware_dir,
)
from ._reload import service_reload_id
from ._state import (
    _MAX_STATE_ENTRIES,
    Installation,
    boot_id,
    check_unmanaged_firmware,
    digest,
    read_installation,
    writer_conflict,
)
from .firmware import _check_search_order, check_firmware_selector, get_firmware_kernel_param
from .grace import _verify_marker
from .oneshot import confirmed_oneshot, witnessed

_UNSET: Any = object()


def _compute_state_label(
    persisted_hex: str | None,
    effective_hex: str | None,
    loaded_hex: str | None,
) -> str:
    """Classify byte comparisons only. The status caller checks ownership and activation."""
    if persisted_hex is None:
        return "loaded_only" if loaded_hex is not None else "none"
    persisted = persisted_hex.lower()
    if loaded_hex is not None and loaded_hex.lower() != persisted:
        return "persisted_drifted_from_loaded"
    if effective_hex is not None and effective_hex.lower() == persisted:
        return "active_matches_persisted"
    return "persisted_pending_reboot"


def _add_note(target: list[str], message: str) -> None:
    if message not in target:
        target.append(message)


def format_display_state_label(
    state_label: str,
    *,
    installed_method: str | None = None,
    pending_confirmation: bool = False,
    rehearsal: bool = False,
    trial_boot_id: str | None = None,
    current_boot_id: str | None = None,
    apply_verified: bool = False,
    temporary_override_active: bool = False,
    service_reload_id: str | None = None,
    transaction_pending: bool = False,
    connected: bool | None = None,
    edid_read_error: str | None = None,
) -> str:
    """Return a shared plain-English status label for CLI and web status bars."""
    if state_label == "access_limited":
        return "Verification limited (run with sudo)"
    if service_reload_id:
        return "Service reload needed (files restored)"
    if transaction_pending:
        return "Operation interrupted — check recovery record"
    if state_label == "mismatch_needs_investigation":
        return "Needs investigation"
    if state_label == "oneshot_consumed":
        return "One-shot trial ended (rebooted or inactive)"
    on_trial_boot = bool(trial_boot_id and current_boot_id and trial_boot_id == current_boot_id)
    if rehearsal and pending_confirmation:
        return "Rehearsal ready to confirm" if on_trial_boot else "Rehearsal pending next reboot"
    if pending_confirmation:
        if on_trial_boot:
            return "Trial active — confirm to keep" if apply_verified else "Trial boot active (not verified yet)"
        return "Staged — pending next reboot"
    if installed_method is None:
        if temporary_override_active:
            return "Temporary override active (clears on reboot)"
        if edid_read_error:
            return "Display EDID unreadable"
        if state_label == "loaded_only":
            return "Loaded in browser (not installed)"
        return "Not installed"
    if state_label == "active_matches_persisted":
        return "Active"
    if state_label == "persisted_drifted_from_loaded":
        return "Active (differs from browser copy)"
    if state_label == "persisted_pending_reboot":
        if connected is False:
            return "Installed (display disconnected)"
        if installed_method == "udev":
            return "Installed (applies on hotplug or reboot)"
        return "Staged — pending next reboot"
    return state_label.replace("_", " ").capitalize()


def _parse_quarantine_reason(reason_path: Path) -> tuple[str | None, str | None, bool]:
    try:
        if regular_file(reason_path) is None:
            return None, None, False
        text = reason_path.read_text(encoding="utf-8", errors="replace")
    except PermissionError:
        return None, None, True
    except OSError:
        return None, None, False
    reason_lines: list[str] = []
    method: str | None = None
    for line in text.splitlines():
        if line.startswith("method="):
            method = line.removeprefix("method=").strip() or None
        elif line.startswith("reason="):
            reason_lines.append(line.removeprefix("reason=").strip())
        elif line.startswith("cleanup_error="):
            reason_lines.append(line.removeprefix("cleanup_error=").strip())
    summary = "; ".join(part for part in reason_lines if part) or None
    return summary, method, False


def _scan_recovery_artifacts(state_dir: str, connector: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan quarantined-<connector>-* dirs and reboot witness files without poisoning status."""
    root = Path(state_dir)
    if root.is_symlink():
        return [], []
    try:
        entries = os.scandir(root)
    except (FileNotFoundError, PermissionError, OSError):
        return [], []
    q_prefix = f"quarantined-{connector}-"
    d_prefix = f"deadline-reboot-{connector}-"
    f_prefix = f"firmware-reboot-{connector}-"
    quarantined: list[dict[str, Any]] = []
    witnesses: list[dict[str, Any]] = []
    with entries:
        for index, entry in enumerate(entries):
            if index >= _MAX_STATE_ENTRIES:
                break
            name = entry.name
            entry_path = root / name
            if name.startswith(q_prefix):
                try:
                    if entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                install_id = name.removeprefix(q_prefix)
                reason, method, limited = _parse_quarantine_reason(entry_path / "reason.txt")
                quarantined.append({
                    "installation_id": install_id,
                    "path": str(entry_path),
                    "reason": reason,
                    "method": method,
                    "access_limited": limited,
                })
            elif name.endswith(".witness") and (name.startswith(d_prefix) or name.startswith(f_prefix)):
                kind = "deadline" if name.startswith(d_prefix) else "firmware"
                prefix = d_prefix if kind == "deadline" else f_prefix
                install_id = name.removeprefix(prefix).removesuffix(".witness")
                boot_val: str | None = None
                try:
                    if regular_file(entry_path) is None:
                        continue
                    parsed = json.loads(entry_path.read_bytes().decode("utf-8"))
                    if isinstance(parsed, dict) and isinstance(parsed.get("boot"), str):
                        boot_val = parsed["boot"]
                except (PermissionError, OSError, UnicodeDecodeError, ValueError):
                    boot_val = None
                witnesses.append({
                    "kind": kind,
                    "installation_id": install_id,
                    "boot": boot_val,
                    "path": str(entry_path),
                })
    quarantined.sort(key=lambda item: (item["installation_id"], item["path"]))
    witnesses.sort(key=lambda item: (item["kind"], item["installation_id"], item["path"]))
    return quarantined, witnesses


def _call_verify_firmware_file(
    builder: Any,
    fw_path: str,
    *,
    expected_bytes: bytes | None,
    expected_sha256: str | None,
) -> bool | None:
    params: Any
    try:
        params = inspect.signature(builder.verify_firmware_file).parameters
    except (TypeError, ValueError):
        params = {}
    kwargs: dict[str, Any] = {}
    if expected_bytes is not None and "expected_bytes" in params:
        kwargs["expected_bytes"] = expected_bytes
    if expected_sha256 is not None and "expected_sha256" in params:
        kwargs["expected_sha256"] = expected_sha256
    result = builder.verify_firmware_file(fw_path, **kwargs)
    return result if isinstance(result, bool) else None


def _status_baseline(
    record: Installation, issues: list[str], access_notes: list[str],
) -> tuple[bytes | None, bool | None]:
    try:
        return record.baseline(), True
    except PersistError as error:
        if isinstance(error.__cause__, PermissionError):
            _add_note(
                access_notes,
                f"Cannot verify the backup. Run sudo edid-wizard persist-status {record.connector} "
                "as administrator (read-only status checks do not trigger Polkit).",
            )
            return None, None
        issues.append(str(error))
        return None, False


def get_persistence_status(
    connector: str, *, firmware_dir: str = FIRMWARE_DIR, edid_dir: str = OVERRIDE_DIR,
    service_dir: str = SERVICE_DIR, rules_dir: str = RULES_DIR, loaded_hex: str | None = None,
    state_dir: str = GRACE_STATE_DIR, include_pre_install: bool = False,
    host_environment: Any = _UNSET, secure_boot: Any = _UNSET, desktop_environment: Any = _UNSET,
) -> dict[str, Any]:
    """An active label requires both an owned configuration and matching observed bytes."""
    from . import (
        _resolve_status_bootloader_backend,
        _resolve_status_initramfs_backend,
        detect_desktop_environment,
        firmware_backends,
        firmware_kernel_support,
        read_edid_from_drm,
    )

    validate_connector(connector)
    issues: list[str] = []
    access_notes: list[str] = []
    boot_probe_notes: list[str] = []
    firmware_dir = effective_firmware_dir(firmware_dir)
    roots = Paths(state=state_dir, firmware=firmware_dir, overrides=edid_dir, rules=rules_dir, services=service_dir)
    record = None
    owner_unreadable = False
    backup_verified = None
    baseline = None
    other_writer = None
    restricted = (
        f"Cannot inspect all installation files for {connector}. "
        f"Run sudo edid-wizard persist-status {connector} as administrator "
        "(read-only status checks do not trigger Polkit)."
    )
    transaction_pending = False
    group_recovery_path = None
    try:
        record = read_installation(connector, state_dir)
        if record:
            roots = record.roots
            record.check_files()
            if not record.rehearsal:
                other_writer = writer_conflict(connector, roots, record)
    except PermissionError:
        owner_unreadable = record is None
        issues.append(restricted)
    except (ValueError, OSError, PersistError) as exc:
        issues.append(str(exc))

    def present(path: Path) -> bool:
        try:
            return regular_file(path) is not None
        except PermissionError:
            if restricted not in issues:
                issues.append(restricted)
            return False
        except OSError as exc:
            if str(exc) not in issues:
                issues.append(str(exc))
            return False

    fw = roots.primary(connector, "firmware")[0]
    local, service = roots.primary(connector, "systemd")
    _, rule, *helpers = roots.primary(connector, "udev")
    one_rule = roots.primary(connector, "udev", oneshot=True)[1]
    has_fw, has_local, has_unit = present(fw), present(local), present(service)
    if fw == local and record and not record.rehearsal:
        # A custom directory can give both methods the same payload name.
        has_fw = has_fw and record.method == "firmware"
        has_local = has_local and record.method != "firmware"
    plain, one = present(rule), present(one_rule)
    if plain and one or has_unit and (plain or one) or has_fw and (has_unit or plain or one):
        present_paths = [
            str(p) for p, flag in ((fw, has_fw), (service, has_unit), (rule, plain), (one_rule, one)) if flag
        ]
        issues.append(
            f"Conflicting persistence methods or duplicate udev rules on {connector}: "
            f"{', '.join(present_paths)}. Run sudo edid-wizard persist-status {connector} and remove the extra file."
        )
    elif other_writer:
        issues.append(other_writer)
    unmanaged_firmware_issue = False
    if not owner_unreadable and not record:
        if any((has_fw, has_local, has_unit, plain, one)) or any(present(p) for p in helpers):
            found = [
                str(p)
                for p, flag in ((fw, has_fw), (local, has_local), (service, has_unit), (rule, plain), (one_rule, one))
                if flag
            ]
            detail = f" ({', '.join(found)})" if found else ""
            issues.append(
                f"Unmanaged or incomplete installation on {connector}{detail}. "
                "No ownership record is available; inspect and clean up manually before reinstalling."
            )
        try:
            check_unmanaged_firmware(connector)
        except PersistError as exc:
            unmanaged_firmware_issue = True
            issues.append(str(exc))
    if not owner_unreadable and not (record and record.grace) and any(
        present(p) for p in roots.grace_files(connector)
    ):
        found_grace = [str(p) for p in roots.grace_files(connector) if present(p)]
        issues.append(
            f"Recovery files have no matching grace installation on {connector} ({', '.join(found_grace)}). "
            f"Inspect saved state with sudo edid-wizard persist-status {connector} before retrying."
        )
    if not owner_unreadable and not (record and record.oneshot) and any(
        present(p) for p in roots.trial_files(connector)
    ):
        found_trial = [str(p) for p in roots.trial_files(connector) if present(p)]
        issues.append(
            f"One-shot files have no matching installation on {connector} ({', '.join(found_trial)}). "
            f"Inspect saved state with sudo edid-wizard persist-status {connector} before retrying."
        )

    def check_service(unit: Path, *, trial: bool = False) -> bool:
        try:
            if present(unit) and service_enabled(unit.name, strict=True):
                return True
        except (OSError, ValueError, PersistError, subprocess.SubprocessError) as exc:
            action = f"verify trial recovery unit {unit.name}" if trial else f"check systemd activation for {unit.name}"
            issues.append(
                f"Cannot {action}: {exc}. Check systemctl status {unit.name}."
            )
            return False
        if trial:
            issues.append(
                f"Trial recovery unit {unit.name} is not enabled. "
                f"Check systemctl status {unit.name} or remove the trial with "
                f"sudo edid-wizard unpersist {connector} --confirm."
            )
        else:
            issues.append(
                f"Systemd service {unit.name} is not enabled. "
                f"Check systemctl status {unit.name} or reinstall."
            )
        return False

    enabled = has_unit and check_service(service)

    connected: bool | None = None
    edid_read_error: str | None = None
    effective: str | None = None
    try:
        connected = bool(system.connector_connected(connector))
    except PermissionError as exc:
        edid_read_error = f"Permission denied checking connection state for {connector}: {exc}"
    except (OSError, ValueError) as exc:
        edid_read_error = f"Cannot check connection state for {connector}: {exc}"
    if connected:
        try:
            effective = read_edid_from_drm(connector).hex()
        except PermissionError as exc:
            edid_read_error = (
                f"Permission denied reading current EDID for {connector} "
                f"(run sudo edid-wizard persist-status {connector} as administrator): {exc}"
            )
        except (OSError, ValueError) as exc:
            edid_read_error = str(exc) or type(exc).__name__

    persisted: str | None = None
    persisted_bytes: bytes | None = None
    source: str | None = None
    target = record.primary[0] if record and not record.rehearsal else None
    if target is None and has_fw != has_local:
        target = fw if has_fw else local
    if target is not None and present(target):
        try:
            # check_files verified an earlier read. Bind the returned bytes to the same owner.
            payload = target.read_bytes()
            if record and not record.rehearsal and digest(payload) != record.sha256:
                issues.append(
                    f"The saved EDID at {target} differs from the installation record for {connector}. "
                    f"Remove and reinstall with sudo edid-wizard unpersist {connector} --confirm."
                )
            persisted_bytes = payload
            persisted = payload.hex()
            source = "disk_file" if target == fw and has_fw else "override_file"
        except OSError as exc:
            issues.append(f"Cannot read saved EDID at {target}: {exc}")

    arg = get_firmware_kernel_param(connector)
    current: bool | None = None
    cmdline_error: str | None = None
    try:
        with open("/proc/cmdline", encoding="ascii", errors="replace") as stream:
            current = kernel_arg_present(stream.read(), arg)
    except (OSError, ValueError, PersistError) as exc:
        cmdline_error = f"Cannot read /proc/cmdline: {exc}"
    future: bool | None = None
    snippet: bool | None = False
    recovery: bool | None = False
    image: bool | None = None
    loader = builder = None
    kernel_support: bool | None = None
    releases: tuple[str, ...] = ()
    managed_fw = bool(record and record.method == "firmware" and not record.rehearsal)
    local_owned = bool(record and not managed_fw)
    runtime: bool | None = None
    fw_access_limited = False
    recovery_access_limited = False
    if managed_fw:
        # A hotplug or a second GPU can invalidate a previously unique selector.
        try:
            check_firmware_selector(connector)
        except PermissionError:
            fw_access_limited = True
            _add_note(
                access_notes,
                f"Cannot verify firmware selector. Run sudo edid-wizard persist-status {connector} "
                "as administrator (read-only status checks do not trigger Polkit).",
            )
        except (OSError, ValueError) as exc:
            issues.append(str(exc))
        try:
            runtime = running_firmware_mapping(arg)
            if runtime is not None and current is not None and runtime != current:
                issues.append(
                    f"The running DRM firmware selection ({runtime}) differs from the boot command line "
                    f"({current}) for {arg}. Reboot or inspect /sys/module/drm/parameters/edid_firmware."
                )
        except PermissionError:
            fw_access_limited = True
            _add_note(
                access_notes,
                "Cannot verify the running DRM firmware parameter. "
                f"Run sudo edid-wizard persist-status {connector} as administrator "
                "(read-only status checks do not trigger Polkit).",
            )
        except OSError as exc:
            issues.append(f"Cannot verify the running DRM firmware parameter for {arg}: {exc}")
    try:
        if managed_fw and record:
            loader, builder = firmware_backends(
                bootloader_name=record.bootloader, initramfs_name=record.initramfs,
            )
            support = firmware_kernel_support(builder)
            kernel_support, releases = support.supported, support.releases
            if support.issue:
                issues.append(support.issue)
        else:
            loader = _resolve_status_bootloader_backend()
            builder = _resolve_status_initramfs_backend()
    except Exception as exc:
        if local_owned:
            _add_note(boot_probe_notes, f"Skipped firmware backend check: {exc}")
        elif isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
            fw_access_limited = True
            _add_note(
                access_notes,
                "Cannot inspect bootloader or boot image files. "
                f"Run sudo edid-wizard persist-status {connector} as administrator "
                "(read-only status checks do not trigger Polkit).",
            )
        else:
            issues.append(
                f"Cannot resolve the installed firmware backends: {exc}. "
                f"Run sudo edid-wizard persist-status {connector} as administrator."
            )
    if loader:
        try:
            future = loader.has_kernel_arg(arg)
        except Exception as exc:
            future = None
            if local_owned:
                _add_note(boot_probe_notes, f"Unknown next-boot firmware mapping: {exc}")
            elif isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(
                    access_notes,
                    f"Unknown next-boot mapping. Run sudo edid-wizard persist-status {connector} "
                    "as administrator (read-only status checks do not trigger Polkit).",
                )
            else:
                issues.append(
                    f"Unknown next-boot mapping for {arg}: {exc}. "
                    f"Run sudo edid-wizard persist-status {connector} as administrator."
                )
        try:
            recovery = bool(loader.has_recovery_entry())
        except Exception as exc:
            recovery = None
            if local_owned:
                _add_note(boot_probe_notes, f"Unknown firmware recovery status: {exc}")
            elif isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                recovery_access_limited = True
                _add_note(
                    access_notes,
                    f"Unknown recovery status. Run sudo edid-wizard persist-status {connector} "
                    "as administrator (read-only status checks do not trigger Polkit).",
                )
            else:
                issues.append(
                    f"Unknown recovery status: {exc}. "
                    f"Run sudo edid-wizard persist-status {connector} as administrator."
                )
    if builder:
        try:
            snippet = builder.is_firmware_file_registered(str(fw))
            if managed_fw and snippet and has_fw and record:
                expected_bytes = (
                    persisted_bytes
                    if persisted_bytes is not None and digest(persisted_bytes) == record.sha256
                    else None
                )
                image = _call_verify_firmware_file(
                    builder,
                    str(fw),
                    expected_bytes=expected_bytes,
                    expected_sha256=record.sha256,
                )
        except Exception as exc:
            snippet = None
            if local_owned:
                _add_note(boot_probe_notes, f"Cannot verify firmware image registration: {exc}")
            elif isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(
                    access_notes,
                    f"Cannot verify firmware image. Run sudo edid-wizard persist-status {connector} "
                    "as administrator (read-only status checks do not trigger Polkit).",
                )
            else:
                issues.append(
                    f"Cannot verify firmware image for {fw}: {exc}. "
                    f"Run sudo edid-wizard persist-status {connector} as administrator."
                )
    if managed_fw and has_fw and releases:
        try:
            _check_search_order(fw, releases, builder)
        except PersistError as exc:
            if isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(
                    access_notes,
                    f"Cannot check firmware search order. Run sudo edid-wizard persist-status {connector} "
                    "as administrator (read-only status checks do not trigger Polkit).",
                )
            else:
                issues.append(str(exc))
    ready = bool(managed_fw and has_fw and future and snippet and image and persisted and kernel_support)
    if managed_fw and not ready and not (
        fw_access_limited and has_fw and persisted and kernel_support is True
        and future is not False and snippet is not False and image is not False
    ):
        missing_checks = [
            name
            for name, ok in (
                (f"firmware file {fw}", has_fw),
                (f"kernel argument {arg}", future),
                ("initramfs registration", snippet),
                ("initramfs contents", image),
                ("kernel firmware support", kernel_support),
            )
            if not ok
        ]
        detail = f" ({', '.join(missing_checks)})" if missing_checks else ""
        issues.append(
            f"Next-boot firmware configuration or image could not be verified{detail}. "
            f"Run sudo edid-wizard persist-status {connector} as administrator."
        )
    if managed_fw and loader and loader.supports_recovery_entry and not recovery and not recovery_access_limited:
        issues.append(
            f"Firmware recovery entry could not be verified for {connector}. "
            f"Reinstall or run sudo edid-wizard persist-status {connector} as administrator."
        )
    if current and not has_fw and not unmanaged_firmware_issue:
        issues.append(
            f"The running kernel has {arg} but no stored firmware file was verified at {fw}. "
            "Check your boot entry or reinstall firmware persistence."
        )
    if not owner_unreadable and not record and (future or snippet):
        issues.append(
            f"A next-boot firmware mapping ({arg}) or image registration ({fw}) has no matching "
            "installation record. Remove stale boot configuration before installing."
        )

    pending = False
    trial_boot: str | None = None
    active = bool(persisted and effective == persisted)
    recovery_unit = None
    current_boot: str | None = None
    try:
        current_boot = boot_id()
    except (OSError, ValueError, PersistError):
        current_boot = None
    if record and record.grace:
        pending = True
        recovery_unit = roots.grace_files(connector)[-1]
        try:
            trial_boot = _verify_marker(record)
            if trial_boot is None:
                active = False
            elif trial_boot != (current_boot or boot_id()):
                active = False
                issues.append(
                    f"The trial boot has passed and automatic recovery has not completed on {connector}. "
                    f"Check journalctl -u {recovery_unit.name}, reboot, or run "
                    f"sudo edid-wizard unpersist {connector} --confirm."
                )
            check_service(recovery_unit, trial=True)
        except (OSError, ValueError, PersistError, subprocess.SubprocessError) as exc:
            issues.append(f"Cannot verify trial recovery unit {recovery_unit.name}: {exc}")
    if record and record.rehearsal:
        active = False
    elif record:
        # Read the recovery archive after service checks. A group replacement
        # also depends on its predecessor's archive throughout the trial.
        baseline, backup_verified = _status_baseline(record, issues, access_notes)
    temporary_override_active = False
    temporary_override_sha256: str | None = None
    if not record or (not record.rehearsal and record.method == "firmware"):
        try:
            observed_temp = system.override_status(connector)
        except (FileNotFoundError, PermissionError, OSError, ValueError):
            observed_temp = None
        if observed_temp is not None and observed_temp.override is not None:
            temporary_override_sha256 = digest(observed_temp.override)
            temporary_override_active = bool(observed_temp.active)
    if record and persisted and not record.rehearsal:
        try:
            installed = bytes.fromhex(persisted)
            if baseline is None:
                # The driver's byte limit is independent of the missing display evidence.
                active = False
                system.validate_driver_capacity(connector, installed)
            elif active:
                active = record.matches_active(installed, baseline=baseline)
            else:
                # Even an inactive file can be selected by the next boot.
                if record.experimental:
                    system.validate_connector_candidate(connector, baseline, installed, allow_experimental=True)
                else:
                    system.validate_connector_candidate(connector, baseline, installed)
        except PermissionError:
            active = False
            _add_note(
                access_notes,
                "Cannot verify the debugfs override slot with current permissions. "
                f"Run sudo edid-wizard persist-status {connector} as administrator "
                "(read-only status checks do not trigger Polkit).",
            )
        except (OSError, ValueError) as exc:
            active = False
            issues.append(
                f"Cannot verify the installed EDID and display on {connector}: {exc}. "
                f"Run sudo edid-wizard persist-status {connector} as administrator."
            )
    running_support = None
    if managed_fw:
        if current:
            observed = running_kernel_support()
            running_support = observed.supported
            if observed.issue and observed.issue not in issues:
                issues.append(observed.issue)
        active = active and bool(current) and runtime is not False and running_support is True
    # A live display read can outlast a change to systemd activation.
    # Finish manager queries before rechecking the journals, archive and owner.
    if record and not record.rehearsal and not issues:
        if recovery_unit is not None:
            check_service(recovery_unit, trial=True)
        if record.method == "systemd":
            enabled = check_service(service)
    # Service and firmware checks can race an installation or removal. Read
    # the journal independently so damaged group state cannot hide a valid owner.
    try:
        members = pending_group(roots)
    except PermissionError:
        _add_note(
            access_notes,
            "Cannot inspect the group transaction journal. "
            f"Run sudo edid-wizard persist-status {connector} as administrator "
            "(read-only status checks do not trigger Polkit).",
        )
        if present(roots.journal("group")):
            transaction_pending = True
            group_recovery_path = str(roots.journal("group"))
    except (OSError, ValueError, PersistError) as exc:
        transaction_pending = True
        group_recovery_path = str(roots.journal("group"))
        issues.append(str(exc))
    else:
        if members:
            group_recovery_path = str(roots.journal("group"))
        if connector in members:
            transaction_pending = True
            issues.append(
                f"Group installation or removal pending for {connector}. "
                f"Recovery record: {group_recovery_path}. "
                f"Run sudo edid-wizard persist-status {connector} as administrator before retrying."
            )
    reload_id = None
    if present(roots.journal(connector)):
        reload_id = service_reload_id(connector, state_dir=state_dir)
        if reload_id:
            issues.append(
                f"Previous files restored, but reloading services failed for {connector}. "
                f"Run sudo edid-wizard retry-service-reload {connector} --recovery-id {reload_id} --dry-run."
            )
        else:
            journal_path = roots.journal(connector)
            try:
                with journal_path.open("rb"):
                    pass
            except PermissionError:
                _add_note(
                    access_notes,
                    f"Cannot inspect transaction journal {journal_path} (it may hold a retryable service reload). "
                    f"Run sudo edid-wizard persist-status {connector} as administrator "
                    "(read-only status checks do not trigger Polkit).",
                )
                transaction_pending = True
            else:
                transaction_pending = True
                issues.append(
                    f"Operation in progress or interrupted on {connector}. Recovery record: {journal_path}. "
                    "Wait for it to finish or inspect the record with "
                    f"sudo edid-wizard persist-status {connector} as administrator."
                )

    # A DRM or kernel lookup can outlive the current archive or the previous
    # generation required for recovery. Recheck before offering the original.
    if record and not record.rehearsal and not issues:
        baseline, backup_verified = _status_baseline(record, issues, access_notes)
    if record and record.oneshot:
        pending = record.activation != "confirmed"
        try:
            if not confirmed_oneshot(record):
                check_boot = current_boot or boot_id()
                if record.activation == "applied" and witnessed(record, check_boot):
                    pass
                elif (
                    record.activation == "applied"
                    and check_boot != record.boot
                    and witnessed(record, record.boot)
                ):
                    # Rebooting without confirming consumes a one-shot trial cleanly.
                    active = False
                else:
                    issues.append(
                        f"No complete one-shot application for this boot on {connector}. "
                        f"Remove the trial with sudo edid-wizard unpersist {connector} --confirm."
                    )
        except (OSError, ValueError, PersistError) as exc:
            issues.append(
                f"Cannot verify one-shot evidence for {connector}: {exc}. "
                f"Run sudo edid-wizard unpersist {connector} --confirm to clean up."
            )
    if record and not issues:
        try:
            if read_installation(connector, state_dir) != record:
                backup_verified = None
                issues.append("The installation changed during the status check. Refresh its status.")
            else:
                if record.grace:
                    reviewed_boot, trial_boot = trial_boot, None
                    trial_boot = _verify_marker(record)
                    if trial_boot != reviewed_boot:
                        issues.append("The trial boot changed during the status check. Refresh its status.")
                if record.rehearsal:
                    record.check_files()
                else:
                    # A competing writer or firmware mapping can appear during display and service checks.
                    record.check_live_writer()
        except PermissionError:
            _add_note(
                access_notes,
                "Cannot recheck the installation with current permissions. "
                f"Run sudo edid-wizard persist-status {connector} as administrator "
                "(read-only status checks do not trigger Polkit).",
            )
        except (OSError, ValueError, PersistError) as exc:
            if isinstance(exc.__cause__, PermissionError):
                _add_note(
                    access_notes,
                    "Cannot recheck the installation with current permissions. "
                    f"Run sudo edid-wizard persist-status {connector} as administrator "
                    "(read-only status checks do not trigger Polkit).",
                )
            else:
                issues.append(f"Cannot recheck the installation: {exc}")

    valid = bool(record and not issues and not access_notes and not record.rehearsal)
    # Never offer a backup from an incomplete, changing or unconfirmed installation.
    pre_install = baseline if valid and not pending and not transaction_pending and not reload_id else None
    verification_access_limited = bool(access_notes and not issues)
    if (owner_unreadable and issues == [restricted]) or verification_access_limited:
        label = "access_limited"
    elif issues:
        label = "mismatch_needs_investigation"
    elif record and record.oneshot and pending and not active:
        # An unconfirmed trial with complete application evidence cannot run again.
        label = "oneshot_consumed"
    else:
        label = _compute_state_label(persisted, effective if active else None, loaded_hex)
    grace_deadline: dict[str, int] = {}
    if record and record.grace and pending:
        from .grace import _deadline_seconds

        grace_deadline["grace_deadline_seconds"] = _deadline_seconds()
    host_env_dict: dict[str, Any] | None
    if host_environment is _UNSET:
        try:
            host_env_dict = detect_host_environment().to_dict()
        except (OSError, ValueError):
            host_env_dict = None
    else:
        host_env_dict = dict(host_environment) if isinstance(host_environment, dict) else host_environment
    secure_boot_dict: dict[str, Any] | None
    if secure_boot is _UNSET:
        try:
            secure_boot_dict = assess_uki_safety().to_dict()
        except (OSError, ValueError):
            secure_boot_dict = None
    else:
        secure_boot_dict = dict(secure_boot) if isinstance(secure_boot, dict) else secure_boot
    desktop_env: str | None = detect_desktop_environment() if desktop_environment is _UNSET else desktop_environment
    quarantined_trials, reboot_witnesses = _scan_recovery_artifacts(state_dir, connector)
    apply_verified = active and valid
    display_state_label = format_display_state_label(
        label,
        installed_method=record.method if record else None,
        pending_confirmation=pending,
        rehearsal=bool(record and record.rehearsal),
        trial_boot_id=trial_boot,
        current_boot_id=current_boot,
        apply_verified=apply_verified,
        temporary_override_active=temporary_override_active,
        service_reload_id=reload_id,
        transaction_pending=transaction_pending,
        connected=connected,
        edid_read_error=edid_read_error,
    )
    return {
        "service_reload_id": reload_id,
        "transaction_pending": transaction_pending,
        "group_recovery_path": group_recovery_path,
        "installation_id": record.installation_id if record else None,
        "installed_at": record.installed_at if record else "",
        "display_name": record.display_name if record else "",
        "summary": record.summary if record else "",
        "human_label": record.human_label() if record else "",
        "installation_sha256": record.sha256 if record and not record.rehearsal else None,
        "installed_method": record.method if record else None,
        "experimental": bool(record.experimental) if record else False,
        "activation": "incomplete" if issues else (record.activation if record else "none"),
        "pending_confirmation": pending,
        "trial_boot_id": trial_boot,
        "apply_verified": apply_verified,
        "backup_verified": backup_verified,
        "pre_install_sha256": digest(pre_install) if pre_install is not None else None,
        **({"pre_install_hex": pre_install.hex()} if include_pre_install and pre_install is not None else {}),
        "backup_path": str(record.backup) if record and not record.rehearsal else None,
        "issues": issues,
        "access_notes": access_notes,
        "boot_probe_notes": boot_probe_notes,
        "verification_access_limited": verification_access_limited,
        **grace_deadline,
        "quarantined_trials": quarantined_trials,
        "reboot_witnesses": reboot_witnesses,
        "temporary_override_active": temporary_override_active,
        "temporary_override_sha256": temporary_override_sha256,
        "connected": connected,
        "edid_read_error": edid_read_error,
        "cmdline_error": cmdline_error,
        "firmware_edid": has_fw,
        "firmware_edid_path": str(fw) if has_fw else None,
        "firmware_kernel_arg_current_boot": current,
        "firmware_runtime_mapping": runtime,
        "firmware_kernel_arg_next_boot": future,
        "firmware_initramfs_snippet": snippet,
        "firmware_image_verified": image,
        "firmware_kernel_supported": kernel_support,
        "firmware_running_kernel_supported": running_support,
        "firmware_kernel_releases": list(releases),
        "firmware_recovery_entry": recovery,
        "firmware_install_effective": ready and valid,
        "systemd_service": has_unit,
        "systemd_service_enabled": enabled,
        "systemd_service_path": str(service) if has_unit else None,
        "udev_rule": plain or one,
        "udev_rule_path": str(one_rule if one else rule) if plain or one else None,
        "udev_oneshot": one,
        "edid_override_path": str(local) if has_local else None,
        "desktop_environment": desktop_env,
        "host_environment": host_env_dict,
        "secure_boot": secure_boot_dict,
        "persisted_hex": persisted,
        "persisted_hex_source": source,
        "effective_hex": effective,
        "loaded_hex": loaded_hex,
        "state_label": label,
        "display_state_label": display_state_label,
    }
