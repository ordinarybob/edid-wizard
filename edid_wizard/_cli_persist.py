"""Connector-bound Linux persistence, verification and recovery commands."""

from __future__ import annotations

import argparse
import inspect
import re
import shlex
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from . import persist, system
from ._cli_common import (
    EX_GENERIC,
    EX_OK,
    UsageError,
    command,
    confirm_interactive,
    emit,
    is_interactive_tty,
    json_requested,
    logger,
    preview_exit,
    read_drm_edid,
    review_hint,
    review_request,
)
from ._cli_linux import reviewed_displays
from ._errors import PersistError
from ._naming import validate_connector
from .interchange import load_edid
from .persist._paths import Paths
from .persist._state import admin_cli, digest, validate_delivery

_INSTALLATION_ID = re.compile("[0-9a-f]{32}")

_BOOTLOADER_LABELS: dict[str, str] = {
    "RpmOstreeBootBackend": "rpm-ostree",
    "GrubbyBackend": "grubby",
    "UkiBootBackend": "UKI (systemd-boot)",
    "SystemdBootBackend": "systemd-boot",
    "LimineBackend": "Limine",
    "RefindBackend": "rEFInd",
    "UpdateGrubBackend": "GRUB (update-grub)",
    "GrubMkconfigBackend": "GRUB (grub-mkconfig)",
}
_INITRAMFS_LABELS: dict[str, str] = {
    "RpmOstreeInitramfsBackend": "rpm-ostree",
    "UkiInitramfsBackend": "UKI builder",
    "DracutBackend": "dracut",
    "UpdateInitramfsBackend": "initramfs-tools (update-initramfs)",
    "MkinitcpioBackend": "mkinitcpio",
    "BoosterBackend": "booster",
}
_STATE_LABELS: dict[str, str] = {
    "none": "No saved installation",
    "loaded_only": "Display copy loaded (no saved installation)",
    "active_matches_persisted": "Active (matches saved installation)",
    "persisted_pending_reboot": "Saved (pending next reboot)",
    "persisted_drifted_from_loaded": "Saved installation differs from loaded copy",
    "access_limited": "Access limited (run as administrator to verify)",
    "mismatch_needs_investigation": "Needs attention (verification issues found)",
    "oneshot_consumed": "One-shot trial already used (remove before retrying)",
}
_ACTIVATION_LABELS: dict[str, str] = {
    "enabled": "enabled for next boot",
    "rules_loaded": "udev rule loaded",
    "image_verified": "boot image verified",
    "applied": "applied on this boot",
    "confirmed": "confirmed",
    "incomplete": "incomplete",
}
_HOST_KIND_LABELS: dict[str, str] = {
    "standard": "standard writable Linux",
    "rpm-ostree": "rpm-ostree immutable Linux",
    "steamos": "SteamOS (read-only A/B root)",
    "immutable-other": "read-only immutable Linux",
}


def _backend_label(backend: object, labels: dict[str, str], fallback: str) -> str:
    if backend is None:
        return fallback
    name = type(backend).__name__
    return labels.get(name, name.removesuffix("Backend") or fallback)


def _installation_id(args: argparse.Namespace) -> str:
    value = getattr(args, "installation_id", None)
    if not isinstance(value, str) or not _INSTALLATION_ID.fullmatch(value):
        raise UsageError("Supply the 32-digit hexadecimal --installation-id shown by persist-status")
    return value


def _read_owner_record(connector: str) -> Any:
    from .persist import _state

    try:
        return _state.read_installation(connector, state_dir=Paths().state)
    except (OSError, PersistError):
        return None


def _read_owner_id(connector: str) -> str | None:
    record = _read_owner_record(connector)
    return record.installation_id if record is not None else None


def _record_human_label(connector: str) -> str:
    record = _read_owner_record(connector)
    return record.human_label() if record is not None else ""


def _record_backup_path(connector: str) -> str | None:
    record = _read_owner_record(connector)
    if record is None or record.rehearsal:
        return None
    return str(record.backup)


def _resolve_installation_id(args: argparse.Namespace, connector: str) -> str:
    value = getattr(args, "installation_id", None)
    if value is not None:
        if not isinstance(value, str) or not _INSTALLATION_ID.fullmatch(value):
            raise UsageError("Supply the 32-digit hexadecimal --installation-id shown by persist-status")
        return value
    if is_interactive_tty(args):
        owner = _read_owner_id(connector)
        if owner is not None:
            return owner
        raise PersistError(f"No recorded installation found for {connector}.")
    raise UsageError("Supply the 32-digit hexadecimal --installation-id shown by persist-status")


def _resolve_reload_id(args: argparse.Namespace, connector: str) -> str:
    identifier = getattr(args, "recovery_id", None)
    if identifier is not None:
        if not isinstance(identifier, str) or not re.fullmatch("[0-9a-f]{64}", identifier):
            raise UsageError("Use the service reload ID from persist-status")
        return identifier
    if is_interactive_tty(args):
        pending_id = persist.service_reload_id(connector)
        if pending_id is not None:
            return pending_id
        raise PersistError(f"No pending service reload found for {connector}.")
    raise UsageError("Use the service reload ID from persist-status")


def _action_review(args: argparse.Namespace, *, required: bool = False) -> tuple[bool, str | None, bool]:
    """Resolve (--dry-run, --confirm, --review-sha256) with interactive TTY support."""
    explicit_dry = bool(getattr(args, "dry_run", False))
    explicit_confirm = bool(getattr(args, "confirm", False))
    if explicit_dry and explicit_confirm:
        raise UsageError("--dry-run and --confirm are mutually exclusive")
    if not explicit_dry and not explicit_confirm and is_interactive_tty(args):
        if getattr(args, "review_sha256", None) is not None:
            raise UsageError("Use --review-sha256 only with --confirm after a dry run")
        return False, None, True
    dry, key = review_request(args, required=required, interactive_allowed=True)
    interactive_confirm = required and not dry and key is None and is_interactive_tty(args)
    return dry, key, interactive_confirm


def _preview_line(text: str) -> None:
    for line in text.splitlines():
        print(line)


def _preflight_install(connector: str, method: str, *, grace: bool = False) -> tuple[str, Any, Any, bool]:
    pf_params = inspect.signature(persist.preflight_install).parameters
    if "grace" in pf_params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in pf_params.values()):
        return persist.preflight_install(connector, method, grace=grace)
    return persist.preflight_install(connector, method)


def _flags(method: str, grace: bool, oneshot: bool, rehearse: bool, dry_run: bool) -> None:
    del dry_run
    violations = []
    if oneshot and grace:
        violations.append("--oneshot and --grace are mutually exclusive")
    if oneshot and rehearse:
        violations.append("--oneshot and --rehearse are mutually exclusive")
    if oneshot and method not in ("udev", "auto"):
        violations.append("--oneshot requires --method=udev")
    if rehearse and not grace:
        violations.append("--rehearse requires --grace")
    if violations:
        raise UsageError("\n".join(violations))


def _run_rehearse(
    args: argparse.Namespace, *, connector: str, method: str, dry: bool, interactive_confirm: bool,
) -> int:
    as_json = json_requested(args)
    resolved = "systemd" if method == "auto" else method
    if resolved == "udev" and not persist._paths.uses_systemd_udev():
        raise UsageError(
            "Next-boot recovery rehearsal requires systemd, which is not active on this host. "
            "Use --method systemd on systemd hosts."
        )
    roots = Paths()
    unit_name = roots.grace_files(connector)[-1].name
    if dry:
        if as_json:
            emit({
                "connector": connector,
                "method": resolved,
                "dry_run": True,
                "grace": True,
                "rehearsal": True,
                "installation_id": None,
                "backup_path": None,
                "human_label": "",
                "review_sha256": None,
                "unit_name": unit_name,
                "state_dir": roots.state,
            })
        else:
            _preview_line(f"Dry run for {connector}. Recovery rehearsal ({resolved}). No files will be written.")
            _preview_line(
                f"Would arm recovery unit {unit_name} (state dir {roots.state}) without installing EDID bytes."
            )
            _preview_line("Reboot once to exercise trial-boot detection, then confirm or let the next boot revert.")
        return preview_exit(args)
    system.require_root("rehearse-recovery")
    if interactive_confirm:
        summary = [
            f"Arm recovery rehearsal for {connector} (method: {resolved}).",
            f"Recovery unit: {unit_name} (state dir {roots.state}).",
            "No EDID bytes will be installed.",
        ]
        if not confirm_interactive(summary, action_label="arm recovery rehearsal"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    # Exercise the boot service alone, even on a system with no debugfs endpoint.
    result = persist.install_grace_rehearsal_unit(connector, confirm=True, method=resolved)
    _check_installations([connector], [result], rehearse=True)
    if as_json:
        emit({
            "connector": connector,
            "method": result.method,
            "dry_run": False,
            "grace": True,
            "rehearsal": True,
            "installation_id": result.installation_id,
            "activation": result.activation,
            "paths": [str(p) for p in result.paths],
            "backup_path": str(result.backup_path) if result.backup_path else None,
            "human_label": _record_human_label(connector),
            "review_sha256": None,
        })
        return EX_OK
    return _print_installation(connector, result, None, grace=True)


@command
def cmd_rehearse_recovery(args: argparse.Namespace) -> int:
    """Preview or arm a boot-time recovery rehearsal without installing EDID bytes."""
    connector = args.connector
    validate_connector(connector)
    dry, _, interactive_confirm = _action_review(args)
    method = getattr(args, "method", "auto")
    return _run_rehearse(args, connector=connector, method=method, dry=dry, interactive_confirm=interactive_confirm)


@command
def cmd_persist(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    dry, key, interactive_confirm = _action_review(args)
    as_json = json_requested(args)
    method = args.method
    raw_grace = getattr(args, "grace", None)
    explicit_grace = raw_grace is True
    oneshot = bool(getattr(args, "oneshot", False))
    no_grace = bool(getattr(args, "no_grace", False))
    allow_untested = bool(getattr(args, "allow_untested", False))
    allow_single = bool(getattr(args, "allow_single_display_unsupervised", False))
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    rehearse = bool(getattr(args, "rehearse", False))
    if no_grace and (explicit_grace or oneshot):
        raise UsageError("--no-grace cannot be combined with --grace or --oneshot")
    if no_grace and rehearse:
        raise UsageError("--no-grace cannot be combined with --rehearse")
    if (allow_untested or allow_single) and not no_grace:
        raise UsageError("--allow-untested and --allow-single-display-unsupervised require --no-grace")
    grace = True if rehearse and not no_grace and not oneshot else explicit_grace
    _flags(method, grace, oneshot, rehearse, dry)
    if rehearse and key is not None:
        raise UsageError("--review-sha256 cannot be combined with --rehearse")
    previous_id = getattr(args, "previous_installation_id", None)
    if previous_id is not None:
        if rehearse or oneshot:
            raise UsageError("Use --previous-installation-id only when replacing a saved installation")
        if not isinstance(previous_id, str) or not re.fullmatch("[0-9a-f]{32}", previous_id):
            raise UsageError("Supply the 32-digit hexadecimal --previous-installation-id shown by the dry run")
    if rehearse:
        if args.edid_file is not None:
            raise UsageError("Do not pass an EDID file with --rehearse; use rehearse-recovery <connector>.")
        return _run_rehearse(args, connector=connector, method=method, dry=dry, interactive_confirm=interactive_confirm)
    if args.edid_file is None:
        raise UsageError("Supply an EDID file (or use rehearse-recovery without an EDID).")
    if not dry and not interactive_confirm:
        system.require_root("persist")
    # Verification usually happens from a different directory after reboot.
    source = Path(args.edid_file).absolute()
    candidate = load_edid(source, getattr(args, "input_format", "auto"))
    actual = read_drm_edid(connector)
    owner = (
        validate_delivery(connector, actual, candidate, allow_experimental=True)
        if allow_experimental
        else validate_delivery(connector, actual, candidate)
    )
    method, loader, image, recovery = _preflight_install(connector, method, grace=explicit_grace)
    if not explicit_grace and not oneshot and not no_grace:
        if method == "udev" and not persist._paths.uses_systemd_udev():
            raise UsageError(
                "Next-boot trial recovery (--grace) requires systemd, which is not active on this host. "
                "Refusing to run an immediate live udev write without an explicit choice. "
                "Pass --oneshot for an immediate udev trial on this boot (no automatic countdown), "
                "or --no-grace to install permanently after confirming the edit live."
            )
        grace, oneshot = True, False
    elif grace and method == "udev" and not persist._paths.uses_systemd_udev():
        raise UsageError(
            "Next-boot trial recovery (--grace) requires systemd, which is not active on this host. "
            "Pass --oneshot for an immediate udev trial on this boot (no automatic countdown), "
            "or --no-grace to install permanently after confirming the edit live."
        )
    _flags(method, grace, oneshot, rehearse, dry)
    if not grace and not oneshot:
        persist.require_permanent_persist_safety(
            connector,
            actual,
            candidate,
            allow_untested=allow_untested,
            allow_single_display_unsupervised=allow_single,
            state_dir=Paths().state,
        )
    previous = previous_id
    exp_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    if dry:
        previous = persist.preflight_candidate(
            connector, candidate, method, grace=grace, oneshot=oneshot, expected_original=actual,
            bootloader=loader, initramfs=image, **exp_kw,
        )
        if owner and previous != owner:
            raise PersistError("The active installation changed. Read the connector again.")
        if previous_id is not None and (previous or "") != previous_id:
            raise UsageError(
                f"Expected previous installation {previous_id}, but found {previous or 'no installation'} "
                f"on {connector}. Run sudo {admin_cli()} persist-status {connector} to check ownership."
            )
    elif previous_id is None:
        disk_owner = owner or _read_owner_id(connector)
        if disk_owner:
            if key is not None:
                owner_plan = persist.installation_review(
                    connector, actual, candidate, previous=disk_owner, method=method, grace=grace, oneshot=oneshot,
                    loader=loader, image=image, recovery=recovery,
                )
                if key == owner_plan.sha256:
                    previous = disk_owner
                elif owner:
                    raise UsageError(
                        f"Active installation {owner} exists on {connector} and --previous-installation-id was "
                        f"omitted. Run sudo {admin_cli()} persist-status {connector} and supply "
                        f"--previous-installation-id {owner} with --confirm."
                    )
            elif interactive_confirm:
                previous = disk_owner
            elif owner:
                raise UsageError(
                    f"Active installation {owner} exists on {connector}. Supply --previous-installation-id {owner} "
                    f"with --confirm (or inspect sudo {admin_cli()} persist-status {connector})."
                )
    # An empty owner pins a first install. The installer verifies it under lock.
    expected = previous or ""
    if owner and owner != expected:
        raise UsageError(
            f"Active installation {owner} exists on {connector}. Supply --previous-installation-id {owner} "
            f"with --confirm (or inspect sudo {admin_cli()} persist-status {connector})."
        )
    active, proposed = digest(actual), digest(candidate)
    plan: Any = None
    plan_sha256: str | None = None
    if dry or key is not None or interactive_confirm:
        plan = persist.installation_review(
            connector, actual, candidate, previous=expected, method=method, grace=grace, oneshot=oneshot,
            loader=loader, image=image, recovery=recovery,
        )
        plan_sha256 = plan.sha256
        if key is not None and key != plan.sha256:
            details = [
                f"connector={connector}",
                f"method={method}",
                f"grace={grace}",
                f"oneshot={oneshot}",
                f"previous={expected or 'none'}",
                f"active_sha256={active[:12]}",
                f"proposed_sha256={proposed[:12]}",
            ]
            if method == "firmware":
                details.append(f"parameter={plan.parameter}")
                details.append(f"recovery={recovery}")
                details.append(f"boot_targets={list(plan.boot_targets)}")
            raise UsageError(
                "The reviewed EDIDs, boot targets or delivery options changed. Repeat the dry run. "
                f"Current plan: {', '.join(details)}."
            )
    if dry:
        if as_json:
            emit({
                "connector": connector,
                "method": method,
                "dry_run": True,
                "grace": grace,
                "oneshot": oneshot,
                "rehearsal": False,
                "previous_installation_id": previous,
                "installation_id": None,
                "backup_path": None,
                "human_label": _record_human_label(connector) if previous else "",
                "planned_paths": list(plan.paths),
                "parameter": plan.parameter,
                "boot_targets": list(plan.boot_targets),
                "recovery_entry": recovery,
                "active_sha256": active,
                "proposed_sha256": proposed,
                "review_sha256": plan.sha256,
            })
            return preview_exit(args)
        _preview_line(f"Dry run for {connector}. Method: {method}. No files will be written.")
        _preview_line(f"Active SHA-256: {active}")
        _preview_line(f"Proposed SHA-256: {proposed}")
        if previous:
            _preview_line(f"Replaces installation {previous}.")
            _preview_line(f"To replace it, include --previous-installation-id {previous} with --confirm.")
            if method == "udev" and persist.is_oneshot_install_pending(connector):
                _preview_line("Archive the confirmed one-shot rule and evidence. Install a regular udev rule.")
            if method != "firmware":
                _preview_line(
                    "If the prior override masks the saved EDID, the service may clear it to verify the original."
                )
        _preview_line("Installation will recheck ownership and save a backup. Planned paths:")
        for path in plan.paths:
            _preview_line(f"  {path}")
        if method == "firmware":
            loader_name = _backend_label(loader, _BOOTLOADER_LABELS, "not reported")
            image_name = _backend_label(image, _INITRAMFS_LABELS, "not reported")
            _preview_line(f"Bootloader: {loader_name}. Image builder: {image_name}.")
            for selection in plan.boot_targets:
                _preview_line(selection)
            _preview_line(f"Add {plan.parameter} and rebuild the boot image.")
            _preview_line(f"Recovery entry supported: {recovery}")
        elif method == "systemd":
            _preview_line("Reload systemd and enable the override service.")
        else:
            _preview_line("Reload udev rules.")
        if oneshot:
            _preview_line("With --confirm, persist starts a udev trial now and requires verified readback.")
            _preview_line("Only the separate confirm command on this boot keeps the rule for later boots.")
        if grace:
            roots = Paths()
            unit_name = roots.grace_files(connector)[-1].name
            deadline = getattr(persist, "GRACE_CONFIRM_DEADLINE_SECONDS", 300)
            _preview_line(
                f"Recovery service: {unit_name} (tracks install and trial boot state under {roots.state})."
            )
            _preview_line(
                f"On the next boot, confirm within {deadline}s after verifying the picture "
                "or automatic recovery will reboot back to the prior state."
            )
            _preview_line("Enable recovery on the next boot after an unconfirmed test boot.")
            if previous:
                _preview_line("Recovery will try to restore the prior installation and its writer.")
            if getattr(args, "verbose", False):
                _preview_line(persist.render_grace_unit(
                    connector, firmware_dir=roots.firmware, edid_dir=roots.overrides, rules_dir=roots.rules,
                ))
            else:
                _preview_line("Pass --verbose to inspect the full recovery systemd unit.")
        _preview_line(review_hint(plan.sha256))
        return preview_exit(args)
    if interactive_confirm:
        system.require_root("persist")
        summary = [
            f"Install {method} persistence on {connector} (grace={grace}, oneshot={oneshot}).",
            f"Active SHA-256:   {active}",
            f"Proposed SHA-256: {proposed}",
        ]
        if previous:
            label = _record_human_label(connector)
            summary.append(f"Replaces installation {previous}" + (f" ({label})" if label else ""))
        summary.extend(f"  {path}" for path in plan.paths)
        summary.append(f"Review SHA-256: {plan.sha256}")
        if not confirm_interactive(summary, action_label="install persistence"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    if method == "firmware":
        result = persist.install_firmware_edid(
            connector, candidate, confirm=True, expected_original=actual, install_grace=grace,
            bootloader=loader, initramfs=image, expected_previous_installation_id=expected,
            review_sha256=plan_sha256 if key is not None or interactive_confirm else None,
            **exp_kw,
        )
    elif method == "systemd":
        result = persist.install_systemd_override(
            connector, candidate, confirm=True, expected_original=actual, install_grace=grace,
            expected_previous_installation_id=expected, **exp_kw,
        )
    elif method == "udev":
        result = persist.install_udev_override(
            connector, candidate, confirm=True, expected_original=actual, install_grace=grace, oneshot=oneshot,
            expected_previous_installation_id=expected, **exp_kw,
        )
    else:
        raise ValueError(f"Unknown selected method: {method}")

    _check_installations([connector], [result], oneshot=oneshot, rehearse=False)
    if as_json:
        emit({
            "connector": connector,
            "method": result.method,
            "dry_run": False,
            "grace": grace,
            "oneshot": oneshot,
            "rehearsal": False,
            "installation_id": result.installation_id,
            "activation": result.activation,
            "apply_verified": result.apply_verified,
            "paths": [str(p) for p in result.paths],
            "backup_path": str(result.backup_path) if result.backup_path else None,
            "human_label": _record_human_label(connector),
            "review_sha256": plan_sha256,
        })
        return EX_OK
    return _print_installation(
        connector, result, source, grace=grace, oneshot=oneshot,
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


def _group_review_key(args: argparse.Namespace, operation: str) -> tuple[bool, str | None, bool]:
    dry, key, interactive_confirm = _action_review(args, required=True)
    if not dry and not interactive_confirm:
        system.require_root(operation)
    return dry, key, interactive_confirm


@command
def cmd_persist_group(args: argparse.Namespace) -> int:
    """Stage one reviewed set for the next boot without requesting live activation."""
    dry, key, interactive_confirm = _group_review_key(args, "persist-group")
    as_json = json_requested(args)
    previous_ids = _group_owners(args.replace or [])
    if previous_ids.keys() - {target[0] for target in args.display}:
        raise UsageError("Each --replace connector must also appear in --display")
    removed = _group_owners(args.remove or [])
    if removed:
        if set(removed.values()).intersection(previous_ids.values()):
            raise UsageError("Each replacement and removal needs a distinct installation ID")
        if dry and not args.dry_run:
            raise UsageError("Use --dry-run to review the installations and removals together")
        if not dry and not interactive_confirm:
            system.require_root("unpersist-group")
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    edits = (
        reviewed_displays(args.display, replacements=previous_ids, removals=removed, allow_experimental=True)
        if allow_experimental
        else reviewed_displays(args.display, replacements=previous_ids, removals=removed)
    )
    removals = list(removed.items())
    options: dict[str, Any] = {"removals": removals} if removals else {}
    if allow_experimental:
        options["allow_experimental"] = True
    review = persist.preflight_group(edits, previous_ids=previous_ids, **options)
    if dry:
        if as_json:
            emit({
                "dry_run": True,
                "review_sha256": review,
                "displays": [
                    {
                        "connector": edit.connector,
                        "active_sha256": digest(edit.original or b""),
                        "proposed_sha256": digest(edit.candidate),
                        "previous_installation_id": previous_ids.get(edit.connector),
                        "human_label": _record_human_label(edit.connector) if edit.connector in previous_ids else "",
                        "planned_paths": [str(p) for p in persist.planned_paths(edit.connector, "systemd", grace=True)],
                    }
                    for edit in edits
                ],
                "removals": [{"connector": c, "installation_id": i} for c, i in removals],
            })
            return preview_exit(args)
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
    if key is not None and key != review:
        parts = [
            f"{edit.connector}:{digest(edit.original or b'')[:12]}->{digest(edit.candidate)[:12]}"
            + (f" (replace {previous_ids[edit.connector]})" if edit.connector in previous_ids else "")
            for edit in edits
        ]
        if removals:
            parts.append("remove=" + ",".join(f"{c}:{i}" for c, i in removals))
        raise UsageError(
            "The reviewed group no longer matches. Repeat the dry run and check every display. "
            f"Current group state: {'; '.join(parts)}."
        )
    if interactive_confirm:
        system.require_root("persist-group")
        if removals:
            system.require_root("unpersist-group")
        summary = [
            "Stage reviewed systemd boot trials together (no immediate display change).",
            *[
                f"  {edit.connector}: {digest(edit.original or b'')[:12]} -> {digest(edit.candidate)[:12]}"
                + (f" (replace {previous_ids[edit.connector]})" if edit.connector in previous_ids else "")
                for edit in edits
            ],
            *[f"  remove {c}: {i}" for c, i in removals],
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="install display group"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    connectors = [edit.connector for edit in edits]
    try:
        results = persist.install_group(
            edits, confirm=True, previous_ids=previous_ids, review_sha256=review, **options,
        )
    except (ValueError, OSError, PersistError, subprocess.SubprocessError, OverflowError):
        # The command handler needs the original exception for the exit status and rollback warning.
        if removals and not as_json:
            logger.error("%s", _installation_recovery(connectors, removals))
        raise
    # A partial group response must not offer confirmation or removal for an earlier member.
    _check_installations(connectors, results, removals=removals)
    if as_json:
        emit({
            "dry_run": False,
            "review_sha256": review,
            "displays": [
                {
                    "connector": edit.connector,
                    "method": result.method,
                    "installation_id": result.installation_id,
                    "activation": result.activation,
                    "backup_path": str(result.backup_path) if result.backup_path else None,
                    "paths": [str(p) for p in result.paths],
                    "human_label": _record_human_label(edit.connector),
                }
                for edit, result in zip(edits, results, strict=True)
            ],
            "removals": [{"connector": c, "installation_id": i} for c, i in removals],
        })
        return EX_OK
    for display_item, result in zip(args.display, results, strict=True):
        name, candidate = display_item[0], display_item[-1]
        _print_installation(name, result, Path(candidate).absolute(), grace=True)
    if removals:
        _print_removals(removals)
    return EX_OK


def _installation_recovery(
    connectors: list[str], removals: list[tuple[str, str]] | None, *, listed: bool = False,
) -> str:
    details = [] if listed else [f"Requested installations on {', '.join(connectors)}."]
    for connector, identifier in removals or ():
        details.append(f"Check the requested removal of installation {identifier} on {connector}.")
    target = f" {connectors[0]}" if len(connectors) == 1 and not removals else ""
    details.append(f"Before continuing, run sudo {admin_cli()} persist-status{target}")
    return "\n".join(details)


def _check_installations(
    connectors: list[str], results: list[persist.InstallResult], *, oneshot: bool = False, rehearse: bool = False,
    removals: list[tuple[str, str]] | None = None,
) -> None:
    # Only edits return installation results. Recovery must cover every requested removal too.
    complete = len(results) == len(connectors)
    if not complete:
        problem = "Incomplete group response. Check every connector."
    elif any(not r.success or not _INSTALLATION_ID.fullmatch(r.installation_id or "") for r in results):
        problem = "Installation was not verified."
    elif oneshot and not results[0].apply_verified:
        problem = "Current-boot application was not verified."
    elif not rehearse and any(not r.backup_path for r in results):
        problem = "The installer did not report a recovery backup."
    else:
        return

    details = [problem]
    group = len(connectors) != 1 or bool(removals)
    for index, result in enumerate(results):
        # A short response cannot reliably associate a backup with a particular display.
        if complete and group:
            details.append(f"Display {connectors[index]}")
        details.extend(result.errors)
        if result.rolled_back:
            details.append("The installer reported a rollback.")
        if result.installation_id:
            details.append(f"Reported installation ID: {result.installation_id}")
        if result.backup_path:
            details.append(f"Backup: {result.backup_path}")
    details.append(_installation_recovery(connectors, removals, listed=complete))
    raise PersistError("\n".join(details))


def _print_installation(
    connector: str, result: persist.InstallResult, source: Path | None, *,
    grace: bool, oneshot: bool = False, encoding: str = "auto",
) -> int:
    rehearse = source is None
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
        print("One-shot EDID verified on this boot. There is no countdown.")
    else:
        print("Configuration saved. Reboot to test the active EDID.")
    if source is not None:
        option = "" if encoding == "auto" else f" --input-format {encoding}"
        print(f"To verify: sudo {cli} verify {connector} {shlex.quote(str(source))} {suffix}{option}")
    if grace:
        print("Confirm on the first test boot. Otherwise the service attempts recovery on the next boot.")
        print("If recovery fails, check persist-status before using the removal command above.")
    if grace or oneshot:
        if oneshot:
            print("For this boot only, reboot without confirming. Then remove the used trial with unpersist.")
            print("To keep the udev rule for later display events and boots, run confirm before rebooting.")
        print(f"After checking the picture: sudo {cli} confirm {connector} {suffix} --confirm")
    return EX_OK


@command
def cmd_confirm(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    as_json = json_requested(args)
    explicit_confirm = bool(getattr(args, "confirm", False))
    interactive_confirm = not explicit_confirm and not getattr(args, "dry_run", False) and is_interactive_tty(args)
    if not explicit_confirm and not interactive_confirm:
        return preview_exit(args)
    identifier = _resolve_installation_id(args, args.connector)
    system.require_root("confirm")
    oneshot = persist.is_oneshot_install_pending(args.connector)
    label = _record_human_label(args.connector)
    backup_path = _record_backup_path(args.connector)
    if interactive_confirm:
        summary = [
            f"Confirm {'one-shot udev' if oneshot else 'trial boot'} installation on {args.connector}.",
            f"Installation: {label}" if label else f"Installation ID: {identifier}",
            f"Installation ID: {identifier}",
        ]
        if not confirm_interactive(summary, action_label="confirm installation"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    if not oneshot:
        existing = _read_owner_record(args.connector)
        if (
            existing is not None
            and not existing.grace
            and not existing.oneshot
            and existing.method == "udev"
            and existing.activation == "confirmed"
            and existing.boot == ""
            and existing.installation_id == identifier
        ):
            existing.verify_active()
            existing.check_writer()
            if as_json:
                emit({
                    "connector": args.connector,
                    "installation_id": existing.installation_id,
                    "oneshot": False,
                    "confirmed": True,
                    "dry_run": False,
                    "backup_path": backup_path,
                    "human_label": existing.human_label(),
                    "review_sha256": None,
                })
                return EX_OK
            print(f"Confirmed {args.connector} installation {existing.installation_id}.")
            print("The udev rule is confirmed and can apply the override again on later display events and boots.")
            return EX_OK
    keep = persist.confirm_oneshot if oneshot else persist.confirm_grace
    if not keep(args.connector, confirm=True, expected_installation_id=identifier):
        raise PersistError(f"No pending trial for {args.connector}")
    if as_json:
        emit({
            "connector": args.connector,
            "installation_id": identifier,
            "oneshot": oneshot,
            "confirmed": True,
            "dry_run": False,
            "backup_path": backup_path,
            "human_label": label or _record_human_label(args.connector),
            "review_sha256": None,
        })
        return EX_OK
    print(f"Confirmed {args.connector} installation {identifier}.")
    if oneshot:
        print("The udev rule can now apply the override again on later display events and boots.")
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
def cmd_reset_all(args: argparse.Namespace) -> int:
    """Reset saved installations, including unplugged displays, without changing live EDIDs."""
    dry, key, interactive_confirm = _action_review(args)
    if dry and getattr(args, "dry_run", False):
        report = persist.preflight_reset_all()
    elif not dry and key is not None:
        report = persist.reset_all(confirm=True, review_sha256=key)
    elif interactive_confirm:
        system.require_root("reset-all")
        report = persist.preflight_reset_all()
        if not report.installations and report.ok:
            print("No saved EDID Wizard installations. Nothing to remove.")
            return EX_OK
        if not report.review_sha256:
            if report.issue:
                print(report.issue)
            print("Resolve the blocked entries and repeat. No changes made.")
            return EX_GENERIC
        summary = [
            "Remove the following saved installations (backups and live EDIDs are left in place):",
            *[
                f"  {item.connector}  {item.method}  {item.mode}  {item.installation_id}".rstrip()
                for item in report.installations
            ],
            f"Review SHA-256: {report.review_sha256}",
        ]
        if not confirm_interactive(summary, action_label="reset all installations"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
        report = persist.reset_all(confirm=True, review_sha256=report.review_sha256)
    else:
        raise UsageError("Use reset-all --dry-run, then supply --review-sha256 DIGEST --confirm")
    removed = sum(item.outcome == "removed" for item in report.installations)
    if json_requested(args):
        emit({**asdict(report), "ok": report.ok, "dry_run": dry, "removed": removed})
    else:
        for item in report.installations:
            print(f"{item.connector}  {item.outcome}  {item.method}  {item.mode}  {item.installation_id}".rstrip())
            if item.kernel_parameter:
                print(f"  Firmware mapping {item.kernel_parameter}")
            for target in item.boot_targets:
                print(f"  {target}")
            for path in item.backups:
                print(f"  Keep backup {path}")
            if item.issue:
                print(f"  {item.issue}")
                print(f"  Check sudo {admin_cli()} persist-status {item.connector}")
            if item.recovery_record and item.recovery_record not in item.issue:
                print(f"  Recovery record {item.recovery_record}")
        if report.issue:
            print(report.issue)
        if not report.installations and report.ok:
            print("No saved EDID Wizard installations. Nothing to remove.")
        elif dry:
            print("Each installation is removed separately. Backups and live EDIDs are left in place.")
            if report.review_sha256:
                print(f"To proceed, replace --dry-run with --review-sha256 {report.review_sha256} --confirm")
            else:
                print("Resolve the blocked entries and repeat the dry run. No changes made.")
        elif removed:
            print(f"Removed {removed} installation(s). Existing backups and live EDIDs were left in place.")
        if not dry and not report.ok:
            print("Reset incomplete. Check the remaining installations before rebooting.")
        elif removed:
            print("Reboot and check each display.")
    return EX_OK if report.ok else EX_GENERIC


@command
def cmd_unpersist_group(args: argparse.Namespace) -> int:
    """Review removal by recorded identity, even if the displays are disconnected."""
    dry, key, interactive_confirm = _group_review_key(args, "unpersist-group")
    as_json = json_requested(args)
    if not 2 <= len(args.installation) <= 16:
        raise UsageError("Use --installation once for each of 2 to 16 displays")
    installations = list(_group_owners(args.installation).items())
    labels = {c: _record_human_label(c) for c, _ in installations}
    review = persist.preflight_removal(installations)
    if dry:
        if as_json:
            emit({
                "dry_run": True,
                "review_sha256": review,
                "installations": [
                    {"connector": c, "installation_id": i, "human_label": labels[c]}
                    for c, i in installations
                ],
            })
            return EX_OK
        _preview_removals(installations)
        _preview_line(f"After reviewing every installation, replace --dry-run with --review-sha256 {review} --confirm")
        return EX_OK
    if key is not None and key != review:
        parts = [f"{c}:{i}" for c, i in installations]
        raise UsageError(
            "The reviewed removal group no longer matches (connector order, installation IDs, "
            "owned files, or service states changed). Repeat the dry run. "
            f"Current installations: {', '.join(parts)}."
        )
    if interactive_confirm:
        system.require_root("unpersist-group")
        summary = [
            "Remove the following systemd overrides and any pending recovery services:",
            *[
                f"  {c}  {i}" + (f" ({labels[c]})" if labels[c] else "")
                for c, i in installations
            ],
            "Existing backups stay untouched. Active EDIDs will not change until reboot.",
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="remove display group"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    persist.remove_group(installations, confirm=True, review_sha256=review)
    if as_json:
        emit({
            "dry_run": False,
            "removed": True,
            "review_sha256": review,
            "installations": [
                {"connector": c, "installation_id": i, "human_label": labels[c]}
                for c, i in installations
            ],
        })
        return EX_OK
    _print_removals(installations)
    return EX_OK


@command
def cmd_unpersist(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    as_json = json_requested(args)
    dry, _, interactive_confirm = _action_review(args)
    if not dry and not interactive_confirm:
        system.require_root("unpersist")
    identifier = _resolve_installation_id(args, connector)
    method = persist.installed_method(connector)
    if method is None:
        raise PersistError(f"No recorded installation for {connector}. No changes made.")
    if args.method not in ("auto", method):
        raise UsageError(f"The recorded method is {method}, not {args.method}")
    label = _record_human_label(connector)
    backup_path = _record_backup_path(connector)
    if dry:
        status = persist.get_persistence_status(connector)
        if status["installation_id"] != identifier:
            raise UsageError("Installation changed. Refresh persist-status.")
        if as_json:
            emit({
                "connector": connector,
                "method": method,
                "installation_id": identifier,
                "backup_path": status.get("backup_path") or backup_path,
                "human_label": status.get("human_label") or label,
                "review_sha256": None,
                "dry_run": True,
            })
            return preview_exit(args)
        _preview_line(f"Remove {method} installation {identifier} and its recovery files for {connector}.")
        return preview_exit(args)
    if interactive_confirm:
        system.require_root("unpersist")
        summary = [
            f"Remove {method} installation on {connector} and its recovery files.",
            f"Installation: {label}" if label else f"Installation ID: {identifier}",
            f"Installation ID: {identifier}",
        ]
        if not confirm_interactive(summary, action_label="remove installation"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    removers: dict[str, Callable[..., bool]] = {
        "firmware": persist.remove_firmware_edid,
        "systemd": persist.remove_systemd_override,
        "udev": persist.remove_udev_override,
    }
    if not removers[method](connector, confirm=True, expected_installation_id=identifier):
        raise PersistError("Removal was not verified. Refresh persist-status.")
    if as_json:
        emit({
            "connector": connector,
            "method": method,
            "installation_id": identifier,
            "backup_path": backup_path,
            "human_label": label,
            "review_sha256": None,
            "dry_run": False,
            "removed": True,
        })
        return EX_OK
    print(f"Removed the {method} configuration for {connector}. Reboot to refresh the active EDID.")
    return EX_OK


@command
def cmd_grace_revert(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    identifier = _installation_id(args)
    emergency = bool(getattr(args, "emergency_fallback", False))
    result = persist.run_grace_revert(
        args.connector, installation_id=identifier, rehearse=getattr(args, "rehearse", False),
        state_dir=getattr(args, "state_dir", None) or persist.GRACE_STATE_DIR,
        service_dir=getattr(args, "service_dir", None),
        rehearsal_marker_dir=getattr(args, "rehearsal_marker_dir", None),
        firmware_dir=getattr(args, "firmware_dir", None),
        edid_dir=getattr(args, "edid_dir", None),
        rules_dir=getattr(args, "rules_dir", None),
        emergency_fallback=emergency,
    )
    print(f"{args.connector}: {result}")
    return EX_OK


@command
def cmd_grace_deadline(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    identifier = _installation_id(args)
    result = persist.run_grace_deadline(
        args.connector,
        installation_id=identifier,
        state_dir=getattr(args, "state_dir", None) or persist.GRACE_STATE_DIR,
    )
    print(f"{args.connector}: {result}")
    return EX_OK


@command
def cmd_retry_service_reload(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    as_json = json_requested(args)
    dry, _, interactive_confirm = _action_review(args)
    identifier = _resolve_reload_id(args, connector)
    label = _record_human_label(connector)
    backup_path = _record_backup_path(connector)
    if dry:
        if persist.service_reload_id(connector) != identifier:
            raise UsageError("No matching service reload is pending. Refresh persist-status.")
        if as_json:
            emit({
                "connector": connector,
                "recovery_id": identifier,
                "human_label": label,
                "backup_path": backup_path,
                "review_sha256": None,
                "dry_run": True,
            })
            return preview_exit(args)
        _preview_line(f"Reload systemd unit definitions after restoring the previous files for {connector}.")
        _preview_line("Verify the previous service state before clearing this recovery record.")
        return preview_exit(args)
    if interactive_confirm:
        if persist.service_reload_id(connector) != identifier:
            raise UsageError("No matching service reload is pending. Refresh persist-status.")
        summary = [
            f"Reload systemd unit definitions for {connector}.",
            f"Service reload ID: {identifier}",
        ]
        if label:
            summary.append(f"Installation: {label}")
        if not confirm_interactive(summary, action_label="retry service reload"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    persist.retry_service_reload(connector, expected_recovery_id=identifier, confirm=True)
    if as_json:
        emit({
            "connector": connector,
            "recovery_id": identifier,
            "reloaded": True,
            "human_label": label,
            "backup_path": backup_path,
            "review_sha256": None,
            "dry_run": False,
        })
        return EX_OK
    print(f"Reloaded systemd units and verified recovery for {connector}.")
    return EX_OK


_CONSUMED_ONESHOT = (
    "This one-shot trial has already run and cannot apply again. "
    "Remove the installation with unpersist before starting a new trial."
)


@command
def cmd_verify(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    identifier = _resolve_installation_id(args, connector)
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
        consumed = status.get("state_label") == "oneshot_consumed"
        issues.append(_CONSUMED_ONESHOT if consumed else "Application on this boot was not verified")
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
    if entry.get("state_label") == "oneshot_consumed":
        entry["recommendation_error"] = _CONSUMED_ONESHOT
    elif not entry["effective_sha256"]:
        entry["recommendation_error"] = "No current EDID is available on this connector."
    elif not entry.get("installed_method") and entry.get("issues"):
        entry["recommendation_error"] = (
            "Run persist-status as administrator to check for an existing installation."
            if entry.get("state_label") == "access_limited" else
            "Resolve the reported issues before choosing an installation method."
        )
    else:
        try:
            pf_params = inspect.signature(persist.preflight_install).parameters
            if "prefer_existing" in pf_params or any(
                p.kind is inspect.Parameter.VAR_KEYWORD for p in pf_params.values()
            ):
                entry["recommended_method"] = persist.preflight_install(connector, prefer_existing=False)[0]
            else:
                entry["recommended_method"] = persist.preflight_install(connector)[0]
        except (OSError, PersistError, ValueError, subprocess.SubprocessError) as error:
            entry["recommendation_error"] = str(error)
    return entry


def _short_sha256(value: Any) -> str:
    if isinstance(value, str) and len(value) >= 12:
        return value[:12]
    return str(value) if value else "not reported"


def _yes_no_not_checked(value: Any) -> str:
    if value is True:
        return "yes"
    if value is False:
        return "no"
    return "not checked"


def _format_host_environment(value: Any) -> str:
    if value is None:
        return "not checked"
    if not isinstance(value, dict):
        return str(value)
    kind = value.get("kind")
    label = _HOST_KIND_LABELS.get(kind, "not reported") if isinstance(kind, str) else "not reported"
    parts = [label]
    fw_supported = value.get("firmware_supported")
    if fw_supported is True:
        parts.append("firmware persistence supported")
    elif fw_supported is False:
        parts.append("firmware persistence not supported")
    prefix = value.get("recommended_install_prefix")
    if isinstance(prefix, str) and prefix:
        parts.append(f"install prefix {prefix}")
    reason = value.get("firmware_refusal_reason")
    if fw_supported is False and isinstance(reason, str) and reason.strip():
        parts.append(reason.strip())
    return "; ".join(parts)


def _format_secure_boot(value: Any) -> str:
    if value is None:
        return "not checked"
    if not isinstance(value, dict):
        return str(value)
    enabled = value.get("enabled")
    if enabled is True:
        state = "enabled"
    elif enabled is False:
        state = "disabled"
    else:
        state = "not reported"
    parts = [state]
    signer = value.get("uki_signer")
    if isinstance(signer, str) and signer:
        parts.append(f"UKI signer {signer}")
    can_rebuild = value.get("can_rebuild_uki")
    if enabled is True and can_rebuild is False:
        parts.append("cannot rebuild signed UKIs")
    elif enabled is True and can_rebuild is True:
        parts.append("can rebuild signed UKIs")
    reason = value.get("reason")
    if isinstance(reason, str) and reason.strip():
        parts.append(reason.strip())
    return "; ".join(parts)


def _format_record_item(item: Any) -> str:
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item)
    parts: list[str] = []
    kind = item.get("kind") or item.get("type")
    if isinstance(kind, str) and kind:
        parts.append(kind.replace("_", " "))
    installation_id = item.get("installation_id")
    if isinstance(installation_id, str) and installation_id:
        parts.append(f"installation {installation_id}")
    reason = item.get("reason") or item.get("summary") or item.get("message")
    if isinstance(reason, str) and reason.strip():
        parts.append(reason.strip())
    path = item.get("path")
    if isinstance(path, str) and path:
        parts.append(f"({path})")
    if parts:
        return " ".join(parts)
    safe = [
        f"{k.replace('_', ' ')}: {v}"
        for k, v in item.items()
        if v is not None and not isinstance(v, (dict, list))
    ]
    return "; ".join(safe) if safe else "recorded"


def _print_event_items(label: str, plural_label: str, value: Any) -> None:
    if value is None:
        print(f"  {plural_label}: not checked")
    elif isinstance(value, list):
        for item in value:
            print(f"  {label}: {_format_record_item(item)}")
    elif value:
        print(f"  {label}: {_format_record_item(value)}")


def _print_persist_host_header(first: dict[str, Any]) -> None:
    desktop = first.get("desktop_environment")
    print(f"Desktop environment: {desktop or 'not reported'}")
    if "host_environment" in first:
        print(f"Host environment: {_format_host_environment(first['host_environment'])}")
    if "secure_boot" in first:
        print(f"Secure Boot: {_format_secure_boot(first['secure_boot'])}")


def _print_firmware_status_lines(entry: dict[str, Any]) -> None:
    if entry.get("firmware_edid_path"):
        print(f"  Firmware file: {entry['firmware_edid_path']}")
    print(f"  Boot argument active now: {_yes_no_not_checked(entry.get('firmware_kernel_arg_current_boot'))}")
    print(f"  Boot argument next boot: {_yes_no_not_checked(entry.get('firmware_kernel_arg_next_boot'))}")
    print(f"  Initramfs registered: {_yes_no_not_checked(entry.get('firmware_initramfs_snippet'))}")
    print(f"  Boot image verified: {_yes_no_not_checked(entry.get('firmware_image_verified'))}")
    print(f"  Kernel firmware support: {_yes_no_not_checked(entry.get('firmware_kernel_supported'))}")
    print(f"  Recovery boot entry: {_yes_no_not_checked(entry.get('firmware_recovery_entry'))}")


def _print_persist_status_entry(entry: dict[str, Any]) -> None:
    display_label = entry.get("display_state_label")
    if isinstance(display_label, str) and display_label.strip():
        state_text = display_label.strip()
    else:
        raw_state = entry.get("state_label")
        state_text = _STATE_LABELS.get(raw_state, "not reported") if isinstance(raw_state, str) else "not reported"
    print(f"{entry['connector']}:")
    print(f"  Status: {state_text}")
    inst_id = entry.get("installation_id")
    method = entry.get("installed_method")
    human_label = entry.get("human_label")
    if inst_id or method or human_label:
        if isinstance(human_label, str) and human_label.strip():
            print(f"  Installed: {human_label.strip()}")
        else:
            print(f"  Installed: {method or 'not reported'}")
        if inst_id:
            print(f"  Installation ID: {inst_id}")
    elif entry.get("state_label") == "access_limited":
        print("  Installed: not checked (administrator access required)")
    else:
        print("  Installed: none")
    activation = entry.get("activation")
    if isinstance(activation, str) and activation and activation != "none":
        print(f"  Activation: {_ACTIVATION_LABELS.get(activation, activation.replace('_', ' '))}")
    if entry.get("pending_confirmation"):
        deadline = entry.get("grace_deadline_seconds")
        if isinstance(deadline, int) and deadline > 0:
            print(f"  Confirmation: pending (confirm within {deadline}s after boot)")
        else:
            print("  Confirmation: pending")
    if entry.get("apply_verified") is True:
        print("  Active EDID check: verified")
    elif inst_id:
        print("  Active EDID check: not yet verified")
    eff = entry.get("effective_sha256")
    persisted = entry.get("persisted_sha256")
    loaded = entry.get("loaded_sha256")
    edid_read_error = entry.get("edid_read_error")
    if eff:
        print(f"  Active EDID SHA-256: {_short_sha256(eff)}")
        if edid_read_error:
            print(f"  EDID read error: {edid_read_error}")
    elif edid_read_error:
        print(f"  Active EDID: unavailable ({edid_read_error})")
    else:
        print("  Active EDID: not reported")
    if persisted:
        match_note = ""
        if eff:
            match_note = " (matches active)" if eff == persisted else " (differs from active)"
        print(f"  Saved EDID SHA-256: {_short_sha256(persisted)}{match_note}")
    if loaded:
        print(f"  Loaded EDID SHA-256: {_short_sha256(loaded)}")
    if entry.get("backup_path"):
        backup_verified = entry.get("backup_verified")
        if backup_verified is True:
            suffix = " (verified)"
        elif backup_verified is False:
            suffix = " (verification failed)"
        else:
            suffix = " (not checked)"
        print(f"  Backup: {entry['backup_path']}{suffix}")
    if "temporary_override_active" in entry:
        temp_active = entry.get("temporary_override_active")
        if temp_active is True:
            temp_sha = entry.get("temporary_override_sha256")
            if temp_sha:
                print(
                    f"  Temporary override: active (SHA-256 {_short_sha256(temp_sha)}; "
                    "clears on reboot or unplug)"
                )
            else:
                print("  Temporary override: active (clears on reboot or unplug)")
        elif temp_active is False:
            print("  Temporary override: none")
        else:
            print("  Temporary override: not checked")
    if entry.get("service_reload_id"):
        print(f"  Service reload ID: {entry['service_reload_id']}")
    if entry.get("transaction_pending"):
        group_path = entry.get("group_recovery_path")
        suffix = f" ({group_path})" if group_path else ""
        print(f"  Pending transaction: yes{suffix}")
    if method == "firmware" or entry.get("firmware_edid"):
        _print_firmware_status_lines(entry)
    if method == "systemd" or entry.get("systemd_service"):
        enabled = entry.get("systemd_service_enabled")
        enabled_text = "enabled" if enabled is True else "disabled" if enabled is False else "not checked"
        print(f"  Systemd service: {enabled_text}")
    if method == "udev" or entry.get("udev_rule"):
        kind = "one-shot rule" if entry.get("udev_oneshot") else "rule"
        print(f"  Udev {kind}: present")
    if "quarantined_trials" in entry:
        _print_event_items("Quarantined trial", "Quarantined trials", entry["quarantined_trials"])
    if "reboot_witnesses" in entry:
        _print_event_items("Reboot recovery event", "Reboot recovery events", entry["reboot_witnesses"])
    for note in entry.get("access_notes") or ():
        print(f"  Note: {note}")
    for issue in entry.get("issues") or ():
        print(f"  Warning: {issue}")
    print(f"  Suggested method for new installations: {entry['recommended_method'] or 'unavailable'}")
    if entry.get("recommendation_error"):
        print(f"  {entry['recommendation_error']}")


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
        _print_persist_host_header(entries[0])
        for entry in entries:
            _print_persist_status_entry(entry)
    if discovery_error:
        if not json_requested(args):
            logger.error("%s", discovery_error)
        return EX_GENERIC
    return EX_OK
