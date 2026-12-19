"""Connector-bound Linux persistence, verification and recovery commands."""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import persist, system
from ._cli_common import EX_GENERIC, EX_OK, UsageError, command, emit, json_requested, logger, preview, preview_exit
from ._cli_linux import digest, reviewed_displays
from ._errors import PersistError
from ._naming import validate_connector
from .interchange import load_edid
from .persist._paths import Paths
from .persist._state import admin_cli, validate_delivery

_INSTALLATION_ID = re.compile("[0-9a-f]{32}")


def _installation_id(args: argparse.Namespace) -> str:
    value = getattr(args, "installation_id", None)
    if not isinstance(value, str) or not _INSTALLATION_ID.fullmatch(value):
        raise UsageError("Supply the 32-digit hexadecimal --installation-id shown by persist-status")
    return value


def _preview_line(text: str) -> None:
    for line in text.splitlines():
        print(f"# {line}")


def _flags(method: str, grace: bool, oneshot: bool, rehearse: bool, dry_run: bool) -> None:
    violations = []
    if oneshot and grace:
        violations.append("--oneshot and --grace are mutually exclusive")
    if oneshot and rehearse:
        violations.append("--oneshot and --rehearse are mutually exclusive")
    if oneshot and method not in ("udev", "auto"):
        violations.append("--oneshot requires --method=udev")
    if rehearse and dry_run:
        violations.append("--rehearse and --dry-run are mutually exclusive")
    if rehearse and not grace:
        violations.append("--rehearse requires --grace")
    if violations:
        raise UsageError("\n".join(violations))


@command
def cmd_persist(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    dry = preview(args)
    method = args.method
    grace = bool(getattr(args, "grace", False))
    oneshot = bool(getattr(args, "oneshot", False))
    rehearse = bool(getattr(args, "rehearse", False))
    _flags(method, grace, oneshot, rehearse, getattr(args, "dry_run", False))
    previous_id = getattr(args, "previous_installation_id", None)
    if previous_id is not None:
        if dry or rehearse or oneshot:
            raise UsageError("Use --previous-installation-id only with --confirm to replace a saved installation")
        if not isinstance(previous_id, str) or not re.fullmatch("[0-9a-f]{32}", previous_id):
            raise UsageError("Supply the 32-digit hexadecimal --previous-installation-id shown by the dry run")
    if not dry:
        system.require_root("persist")
    if rehearse:
        if dry:
            return preview_exit(args)
        # Exercise the boot service alone, even on a system with no debugfs endpoint.
        result = persist.install_grace_rehearsal_unit(
            connector, confirm=True, method="systemd" if method == "auto" else method,
        )
    else:
        # Verification usually happens from a different directory after reboot.
        source = Path(args.edid_file).absolute()
        candidate = load_edid(source, getattr(args, "input_format", "auto"))
        actual = system.read_edid_from_drm(connector)
        owner = validate_delivery(connector, actual, candidate)
        method, loader, image, recovery = persist.preflight_install(connector, method)
        _flags(method, grace, oneshot, rehearse, dry)
        if dry:
            previous = persist.preflight_candidate(
                connector, candidate, method, grace=grace, oneshot=oneshot, expected_original=actual,
                bootloader=loader, initramfs=image,
            )
            if owner and previous != owner:
                raise PersistError("The active installation changed. Read the connector again.")
            _preview_line(f"Dry run for {connector}. Method: {method}. No files will be written.")
            _preview_line(f"Active SHA-256: {digest(actual)}")
            _preview_line(f"Proposed SHA-256: {digest(candidate)}")
            if previous:
                _preview_line(f"Replaces installation {previous}.")
                _preview_line(f"To replace it, include --previous-installation-id {previous} with --confirm.")
                if method != "firmware":
                    _preview_line(
                        "If the prior override masks the saved EDID, the service may clear it to verify the original."
                    )
            _preview_line("Installation will recheck ownership and save a backup. Planned paths:")
            for path in persist.planned_paths(connector, method, grace=grace, oneshot=oneshot):
                _preview_line(f"  {path}")
            if method == "firmware":
                _preview_line(f"Bootloader: {type(loader).__name__}. Image builder: {type(image).__name__}.")
                _preview_line(f"Add {persist.get_firmware_kernel_param(connector)} and rebuild the boot image.")
                _preview_line(f"Recovery entry supported: {recovery}")
            elif method == "systemd":
                _preview_line("Reload systemd and enable the override service.")
            else:
                _preview_line("Reload udev rules.")
            if oneshot:
                _preview_line("Apply now and require verified readback before confirmation on this boot.")
            if grace:
                roots = Paths()
                _preview_line(persist.render_grace_unit(
                    connector, firmware_dir=roots.firmware, edid_dir=roots.overrides, rules_dir=roots.rules,
                ))
                _preview_line("Enable recovery on the next boot after an unconfirmed test boot.")
            return preview_exit(args)
        # Pin even a vacant connector. The display can remain unchanged while
        # another installation is staged between review and confirmation.
        expected = previous_id or ""
        if owner and owner != expected:
            raise UsageError("Review the active installation again and supply its --previous-installation-id")
        if method == "firmware":
            result = persist.install_firmware_edid(
                connector, candidate, confirm=True, expected_original=actual, install_grace=grace,
                bootloader=loader, initramfs=image, expected_previous_installation_id=expected,
            )
        elif method == "systemd":
            result = persist.install_systemd_override(
                connector, candidate, confirm=True, expected_original=actual, install_grace=grace,
                expected_previous_installation_id=expected,
            )
        elif method == "udev":
            result = persist.install_udev_override(
                connector, candidate, confirm=True, expected_original=actual, install_grace=grace, oneshot=oneshot,
                expected_previous_installation_id=expected,
            )
        else:
            raise ValueError(f"Unknown selected method: {method}")

    return _print_installation(
        connector, result, None if rehearse else source, grace=grace, oneshot=oneshot,
        encoding=getattr(args, "input_format", "auto"),
    )


def _group_owners(entries: list[list[str]]) -> dict[str, str]:
    owners: dict[str, str] = {}
    for connector, identifier in entries:
        validate_connector(connector)
        if not _INSTALLATION_ID.fullmatch(identifier):
            raise UsageError("Supply the 32-digit hexadecimal installation ID shown by persist-status")
        if connector in owners or identifier in owners.values():
            raise UsageError("Each connector and installation ID must be distinct")
        owners[connector] = identifier
    return owners


def _group_review_key(args: argparse.Namespace, operation: str) -> str | None:
    key = args.review_sha256
    if preview(args):
        if key is not None:
            raise UsageError("Use --review-sha256 only with --confirm after the group dry run")
        return None
    if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key):
        raise UsageError("Supply the --review-sha256 from the group dry run")
    system.require_root(operation)
    return key


@command
def cmd_persist_group(args: argparse.Namespace) -> int:
    """Stage one reviewed set for the next boot without requesting live activation."""
    key = _group_review_key(args, "persist-group")
    previous_ids = _group_owners(args.replace or [])
    if previous_ids.keys() - {target[0] for target in args.display}:
        raise UsageError("Each --replace connector must also appear in --display")
    removed = _group_owners(args.remove or [])
    if removed:
        if set(removed.values()).intersection(previous_ids.values()):
            raise UsageError("Each replacement and removal needs a distinct installation ID")
        if key is None and not args.dry_run:
            raise UsageError("Use --dry-run to review the installations and removals together")
        if key is not None:
            system.require_root("unpersist-group")
    edits = reviewed_displays(args.display, replacements=previous_ids, removals=removed)
    removals = list(removed.items())
    options: dict[str, Any] = {"removals": removals} if removals else {}
    review = persist.preflight_group(edits, previous_ids=previous_ids, **options)
    if key is None:
        scope = "Reviewed systemd trials" if previous_ids else "First systemd installations only"
        if removals:
            scope = "Reviewed systemd trials and removals"
        _preview_line(f"{scope}. No files or displays will change during this preview.")
        for edit in edits:
            assert edit.original is not None
            _preview_line(f"{edit.connector}  {digest(edit.original)} -> {digest(edit.candidate)}")
            if edit.connector in previous_ids:
                _preview_line(f"  Replaces installation {previous_ids[edit.connector]}.")
            elif previous_ids or removals:
                _preview_line("  First installation.")
            for path in persist.planned_paths(edit.connector, "systemd", grace=True):
                _preview_line(f"  {path}")
        _preview_line("Enable the writer and recovery services together. No immediate display change.")
        if removals:
            _preview_line("On the trial boot, verify and confirm each new or replaced installation separately.")
        else:
            _preview_line("On the trial boot, verify and confirm each display separately.")
        if previous_ids:
            _preview_line("For unconfirmed replacements, recovery tries to restore the prior installation.")
            if len(previous_ids) < len(edits):
                _preview_line("Recovery also tries to remove any unconfirmed first installations.")
        else:
            _preview_line("On a later boot the service attempts to remove each unconfirmed installation.")
        if removals:
            _preview_removals(removals)
            _preview_line("Removing an installation ends its trial. It will not return if a new trial expires.")
        _preview_line(f"After reviewing every display, replace --dry-run with --review-sha256 {review} --confirm")
        return preview_exit(args)
    if key != review:
        raise UsageError("The reviewed group no longer matches. Repeat the dry run and check every display.")
    results = persist.install_group(edits, confirm=True, previous_ids=previous_ids, review_sha256=review, **options)
    for (name, _, candidate), result in zip(args.display, results, strict=True):
        _print_installation(name, result, Path(candidate).absolute(), grace=True)
    if removals:
        _print_removals(removals)
    return EX_OK


def _print_installation(
    connector: str, result: persist.InstallResult, source: Path | None, *,
    grace: bool, oneshot: bool = False, encoding: str = "auto",
) -> int:
    rehearse = source is None
    if not result.success or not result.installation_id:
        raise PersistError("Installation was not verified. " + " ".join(result.errors))
    identifier = result.installation_id
    print(f"Installed {result.method} for {connector}. Installation ID: {identifier}")
    print(f"Configuration: {result.activation}")
    for path in result.paths:
        print(f"  {path}")
    if result.backup_path:
        print(f"Backup: {result.backup_path}")
    cli = admin_cli()
    suffix = f"--installation-id {identifier}"
    print(f"To remove: sudo {cli} unpersist {connector} {suffix} --confirm")
    if rehearse:
        print("Recovery rehearsal armed. No EDID was installed.")
    elif oneshot:
        if not result.apply_verified:
            raise PersistError("Current-boot application was not verified. Check persist-status before continuing.")
        print("One-shot EDID verified on this boot. Reboot without confirming to end the trial.")
    else:
        print("Configuration saved. Reboot to test the active EDID.")
    if source is not None:
        option = "" if encoding == "auto" else f" --input-format {encoding}"
        print(f"To verify: sudo {cli} verify {connector} {shlex.quote(str(source))} {suffix}{option}")
    if grace:
        print("Confirm on the first test boot. Otherwise the service attempts recovery on the next boot.")
        print("If recovery fails, check persist-status before using the removal command above.")
    if grace or oneshot:
        print(f"After checking the picture: sudo {cli} confirm {connector} {suffix} --confirm")
    return EX_OK


@command
def cmd_confirm(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    if preview(args):
        return preview_exit(args)
    identifier = _installation_id(args)
    system.require_root("confirm")
    oneshot = persist.is_oneshot_install_pending(args.connector)
    keep = persist.confirm_oneshot if oneshot else persist.confirm_grace
    if not keep(args.connector, confirm=True, expected_installation_id=identifier):
        raise PersistError(f"No pending trial for {args.connector}")
    print(f"Confirmed {args.connector} installation {identifier}.")
    return EX_OK


def _preview_removals(installations: list[tuple[str, str]]) -> None:
    _preview_line("Remove the following systemd overrides and any pending recovery services.")
    for connector, identifier in installations:
        _preview_line(f"{connector}  {identifier}")
    _preview_line("Existing backups stay untouched. The active EDIDs will not change until reboot.")


def _print_removals(installations: list[tuple[str, str]]) -> None:
    for connector, identifier in installations:
        print(f"Removed systemd installation {identifier} for {connector}.")
    print("Existing backups are unchanged. Reboot to refresh the active EDIDs.")


@command
def cmd_unpersist_group(args: argparse.Namespace) -> int:
    """Review removal by recorded identity, even if the displays are disconnected."""
    key = _group_review_key(args, "unpersist-group")
    if key is None and not args.dry_run:
        raise UsageError("Use --dry-run to review the installations before removing them")
    if not 2 <= len(args.installation) <= 16:
        raise UsageError("Use --installation once for each of 2 to 16 displays")
    installations = list(_group_owners(args.installation).items())
    if key is None:
        review = persist.preflight_removal(installations)
        _preview_removals(installations)
        _preview_line(f"After reviewing every installation, replace --dry-run with --review-sha256 {review} --confirm")
        return EX_OK
    persist.remove_group(installations, confirm=True, review_sha256=key)
    _print_removals(installations)
    return EX_OK


@command
def cmd_unpersist(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    dry = preview(args)
    if not dry:
        system.require_root("unpersist")
    identifier = _installation_id(args)
    method = persist.installed_method(connector)
    if method is None:
        raise PersistError(f"No recorded installation for {connector}. No changes made.")
    if args.method not in ("auto", method):
        raise UsageError(f"The recorded method is {method}, not {args.method}")
    if dry:
        status = persist.get_persistence_status(connector)
        if status["installation_id"] != identifier:
            raise UsageError("Installation changed. Refresh persist-status.")
        _preview_line(f"Remove {method} installation {identifier} and its recovery files for {connector}.")
        return preview_exit(args)
    removers: dict[str, Callable[..., bool]] = {
        "firmware": persist.remove_firmware_edid,
        "systemd": persist.remove_systemd_override,
        "udev": persist.remove_udev_override,
    }
    if not removers[method](connector, confirm=True, expected_installation_id=identifier):
        raise PersistError("Removal was not verified. Refresh persist-status.")
    print(f"Removed the {method} configuration for {connector}. Reboot to refresh the active EDID.")
    return EX_OK


@command
def cmd_grace_revert(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    identifier = _installation_id(args)
    result = persist.run_grace_revert(
        args.connector, installation_id=identifier, rehearse=getattr(args, "rehearse", False),
        state_dir=getattr(args, "state_dir", None) or persist.GRACE_STATE_DIR,
        service_dir=getattr(args, "service_dir", None),
        rehearsal_marker_dir=getattr(args, "rehearsal_marker_dir", None),
        firmware_dir=getattr(args, "firmware_dir", None),
        edid_dir=getattr(args, "edid_dir", None),
        rules_dir=getattr(args, "rules_dir", None),
    )
    print(f"{args.connector}: {result}")
    return EX_OK


@command
def cmd_retry_service_reload(args: argparse.Namespace) -> int:
    connector, identifier = args.connector, args.recovery_id
    validate_connector(connector)
    if not re.fullmatch("[0-9a-f]{64}", identifier):
        raise UsageError("Use the service reload ID from persist-status")
    if preview(args):
        if persist.service_reload_id(connector) != identifier:
            raise UsageError("No matching service reload is pending. Refresh persist-status.")
        _preview_line(f"Reload systemd unit definitions after restoring the previous files for {connector}.")
        _preview_line("Verify the previous service state before clearing this recovery record.")
        return preview_exit(args)
    persist.retry_service_reload(connector, expected_recovery_id=identifier, confirm=True)
    print(f"Reloaded systemd units and verified recovery for {connector}.")
    return EX_OK


@command
def cmd_verify(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    identifier = _installation_id(args)
    expected = load_edid(args.expected, getattr(args, "input_format", "auto"))
    status = persist.get_persistence_status(connector)
    issues = list(status["issues"])
    if status["installation_id"] != identifier:
        issues.append("Installation ID does not match")
    if status["persisted_hex"] != expected.hex():
        issues.append("Stored EDID does not match the expected file")
    if status["effective_hex"] != expected.hex():
        issues.append("Active EDID does not match the expected file")
    if not status["apply_verified"]:
        issues.append("Application on this boot was not verified")
    if json_requested(args):
        emit({
            "connector": connector, "installation_id": status["installation_id"],
            "expected_sha256": digest(expected), "ok": not issues, "issues": issues,
        })
    elif issues:
        for issue in issues:
            logger.error("%s", issue)
    else:
        print(f"Verified {len(expected)} bytes of active and stored EDID for {connector} installation {identifier}.")
    return EX_GENERIC if issues else EX_OK


def _public_status(connector: str) -> dict[str, Any]:
    entry = dict(persist.get_persistence_status(connector))
    for key in ("persisted", "effective", "loaded"):
        value = entry.pop(f"{key}_hex", None)
        entry[f"{key}_sha256"] = digest(bytes.fromhex(value)) if value else None
    entry["connector"] = connector
    entry["recommended_method"] = None
    entry["recommendation_error"] = None
    if not entry["effective_sha256"]:
        entry["recommendation_error"] = "No current EDID is available on this connector."
    elif not entry.get("installed_method") and entry.get("issues"):
        entry["recommendation_error"] = (
            "Run persist-status as administrator to check for an existing installation."
            if entry.get("state_label") == "access_limited" else
            "Resolve the reported issues before choosing an installation method."
        )
    else:
        try:
            entry["recommended_method"] = persist.preflight_install(connector)[0]
        except (OSError, PersistError, ValueError, subprocess.SubprocessError) as error:
            entry["recommendation_error"] = str(error)
    return entry


@command
def cmd_persist_status(args: argparse.Namespace) -> int:
    connector = getattr(args, "connector", None)
    discovery_error = None
    if connector is not None:
        validate_connector(connector)
        connectors = [connector]
    else:
        connectors = system.list_drm_connectors()
        try:
            connectors = sorted(set(connectors).union(persist.list_installations()))
        except (OSError, PersistError):
            discovery_error = "Cannot list saved installations. Check record access with an administrator."
    entries = [_public_status(name) for name in connectors]
    if json_requested(args):
        # Keep the original top-level fields for a single target. A global
        # recommendation would conflate connectors with different capabilities.
        single = entries[0] if len(entries) == 1 else {}
        emit({
            "connectors": entries, "recommended_method": single.get("recommended_method"),
            "recommendation_error": single.get("recommendation_error"),
            "discovery_error": discovery_error,
            "desktop_environment": entries[0].get("desktop_environment") if entries else None,
        })
    elif not entries:
        if not discovery_error:
            print("No connectors found.")
    else:
        for entry in entries:
            print(f"{entry['connector']}:")
            for key, value in entry.items():
                if key in ("connector", "issues", "recommended_method", "recommendation_error"):
                    continue
                label = key.replace("_", " ").capitalize()
                print(f"  {label}: {'unknown' if value is None else value}")
            for issue in entry["issues"]:
                print(f"  Warning: {issue}")
            print(f"  Suggested method for new installations: {entry['recommended_method'] or 'unavailable'}")
            if entry["recommendation_error"]:
                print(f"  {entry['recommendation_error']}")
    if discovery_error:
        if not json_requested(args):
            logger.error("%s", discovery_error)
        return EX_GENERIC
    return EX_OK
