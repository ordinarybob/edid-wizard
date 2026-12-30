"""Report installed, current and next-boot evidence separately."""

from __future__ import annotations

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
from ._state import Installation, boot_id, check_unmanaged_firmware, digest, read_installation, writer_conflict
from .firmware import _check_search_order, check_firmware_selector, get_firmware_kernel_param
from .grace import _verify_marker
from .oneshot import confirmed_oneshot, witnessed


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


def _status_baseline(
    record: Installation, issues: list[str], access_notes: list[str],
) -> tuple[bytes | None, bool | None]:
    try:
        return record.baseline(), True
    except PersistError as error:
        if isinstance(error.__cause__, PermissionError):
            _add_note(access_notes, "Cannot verify the backup. Run persist-status as administrator.")
            return None, None
        issues.append(str(error))
        return None, False


def get_persistence_status(
    connector: str, *, firmware_dir: str = FIRMWARE_DIR, edid_dir: str = OVERRIDE_DIR,
    service_dir: str = SERVICE_DIR, rules_dir: str = RULES_DIR, loaded_hex: str | None = None,
    state_dir: str = GRACE_STATE_DIR, include_pre_install: bool = False,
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
    firmware_dir = effective_firmware_dir(firmware_dir)
    roots = Paths(state=state_dir, firmware=firmware_dir, overrides=edid_dir, rules=rules_dir, services=service_dir)
    record = None
    owner_unreadable = False
    backup_verified = None
    baseline = None
    other_writer = None
    restricted = "Cannot inspect all installation files. Run persist-status as administrator."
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
        issues.append("Conflicting persistence methods or duplicate udev rules")
    elif other_writer:
        issues.append(other_writer)
    unmanaged_firmware_issue = False
    if not owner_unreadable and not record:
        if any((has_fw, has_local, has_unit, plain, one)) or any(present(p) for p in helpers):
            issues.append("Unmanaged or incomplete installation. No ownership record is available.")
        try:
            check_unmanaged_firmware(connector)
        except PersistError as exc:
            unmanaged_firmware_issue = True
            issues.append(str(exc))
    if not owner_unreadable and not (record and record.grace) and any(
        present(p) for p in roots.grace_files(connector)
    ):
        issues.append("Recovery files have no matching grace installation. Check the saved state before retrying.")
    if not owner_unreadable and not (record and record.oneshot) and any(
        present(p) for p in roots.trial_files(connector)
    ):
        issues.append("One-shot files have no matching installation. Check the saved state before retrying.")

    def check_service(unit: Path, *, trial: bool = False) -> bool:
        try:
            if present(unit) and service_enabled(unit.name, strict=True):
                return True
        except (OSError, ValueError, PersistError, subprocess.SubprocessError) as exc:
            action = "verify trial recovery" if trial else "check systemd activation"
            issues.append(f"Cannot {action}: {exc}")
            return False
        issues.append("Trial recovery is not enabled" if trial else "Systemd service is not enabled")
        return False

    enabled = has_unit and check_service(service)

    try:
        effective = read_edid_from_drm(connector).hex() if system.connector_connected(connector) else None
    except (OSError, ValueError):
        effective = None
    persisted: str | None = None
    source: str | None = None
    target = record.primary[0] if record and not record.rehearsal else None
    if target is None and has_fw != has_local:
        target = fw if has_fw else local
    if target is not None and present(target):
        try:
            # check_files verified an earlier read. Bind the returned bytes to the same owner.
            payload = target.read_bytes()
            if record and not record.rehearsal and digest(payload) != record.sha256:
                issues.append("The saved EDID differs from the installation record")
            persisted = payload.hex()
            source = "disk_file" if target == fw and has_fw else "override_file"
        except OSError as exc:
            issues.append(str(exc))

    arg = get_firmware_kernel_param(connector)
    current: bool | None = None
    try:
        with open("/proc/cmdline", encoding="ascii", errors="replace") as stream:
            current = kernel_arg_present(stream.read(), arg)
    except (OSError, ValueError, PersistError):
        pass
    future: bool | None = None
    snippet = recovery = False
    image: bool | None = None
    loader = builder = None
    kernel_support: bool | None = None
    releases: tuple[str, ...] = ()
    managed_fw = bool(record and record.method == "firmware" and not record.rehearsal)
    runtime: bool | None = None
    fw_access_limited = False
    recovery_access_limited = False
    if managed_fw:
        # A hotplug or a second GPU can invalidate a previously unique selector.
        try:
            check_firmware_selector(connector)
        except PermissionError:
            fw_access_limited = True
            _add_note(access_notes, "Cannot verify firmware selector. Run persist-status as administrator.")
        except (OSError, ValueError) as exc:
            issues.append(str(exc))
        try:
            runtime = running_firmware_mapping(arg)
            if runtime is not None and current is not None and runtime != current:
                issues.append("The running DRM firmware selection differs from the boot command line")
        except PermissionError:
            fw_access_limited = True
            _add_note(
                access_notes,
                "Cannot verify the running DRM firmware parameter. Run persist-status as administrator.",
            )
        except OSError as exc:
            issues.append(f"Cannot verify the running DRM firmware parameter: {exc}")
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
        if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
            fw_access_limited = True
            _add_note(
                access_notes,
                "Cannot inspect bootloader or boot image files. Run persist-status as administrator.",
            )
        else:
            issues.append(f"Cannot resolve the installed firmware backends: {exc}")
    if loader:
        try:
            future = loader.has_kernel_arg(arg)
        except Exception as exc:
            if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(access_notes, "Unknown next-boot mapping. Run persist-status as administrator.")
            else:
                issues.append(f"Unknown next-boot mapping: {exc}")
        try:
            recovery = bool(loader.has_recovery_entry())
        except Exception as exc:
            if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                recovery_access_limited = True
                _add_note(access_notes, "Unknown recovery status. Run persist-status as administrator.")
            else:
                issues.append(f"Unknown recovery status: {exc}")
    if builder:
        try:
            snippet = builder.is_firmware_file_registered(str(fw))
            if managed_fw and snippet and has_fw:
                image = builder.verify_firmware_file(str(fw))
        except Exception as exc:
            if isinstance(exc, PermissionError) or isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(access_notes, "Cannot verify firmware image. Run persist-status as administrator.")
            else:
                issues.append(f"Cannot verify firmware image: {exc}")
    if managed_fw and has_fw and releases:
        try:
            _check_search_order(fw, releases, builder)
        except PersistError as exc:
            if isinstance(exc.__cause__, PermissionError):
                fw_access_limited = True
                _add_note(access_notes, "Cannot check firmware search order. Run persist-status as administrator.")
            else:
                issues.append(str(exc))
    ready = bool(managed_fw and has_fw and future and snippet and image and persisted and kernel_support)
    if managed_fw and not ready and not (
        fw_access_limited and has_fw and persisted and kernel_support is True
        and future is not False and snippet is not False and image is not False
    ):
        issues.append("Next-boot firmware configuration or image could not be verified")
    if managed_fw and loader and loader.supports_recovery_entry and not recovery and not recovery_access_limited:
        issues.append("Firmware recovery entry could not be verified")
    if current and not has_fw and not unmanaged_firmware_issue:
        issues.append("The running kernel has a mapping but no stored firmware file was verified")
    if not owner_unreadable and not record and (future or snippet):
        issues.append("A next-boot firmware mapping or image registration has no matching installation record.")

    pending = False
    trial_boot: str | None = None
    active = bool(persisted and effective == persisted)
    recovery_unit = None
    if record and record.grace:
        pending = True
        recovery_unit = roots.grace_files(connector)[-1]
        try:
            trial_boot = _verify_marker(record)
            if trial_boot is None:
                active = False
            elif trial_boot != boot_id():
                active = False
                issues.append("The trial boot has passed. Automatic recovery has not completed.")
            check_service(recovery_unit, trial=True)
        except (OSError, ValueError, PersistError, subprocess.SubprocessError) as exc:
            issues.append(f"Cannot verify trial recovery: {exc}")
    if record and record.rehearsal:
        active = False
    elif record:
        # Read the recovery archive after service checks. A group replacement
        # also depends on its predecessor's archive throughout the trial.
        baseline, backup_verified = _status_baseline(record, issues, access_notes)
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
                system.validate_connector_candidate(connector, baseline, installed)
        except PermissionError:
            active = False
            _add_note(
                access_notes,
                "Cannot verify the debugfs override slot with current permissions. "
                "Run persist-status as administrator.",
            )
        except (OSError, ValueError) as exc:
            active = False
            issues.append(f"Cannot verify the installed EDID and display: {exc}")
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
            "Cannot inspect the group transaction journal. Run persist-status as administrator.",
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
            issues.append(f"Group installation or removal pending. Recovery record: {group_recovery_path}")
    reload_id = None
    if present(roots.journal(connector)):
        reload_id = service_reload_id(connector, state_dir=state_dir)
        if reload_id:
            issues.append(f"Previous files restored. Retry the failed service reload for {connector}.")
        else:
            journal_path = roots.journal(connector)
            try:
                with journal_path.open("rb"):
                    pass
            except PermissionError:
                _add_note(
                    access_notes,
                    f"Cannot inspect transaction journal {journal_path}. Run persist-status as administrator.",
                )
                transaction_pending = True
            else:
                transaction_pending = True
                issues.append(f"Operation in progress or interrupted. Recovery record: {journal_path}")

    # A DRM or kernel lookup can outlive the current archive or the previous
    # generation required for recovery. Recheck before offering the original.
    if record and not record.rehearsal and not issues:
        baseline, backup_verified = _status_baseline(record, issues, access_notes)
    if record and record.oneshot:
        pending = record.activation != "confirmed"
        try:
            if not confirmed_oneshot(record) and (record.activation != "applied" or not witnessed(record, boot_id())):
                issues.append("No complete one-shot application for this boot")
        except (OSError, ValueError, PersistError) as exc:
            issues.append(f"Cannot verify one-shot evidence: {exc}")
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
                "Cannot recheck the installation with current permissions. Run persist-status as administrator.",
            )
        except (OSError, ValueError, PersistError) as exc:
            if isinstance(exc.__cause__, PermissionError):
                _add_note(
                    access_notes,
                    "Cannot recheck the installation with current permissions. Run persist-status as administrator.",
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
    try:
        host_env_dict = detect_host_environment().to_dict()
    except (OSError, ValueError):
        host_env_dict = None
    secure_boot_dict: dict[str, Any] | None
    try:
        secure_boot_dict = assess_uki_safety().to_dict()
    except (OSError, ValueError):
        secure_boot_dict = None
    return {
        "service_reload_id": reload_id,
        "transaction_pending": transaction_pending,
        "group_recovery_path": group_recovery_path,
        "installation_id": record.installation_id if record else None,
        "installation_sha256": record.sha256 if record and not record.rehearsal else None,
        "installed_method": record.method if record else None,
        "activation": "incomplete" if issues else (record.activation if record else "none"),
        "pending_confirmation": pending,
        "trial_boot_id": trial_boot,
        "apply_verified": active and valid,
        "backup_verified": backup_verified,
        "pre_install_sha256": digest(pre_install) if pre_install is not None else None,
        **({"pre_install_hex": pre_install.hex()} if include_pre_install and pre_install is not None else {}),
        "backup_path": str(record.backup) if record and not record.rehearsal else None,
        "issues": issues,
        "access_notes": access_notes,
        "verification_access_limited": verification_access_limited,
        **grace_deadline,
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
        "desktop_environment": detect_desktop_environment(),
        "host_environment": host_env_dict,
        "secure_boot": secure_boot_dict,
        "persisted_hex": persisted,
        "persisted_hex_source": source,
        "effective_hex": effective,
        "loaded_hex": loaded_hex,
        "state_label": label,
    }
