"""Commands for direct DRM overrides, active trials and snapshot recovery."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Collection
from dataclasses import replace

from . import system
from ._cli_common import (
    EX_GENERIC,
    EX_OK,
    UsageError,
    check_review,
    command,
    emit,
    json_requested,
    logger,
    preview,
    preview_exit,
    review_hint,
    review_request,
)
from ._cli_files import backup_location, save_copy
from ._naming import validate_connector
from .interchange import load_edid
from .persist._state import admin_cli, digest


def _review_override(connector: str, original: bytes, *, dry_run: bool) -> bytes:
    """Review the independent override slot. An empty expectation must survive the locked recheck."""
    try:
        current = system.override_status(connector)
    except PermissionError:
        if not dry_run or not hasattr(os, "geteuid") or os.geteuid() == 0:
            raise
        print(f"{connector} override unreadable. This review requires an empty override slot.")
        print("To replace an existing override, repeat --dry-run as administrator.")
        return b""
    if not current.connected or current.original != original:
        raise ValueError(f"The display changed while reviewing the override on {connector}. Read it again.")
    if current.activation_issue:
        raise ValueError(f"Cannot safely restore the existing override on {connector}. {current.activation_issue}")
    if dry_run:
        previous = f"SHA-256 {digest(current.override)}" if current.override else "empty"
        print(f"{connector} existing override: {previous}")
    return current.override or b""


def _recovery(snapshot: system.OverrideSnapshot) -> None:
    print(f"Backup: {snapshot.backup_path}")
    if not snapshot.applied and snapshot.previous:
        # Driver limits and validation rules may have changed since the old write.
        try:
            system.validate_connector_candidate(snapshot.connector, snapshot.original, snapshot.previous)
        except (OSError, ValueError) as exc:
            print(f"Keep the prior override offline. Restore check failed. {exc}")
            return
        print("Restore the prior override only after Linux reports a readable EDID for the same display.")
        print(f"Check with sudo {admin_cli()} override-status {snapshot.connector}")
    command = f"sudo {admin_cli()} restore-override {shlex.quote(str(snapshot.backup_path))}"
    print(f"Preview recovery with {command} --dry-run")
    print("To require that exact preview, add --review-sha256 and its digest to the undo command.")
    print(f"To undo: {command} --confirm")


@command
def cmd_read(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    capture = getattr(args, "raw", False)
    if capture and getattr(args, "output_format", "bin") != "bin":
        raise UsageError("--raw saves binary bytes only. Omit --output-format or select bin.")
    if preview(args):
        return preview_exit(args)
    data = system.read_edid_from_drm(args.connector, raw=True) if capture else system.read_edid_from_drm(args.connector)
    save_copy(data, args, raw_capture=capture)
    return EX_OK


@command
def cmd_write(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    dry_run, key = review_request(args)
    stage = getattr(args, "stage", False)
    seconds = getattr(args, "grace", None)
    word = getattr(args, "confirm_word", None)
    trial = seconds is not None or word is not None
    if trial:
        seconds = 30 if seconds is None else seconds
        word = "KEEP" if word is None else word
        system.validate_confirmation(seconds, word)
        if stage:
            raise UsageError("--stage cannot be combined with an interactive trial")
        if not dry_run and (sys.stdin is None or not sys.stdin.isatty()):
            raise UsageError("An interactive terminal is required for a display trial")
    if not dry_run:
        system.require_root("write")
    candidate = load_edid(args.input, getattr(args, "input_format", "auto"))
    actual = system.read_edid_from_drm(connector)
    system.validate_connector_candidate(connector, actual, candidate)
    directory = getattr(args, "backup_dir", None)
    backup = backup_location(directory, default=system._DEFAULT_BACKUP_DIR)
    expected = None
    if dry_run or key is not None:
        active, proposed = digest(actual), digest(candidate)
        if dry_run:
            print(f"Dry run for {connector}. The current EDID and override will be backed up before writing.")
            print(f"Active SHA-256:   {active}")
            print(f"Proposed SHA-256: {proposed}")
        expected = _review_override(connector, actual, dry_run=dry_run)
        review = check_review(
            key, "write", [(connector, active, proposed)], override=digest(expected),
            stage=stage, grace=seconds, confirm_word=word, backup_dir=backup,
        )
    if stage:
        print("Staging skips the mode scan. Linux may report the new EDID immediately.", flush=True)
    if dry_run:
        print(f"Backup directory: {backup!r}")
        if not stage:
            print("Request one mode scan even if the EDID already matches, then verify the reported bytes.")
        if trial:
            print("Keeping the trial rechecks the EDID without another scan.")
            print(f"Attempt to undo the trial unless confirmed within {seconds} seconds. Confirmation word: {word!r}.")
            print("Recovery rechecks the saved override. If it fails, check override-status before continuing.")
        print(review_hint(review))
        return preview_exit(args)

    if trial:
        assert seconds is not None and word is not None
        with system.write_trial(
            connector, candidate, confirm=True, activate=True, backup_dir=directory, expected_original=actual,
            expected_override=expected,
        ) as (snapshot, keep):
            _recovery(snapshot)
            print(f"Check the picture. Type {word!r} and press Enter within {seconds}s to keep it.", flush=True)
            confirmed = system.await_confirmation(seconds, word)
            if confirmed:
                keep()
        if not confirmed:
            logger.error("Trial not confirmed. Restored the previous override state.")
            return EX_GENERIC
    else:
        snapshot = system.write_edid_to_drm(
            connector, candidate, confirm=True, activate=not stage, backup_dir=directory, expected_original=actual,
            expected_override=expected,
        )
        _recovery(snapshot)
    if stage:
        print(f"{connector} override staged. Check the picture and compare the reported EDID now.")
        print(f"sudo {admin_cli()} override-status {connector}")
    else:
        print(f"The DRM EDID matches the temporary override on {connector}.")
        if not trial:
            print("Check the picture separately.")
    return EX_OK


def reviewed_displays(
    displays: list[list[str]], *, replacements: Collection[str] = (), removals: Collection[str] = (),
) -> list[system.DisplayEdit]:
    connectors = [item[0] for item in displays]
    if removals:
        total = len(connectors) + len(removals)
        if not connectors or not 2 <= total <= 16 or len(set(connectors).union(removals)) != total:
            raise UsageError("Choose 2 to 16 distinct connectors across --display and --remove")
    elif len(connectors) < 2 or len(set(connectors)) != len(connectors):
        raise UsageError("Use --display once for each of at least two different connectors")
    edits = []
    for connector, source, modified in displays:
        validate_connector(connector)
        original = load_edid(source)
        if system.read_edid_from_drm(connector) != original:
            raise ValueError(f"The active EDID on {connector} differs from the supplied original")
        candidate = load_edid(modified)
        # A managed override may hide original capabilities. Group preflight
        # checks its replacement against the saved baseline after verifying the ID.
        if connector not in replacements:
            system.validate_connector_candidate(connector, original, candidate)
        edits.append(system.DisplayEdit(connector, original, candidate))
    return edits


@command
def cmd_write_group(args: argparse.Namespace) -> int:
    """Verify the entire reviewed set before starting one reversible picture check."""
    dry_run, key = review_request(args)
    seconds, word = args.grace, args.confirm_word
    system.validate_confirmation(seconds, word)
    if not dry_run:
        if sys.stdin is None or not sys.stdin.isatty():
            raise UsageError("An interactive terminal is required for a display trial")
        system.require_root("write-group")
    edits = reviewed_displays(args.display)
    backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    if dry_run or key is not None:
        displays = []
        overrides = {}
        for index, edit in enumerate(edits):
            assert edit.original is not None
            active, proposed = digest(edit.original), digest(edit.candidate)
            displays.append((edit.connector, active, proposed))
            if dry_run:
                print(f"{edit.connector}  {active} -> {proposed}")
            expected = _review_override(edit.connector, edit.original, dry_run=dry_run)
            overrides[edit.connector] = digest(expected)
            edits[index] = replace(edit, expected_override=expected)
        review = check_review(
            key, "write-group", displays, overrides=overrides, grace=seconds, confirm_word=word, backup_dir=backup,
        )
    if dry_run:
        print(f"Backup directory: {backup!r}")
        print("Request one mode scan per display, even for matching EDIDs. Keep rechecks every EDID without a scan.")
        print(f"Test all displays. Unless confirmed within {seconds}s, try to undo every change.")
        print(f"Confirmation word: {word!r}")
        print(review_hint(review))
        return preview_exit(args)
    with system.write_group_trial(edits, confirm=True, backup_dir=args.backup_dir) as (snapshots, keep):
        for snapshot in snapshots:
            print(snapshot.connector)
            _recovery(snapshot)
        print(f"Check every picture. Type {word!r} and press Enter within {seconds}s to keep all changes.", flush=True)
        confirmed = system.await_confirmation(seconds, word)
        if confirmed:
            keep()
    if not confirmed:
        logger.error("Trial not confirmed. Restored the previous override state on all displays.")
        return EX_GENERIC
    print(f"Verified the active EDIDs on {len(edits)} displays. These overrides are temporary.")
    return EX_OK


def _status_fields(connector: str, current: system.OverrideStatus) -> dict[str, object]:
    result: dict[str, object] = {
        "connector": connector,
        "connected": current.connected,
        "active": current.active,
        "edid_sha256": digest(current.original) if current.original else None,
        "override_sha256": digest(current.override) if current.override is not None else None,
    }
    if current.activation_issue:
        result["activation_issue"] = current.activation_issue
    return result


def _print_status(connector: str, current: system.OverrideStatus, result: dict[str, object]) -> None:
    print(f"{connector}  connected={current.connected}  override active={current.active}")
    if current.activation_issue:
        print(current.activation_issue)
    elif current.active:
        print("The DRM EDID matches the override. Check the picture separately.")
    print(f"DRM property SHA-256: {result['edid_sha256'] or 'unavailable'}")
    print(f"Override SHA-256: {result['override_sha256'] or 'none'}")


@command
def cmd_override_status(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    current = system.override_status(args.connector, allow_empty=True)
    result = _status_fields(args.connector, current)
    if json_requested(args):
        emit(result)
    else:
        _print_status(args.connector, current, result)
    return EX_OK


@command
def cmd_clear_override(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    if preview(args):
        return preview_exit(args)
    system.require_root("clear-override")
    snapshot = system.reset_override(
        args.connector, confirm=True, backup_dir=getattr(args, "backup_dir", None),
        expected_original=system.read_edid_from_drm(args.connector),
    )
    _recovery(snapshot)
    print(f"Cleared {args.connector} override. Check the picture and reconnect if the EDID needs refreshing.")
    return EX_OK


def _show_restore_preview(
    args: argparse.Namespace, snapshot: system.OverrideSnapshot, current: system.OverrideStatus,
    review: str, verify: bool,
) -> None:
    backup = snapshot.backup_path.absolute()
    metadata = backup.with_suffix(".override.json")
    result = _status_fields(snapshot.connector, current)
    state = "empty" if current.override is None else "active" if current.active else "staged"
    if current.activation_issue:
        state = "unverified"
    original = digest(snapshot.original)
    previous = digest(snapshot.previous) if snapshot.previous is not None else None
    applied = digest(snapshot.applied) if snapshot.applied else None
    baseline = digest(snapshot.baseline) if snapshot.baseline is not None else None
    if json_requested(args):
        emit({
            **result, "dry_run": True, "override_state": state, "backup_path": str(backup),
            "metadata_path": str(metadata), "metadata_sha256": snapshot.metadata_sha256,
            "original_sha256": original, "previous_override_sha256": previous,
            "applied_override_sha256": applied, "baseline_sha256": baseline,
            "slot_matches_target": current.override == snapshot.previous,
            "verify_original": verify, "review_sha256": review,
        })
        return
    print(f"Dry run for {snapshot.connector}. No writes or mode scans.")
    print(f"Backup: {str(backup)!r}")
    print(f"Metadata: {str(metadata)!r}")
    print(f"Saved DRM property SHA-256: {original}")
    print(f"Applied override SHA-256: {applied or 'none (clear)'}")
    _print_status(snapshot.connector, current, result)
    print(f"Current override slot: {state}")
    print(f"Restore override SHA-256: {previous}" if previous else "Restore an empty override slot (clear).")
    if current.override == snapshot.previous:
        print("The slot already matches the saved state.")
    if baseline:
        print(f"Saved underlying EDID SHA-256: {baseline}")
    if verify:
        print("Live undo may rescan modes and must verify the saved DRM property. Check the picture separately.")
    else:
        print("Restore the slot only. No mode scan or verification of the previous DRM property.")
    print(review_hint(review))


@command
def cmd_restore_override(args: argparse.Namespace) -> int:
    dry_run, key = review_request(args)
    if dry_run and not getattr(args, "dry_run", False):
        if json_requested(args):
            emit({"error": "Use --dry-run to preview recovery or --confirm to restore."})
        return preview_exit(args)
    if not dry_run:
        system.require_root("restore-override")
    snapshot = system.load_override_snapshot(args.snapshot)
    activate = getattr(args, "activate", False)
    verify = activate or snapshot.activate
    if dry_run or key is not None:
        current = system.review_restore_override(snapshot, activate=activate)
        review = check_review(
            key, "restore-override", [(snapshot.connector, digest(current.original), digest(snapshot.previous or b""))],
            backup=str(snapshot.backup_path.absolute()), metadata=snapshot.metadata_sha256,
            override=digest(current.override or b""), issue=current.activation_issue, activate=activate,
        )
        if dry_run:
            _show_restore_preview(args, snapshot, current, review, verify)
            return EX_OK
        system.restore_override(snapshot, confirm=True, activate=activate, reviewed=current)
    else:
        system.restore_override(snapshot, confirm=True, activate=activate)
    if json_requested(args):
        emit({
            "dry_run": False, "restored": True, "connector": snapshot.connector,
            "backup_path": str(snapshot.backup_path.absolute()), "original_verified": verify,
        })
        return EX_OK
    print(f"Restored the previous override state on {snapshot.connector}.")
    if verify:
        print("Linux reports the previous EDID. Check the picture separately.")
    else:
        print("Check the picture and reconnect if the EDID needs refreshing.")
    return EX_OK
