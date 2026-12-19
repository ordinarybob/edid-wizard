"""Commands for direct DRM overrides, active trials and snapshot recovery."""

from __future__ import annotations

import argparse
import hashlib
import shlex
import sys
from collections.abc import Collection

from . import system
from ._cli_common import EX_GENERIC, EX_OK, UsageError, command, emit, json_requested, logger, preview, preview_exit
from ._cli_files import save_copy
from ._naming import validate_connector
from .interchange import load_edid
from .persist._state import admin_cli


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
    print(f"To undo: sudo {admin_cli()} restore-override {shlex.quote(str(snapshot.backup_path))} --confirm")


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
    dry_run = preview(args)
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
    if stage:
        print("Staging skips the mode scan. Linux may report the new EDID immediately.", flush=True)
    if dry_run:
        print(f"Dry run for {connector}. The current EDID and override will be backed up before writing.")
        print(f"Active SHA-256:   {digest(actual)}")
        print(f"Proposed SHA-256: {digest(candidate)}")
        if not stage:
            print("Request one mode scan even if the EDID already matches, then verify the reported bytes.")
        if trial:
            print("Keeping the trial rechecks the EDID without another scan.")
            print(f"Attempt to undo the trial unless confirmed within {seconds} seconds.")
            print("Recovery rechecks the saved override. If it fails, check override-status before continuing.")
        return preview_exit(args)

    directory = getattr(args, "backup_dir", None)
    if trial:
        assert seconds is not None and word is not None
        with system.write_trial(
            connector, candidate, confirm=True, activate=True, backup_dir=directory, expected_original=actual,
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
    dry_run = preview(args)
    seconds, word = args.grace, args.confirm_word
    system.validate_confirmation(seconds, word)
    if not dry_run:
        if sys.stdin is None or not sys.stdin.isatty():
            raise UsageError("An interactive terminal is required for a display trial")
        system.require_root("write-group")
    edits = reviewed_displays(args.display)
    if dry_run:
        for edit in edits:
            assert edit.original is not None
            print(f"{edit.connector}  {digest(edit.original)} -> {digest(edit.candidate)}")
        print("Request one mode scan per display, even for matching EDIDs. Keep rechecks every EDID without a scan.")
        print(f"Test all displays. Unless confirmed within {seconds}s, try to undo every change.")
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


@command
def cmd_override_status(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    current = system.override_status(args.connector, allow_empty=True)
    result = {
        "connector": args.connector,
        "connected": current.connected,
        "active": current.active,
        "edid_sha256": digest(current.original) if current.original else None,
        "override_sha256": digest(current.override) if current.override is not None else None,
    }
    if current.activation_issue:
        result["activation_issue"] = current.activation_issue
    if json_requested(args):
        emit(result)
    else:
        print(f"{args.connector}  connected={current.connected}  override active={current.active}")
        if current.activation_issue:
            print(current.activation_issue)
        elif current.active:
            print("The DRM EDID matches the override. Check the picture separately.")
        print(f"DRM property SHA-256: {result['edid_sha256'] or 'unavailable'}")
        print(f"Override SHA-256: {result['override_sha256'] or 'none'}")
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


@command
def cmd_restore_override(args: argparse.Namespace) -> int:
    if preview(args):
        return preview_exit(args)
    system.require_root("restore-override")
    snapshot = system.load_override_snapshot(args.snapshot)
    activate = getattr(args, "activate", False)
    system.restore_override(snapshot, confirm=True, activate=activate)
    print(f"Restored the previous override state on {snapshot.connector}.")
    if activate or snapshot.activate:
        print("Linux reports the previous EDID. Check the picture separately.")
    else:
        print("Check the picture and reconnect if the EDID needs refreshing.")
    return EX_OK
