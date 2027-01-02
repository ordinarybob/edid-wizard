"""Commands for direct DRM overrides, active trials and snapshot recovery."""

from __future__ import annotations

import argparse
import errno
import inspect
import io
import math
import os
import re
import shlex
import sys
from collections.abc import Collection
from contextlib import redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any, TextIO

from . import _polkit, _quarantine, _signal, persist, system
from ._cli_common import (
    EX_GENERIC,
    EX_OK,
    UsageError,
    check_review,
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
from ._cli_files import backup_location, load_document, save_copy
from ._diagnose import analyze_connector_bottlenecks, format_bottleneck_report
from ._invariants import validate_complete_edid
from ._naming import _CONNECTOR_RE, extract_connector_suffix, validate_connector
from .diagnostics import assess_signal_stress
from .format import format_frl_summary, format_mode_line, format_model_code
from .interchange import load_edid
from .parser import parse_edid
from .persist._state import admin_cli, digest

_DEFAULT_WRITE_GRACE = 15


def _review_override(connector: str, original: bytes, *, dry_run: bool, quiet: bool = False) -> bytes:
    """Review the independent override slot. An empty expectation must survive the locked recheck."""
    try:
        current = system.override_status(connector)
    except PermissionError:
        if not dry_run or not hasattr(os, "geteuid") or os.geteuid() == 0:
            raise
        if not quiet:
            print(f"{connector} override unreadable. This review requires an empty override slot.")
            print("To replace an existing override, repeat --dry-run as administrator.")
        return b""
    if not current.connected or current.original != original:
        raise ValueError(f"The display changed while reviewing the override on {connector}. Read it again.")
    if current.activation_issue:
        raise ValueError(f"Cannot safely restore the existing override on {connector}. {current.activation_issue}")
    if dry_run and not quiet:
        previous = f"SHA-256 {digest(current.override)}" if current.override else "empty"
        print(f"{connector} existing override: {previous}")
    return current.override or b""


def _collect_write_warnings(connector: str, actual: bytes, candidate: bytes) -> list[str]:
    warnings: list[str] = []
    driver_info = system.inspect_connector_driver(connector)
    if driver_info.note:
        warnings.append(driver_info.note)
    for finding in assess_signal_stress(parse_edid(actual), parse_edid(candidate)):
        warnings.append(finding.message)
    return warnings


def _print_write_warnings(connector: str, actual: bytes, candidate: bytes) -> list[str]:
    warnings = _collect_write_warnings(connector, actual, candidate)
    for warning in warnings:
        print(f"Warning: {warning}")
    return warnings


def _recovery(snapshot: system.OverrideSnapshot, *, stream: TextIO | None = None) -> None:
    out = sys.stdout if stream is None else stream
    print(f"Backup: {snapshot.backup_path}", file=out)
    if not snapshot.applied and snapshot.previous:
        # Driver limits and validation rules may have changed since the old write.
        try:
            system.validate_connector_candidate(snapshot.connector, snapshot.original, snapshot.previous)
        except (OSError, ValueError) as exc:
            print(f"Keep the prior override offline. Restore check failed. {exc}", file=out)
            return
        print("Restore the prior override only after Linux reports a readable EDID for the same display.", file=out)
        print(f"Check with sudo {admin_cli()} override-status {snapshot.connector}", file=out)
    command = f"sudo {admin_cli()} restore-override {shlex.quote(str(snapshot.backup_path))}"
    print(f"Preview recovery with {command} --dry-run", file=out)
    print("To require that exact preview, add --review-sha256 and its digest to the undo command.", file=out)
    print(f"To undo: {command} --confirm", file=out)


@command
def cmd_read(args: argparse.Namespace) -> int:
    validate_connector(args.connector)
    capture = getattr(args, "raw", False)
    if capture and getattr(args, "output_format", "bin") != "bin":
        raise UsageError("--raw saves binary bytes only. Omit --output-format or select bin.")
    dry_run = bool(getattr(args, "dry_run", False))
    confirm = bool(getattr(args, "confirm", False))
    if dry_run and confirm:
        raise UsageError("--dry-run and --confirm are mutually exclusive")
    if dry_run:
        if json_requested(args):
            emit({"connector": args.connector, "output": str(args.output), "dry_run": True})
        else:
            fmt = getattr(args, "output_format", "bin")
            kind = "raw bytes" if capture else "EDID"
            print(f"Would read {kind} from {args.connector} to {args.output} ({fmt}).")
        return EX_OK
    data = read_drm_edid(args.connector, raw=capture)
    if json_requested(args):
        with redirect_stdout(io.StringIO()):
            save_copy(data, args, raw_capture=capture)
        emit({"connector": args.connector, "output": str(args.output), "bytes": len(data), "sha256": digest(data)})
    else:
        save_copy(data, args, raw_capture=capture)
    return EX_OK


@command
def cmd_write(args: argparse.Namespace) -> int:
    connector = args.connector
    validate_connector(connector)
    dry_run, key = review_request(args)
    as_json = json_requested(args)
    out_stream = sys.stderr if as_json else sys.stdout
    stage = bool(getattr(args, "stage", False))
    no_trial = bool(getattr(args, "no_trial", False))
    allow_single = bool(getattr(args, "allow_single_display_unsupervised", False))
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    clear_q = bool(getattr(args, "clear_quarantine", False))
    seconds = getattr(args, "grace", None)
    word = getattr(args, "confirm_word", None)
    explicit_trial = seconds is not None or word is not None
    if no_trial and explicit_trial:
        raise UsageError("--no-trial cannot be combined with --grace or --confirm-word")
    if no_trial and stage:
        raise UsageError("--no-trial cannot be combined with --stage")
    if stage and explicit_trial:
        raise UsageError("--stage cannot be combined with an interactive trial")
    if allow_single and not no_trial:
        raise UsageError("--allow-single-display-unsupervised requires --no-trial")
    trial = not stage and not no_trial
    if trial:
        if seconds is None:
            seconds = _DEFAULT_WRITE_GRACE
        word = "KEEP" if word is None else word
        system.validate_confirmation(seconds, word)
    elif no_trial:
        system.check_unsupervised_single_display(
            connector, allow_override=allow_single, action="unsupervised live write",
        )
    if not dry_run:
        system.require_root("write")
        if trial and (sys.stdin is None or not sys.stdin.isatty()):
            raise UsageError("An interactive terminal is required for a display trial")
    candidate = load_edid(args.input, getattr(args, "input_format", "auto"))
    actual = read_drm_edid(connector)
    if allow_experimental:
        system.validate_connector_candidate(connector, actual, candidate, allow_experimental=True)
    else:
        system.validate_connector_candidate(connector, actual, candidate)
    if not dry_run:
        _quarantine.check_not_quarantined(connector, candidate, clear=clear_q)
    elif not clear_q:
        _quarantine.check_not_quarantined(connector, candidate, clear=False)
    directory = getattr(args, "backup_dir", None)
    backup = backup_location(directory, default=system._DEFAULT_BACKUP_DIR)
    expected = None
    review: str | None = None
    warnings: list[str] = []
    active, proposed = digest(actual), digest(candidate)
    if dry_run or key is not None:
        if dry_run:
            if as_json:
                warnings = _collect_write_warnings(connector, actual, candidate)
            else:
                print(f"Dry run for {connector}. The current EDID and override will be backed up before writing.")
                print(f"Active SHA-256:   {active}")
                print(f"Proposed SHA-256: {proposed}")
                warnings = _print_write_warnings(connector, actual, candidate)
        expected = _review_override(connector, actual, dry_run=dry_run, quiet=as_json)
        review_extras: dict[str, Any] = {
            "override": digest(expected), "stage": stage, "grace": seconds, "confirm_word": word, "backup_dir": backup,
        }
        if no_trial:
            review_extras["no_trial"] = True
        slot_state = "empty" if not expected else digest(expected)[:12]
        hint_details = (
            f"connector={connector}, active_sha256={active[:12]}, proposed_sha256={proposed[:12]}, "
            f"override_slot={slot_state}, stage={stage}, no_trial={no_trial}, "
            f"grace={seconds}, confirm_word={word!r}, backup_dir={backup!r}"
        )
        review = check_review(
            key, "write", [(connector, active, proposed)], hint_details=hint_details, **review_extras,
        )
    elif as_json:
        warnings = _collect_write_warnings(connector, actual, candidate)
    if stage:
        print("Staging skips the mode scan. Linux may report the new EDID immediately.", file=out_stream, flush=True)
    if dry_run:
        if as_json:
            emit({
                "connector": connector,
                "dry_run": True,
                "confirmed": False,
                "written": False,
                "stage": stage,
                "trial": trial,
                "grace": seconds,
                "confirm_word": word,
                "backup_dir": backup,
                "backup_path": None,
                "active_sha256": active,
                "proposed_sha256": proposed,
                "override_sha256": digest(expected or b""),
                "review_sha256": review,
                "warnings": warnings,
            })
            return preview_exit(args)
        print(f"Backup directory: {backup!r}")
        if not stage:
            print("Request one mode scan even if the EDID already matches, then verify the reported bytes.")
        if trial:
            print("Keeping the trial rechecks the EDID without another scan.")
            print(f"Attempt to undo the trial unless confirmed within {seconds} seconds. Confirmation word: {word!r}.")
            print("Recovery rechecks the saved override. If it fails, check override-status before continuing.")
        assert review is not None
        print(review_hint(review))
        return preview_exit(args)

    if trial:
        assert seconds is not None and word is not None
        trial_extra: dict[str, Any] = {"trial_timeout": float(seconds)}
        if clear_q:
            trial_extra["clear_quarantine"] = True
        if allow_experimental:
            trial_extra["allow_experimental"] = True
        with system.write_trial(
            connector, candidate, confirm=True, activate=True, backup_dir=directory, expected_original=actual,
            expected_override=expected, **trial_extra,
        ) as (snapshot, keep):
            _recovery(snapshot, stream=out_stream)
            print(
                f"Check the picture. Type {word!r} and press Enter within {seconds}s to keep it.",
                file=out_stream, flush=True,
            )
            confirmed = system.await_confirmation(seconds, word)
            if confirmed:
                keep()
        if not confirmed:
            if as_json:
                emit({
                    "connector": connector,
                    "dry_run": False,
                    "confirmed": False,
                    "written": False,
                    "stage": stage,
                    "trial": True,
                    "backup_path": str(snapshot.backup_path),
                    "review_sha256": review,
                    "warnings": warnings,
                })
            else:
                logger.error("Trial not confirmed. Restored the previous override state.")
            return EX_GENERIC
        persist.record_live_trial_witness(connector, actual, candidate)
    else:
        write_extra: dict[str, Any] = {}
        if clear_q:
            write_extra["clear_quarantine"] = True
        if allow_experimental:
            write_extra["allow_experimental"] = True
        snapshot = system.write_edid_to_drm(
            connector, candidate, confirm=True, activate=not stage, backup_dir=directory, expected_original=actual,
            expected_override=expected, **write_extra,
        )
        _recovery(snapshot, stream=out_stream)
    if as_json:
        emit({
            "connector": connector,
            "dry_run": False,
            "confirmed": True,
            "written": True,
            "stage": stage,
            "trial": trial,
            "backup_path": str(snapshot.backup_path),
            "review_sha256": review,
            "warnings": warnings,
        })
        return EX_OK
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
    allow_experimental: bool = False,
) -> list[system.DisplayEdit]:
    connectors = [item[0] for item in displays]
    if removals:
        total = len(connectors) + len(removals)
        if not connectors or not 2 <= total <= 16 or len(set(connectors).union(removals)) != total:
            raise UsageError("Choose 2 to 16 distinct connectors across --display and --remove")
    elif len(connectors) < 2 or len(set(connectors)) != len(connectors):
        raise UsageError("Use --display once for each of at least two different connectors")
    edits = []
    for item in displays:
        if len(item) == 2:
            connector, modified = item
            source: str | None = None
        elif len(item) == 3:
            connector, source, modified = item
        else:
            raise UsageError("Each --display takes CONNECTOR CANDIDATE or CONNECTOR ORIGINAL CANDIDATE")
        validate_connector(connector)
        active = read_drm_edid(connector)
        if source is None:
            original = active
        else:
            original = load_edid(source)
            if active != original:
                raise ValueError(f"The active EDID on {connector} differs from the supplied original")
        candidate = load_edid(modified)
        # A managed override may hide original capabilities. Group preflight
        # checks its replacement against the saved baseline after verifying the ID.
        if connector not in replacements:
            if allow_experimental:
                system.validate_connector_candidate(connector, original, candidate, allow_experimental=True)
            else:
                system.validate_connector_candidate(connector, original, candidate)
        edits.append(system.DisplayEdit(connector, original, candidate))
    return edits


@command
def cmd_write_group(args: argparse.Namespace) -> int:
    """Verify the entire reviewed set before starting one reversible picture check."""
    dry_run, key = review_request(args)
    as_json = json_requested(args)
    out_stream = sys.stderr if as_json else sys.stdout
    seconds, word = args.grace, args.confirm_word
    system.validate_confirmation(seconds, word)
    if not dry_run:
        if sys.stdin is None or not sys.stdin.isatty():
            raise UsageError("An interactive terminal is required for a display trial")
        system.require_root("write-group")
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    edits = (
        reviewed_displays(args.display, allow_experimental=True)
        if allow_experimental
        else reviewed_displays(args.display)
    )
    backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    review: str | None = None
    warnings_by_connector: dict[str, list[str]] = {}
    overrides: dict[str, str] = {}
    if dry_run or key is not None:
        displays = []
        for index, edit in enumerate(edits):
            assert edit.original is not None
            active, proposed = digest(edit.original), digest(edit.candidate)
            displays.append((edit.connector, active, proposed))
            if dry_run:
                if as_json:
                    warnings_by_connector[edit.connector] = _collect_write_warnings(
                        edit.connector, edit.original, edit.candidate,
                    )
                else:
                    print(f"{edit.connector}  {active} -> {proposed}")
                    warnings_by_connector[edit.connector] = _print_write_warnings(
                        edit.connector, edit.original, edit.candidate,
                    )
            expected = _review_override(edit.connector, edit.original, dry_run=dry_run, quiet=as_json)
            overrides[edit.connector] = digest(expected)
            edits[index] = replace(edit, expected_override=expected)
        empty_sha = digest(b"")
        hint_parts = [
            f"{edit.connector}:override="
            f"{'empty' if overrides[edit.connector] == empty_sha else overrides[edit.connector][:12]}"
            for edit in edits
        ]
        hint_details = (
            f"displays={', '.join(hint_parts)}, grace={seconds}, confirm_word={word!r}, backup_dir={backup!r}"
        )
        review = check_review(
            key, "write-group", displays, hint_details=hint_details,
            overrides=overrides, grace=seconds, confirm_word=word, backup_dir=backup,
        )
    if dry_run:
        if as_json:
            rows = []
            for edit in edits:
                assert edit.original is not None
                rows.append({
                    "connector": edit.connector,
                    "active_sha256": digest(edit.original),
                    "proposed_sha256": digest(edit.candidate),
                    "override_sha256": overrides[edit.connector],
                    "warnings": warnings_by_connector.get(edit.connector, []),
                })
            emit({
                "dry_run": True,
                "confirmed": False,
                "written": False,
                "grace": seconds,
                "confirm_word": word,
                "backup_dir": backup,
                "review_sha256": review,
                "displays": rows,
            })
            return preview_exit(args)
        print(f"Backup directory: {backup!r}")
        print("Request one mode scan per display, even for matching EDIDs. Keep rechecks every EDID without a scan.")
        print(f"Test all displays. Unless confirmed within {seconds}s, try to undo every change.")
        print(f"Confirmation word: {word!r}")
        assert review is not None
        print(review_hint(review))
        return preview_exit(args)
    group_kw: dict[str, Any] = {"allow_experimental": True} if allow_experimental else {}
    with system.write_group_trial(
        edits, confirm=True, backup_dir=args.backup_dir, trial_timeout=float(seconds), **group_kw,
    ) as (snapshots, keep):
        for snapshot in snapshots:
            print(snapshot.connector, file=out_stream)
            _recovery(snapshot, stream=out_stream)
        print(
            f"Check every picture. Type {word!r} and press Enter within {seconds}s to keep all changes.",
            file=out_stream, flush=True,
        )
        confirmed = system.await_confirmation(seconds, word)
        if confirmed:
            keep()
    if not confirmed:
        if as_json:
            emit({
                "dry_run": False,
                "confirmed": False,
                "written": False,
                "review_sha256": review,
                "displays": [{"connector": s.connector, "backup_path": str(s.backup_path)} for s in snapshots],
            })
        else:
            logger.error("Trial not confirmed. Restored the previous override state on all displays.")
        return EX_GENERIC
    for edit in edits:
        assert edit.original is not None
        persist.record_live_trial_witness(edit.connector, edit.original, edit.candidate)
    if as_json:
        emit({
            "dry_run": False,
            "confirmed": True,
            "written": True,
            "review_sha256": review,
            "displays": [{"connector": s.connector, "backup_path": str(s.backup_path)} for s in snapshots],
        })
        return EX_OK
    print(f"Verified the active EDIDs on {len(edits)} displays. These overrides are temporary.")
    return EX_OK


def _print_status(connector: str, current: system.OverrideStatus, result: dict[str, object]) -> None:
    connected = "unknown" if current.connection_unknown else current.connected
    active = "unknown" if current.connection_unknown else current.active
    print(f"{connector}  connected={connected}  override active={active}")
    driver_info = system.inspect_connector_driver(connector)
    if driver_info.note:
        print(f"Note: {driver_info.note}")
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
    result = current.summary(args.connector)
    if json_requested(args):
        emit(result)
    else:
        _print_status(args.connector, current, result)
    return EX_OK


def _clear_group(
    args: argparse.Namespace, connectors: list[str], dry_run: bool, key: str | None,
    *, interactive_confirm: bool = False,
) -> int:
    """Review the ordered recovery set before clearing any slot. Never replay a failed peer."""
    backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    reviews = system.review_group_bypass(connectors)
    displays = []
    bindings = []
    for item in reviews:
        current = item.current
        if not current.connected or current.connection_unknown or current.override is None:
            raise ValueError(f"Cannot verify a connected display with a live override on {item.connector}")
        displays.append((item.connector, digest(current.original), digest(current.override)))
        bindings.append((item.endpoint, item.status_endpoint, item.snapshot_ready, current.activation_issue))
    hint_details = f"connectors={', '.join(connectors)}, rescan=True, backup_dir={backup!r}"
    review = check_review(
        key, "clear-override-group", displays, hint_details=hint_details,
        rescan=True, backup_dir=backup, bindings=bindings,
    )
    as_json = json_requested(args)
    if dry_run:
        if as_json:
            emit({
                "dry_run": True, "mode_scan": True, "backup_dir": backup, "review_sha256": review,
                "displays": [{
                    **item.current.summary(item.connector), "snapshot_ready": item.snapshot_ready,
                    "replay_supported": item.current.activation_issue is None,
                    "identity_available": item.display_id is not None,
                } for item in reviews],
            })
        else:
            print("Dry run. Back up every selected override before bypassing and rescanning each display in order.")
            print("Startup settings stay unchanged. Screens may go blank. No automatic replay on failure.")
            for item in reviews:
                _print_status(item.connector, item.current, item.current.summary(item.connector))
                if item.display_id is None:
                    print("The current EDID cannot establish display identity. Recovery will remain unverified.")
            print(f"Backup directory: {backup!r}")
            print(review_hint(review))
        return EX_OK
    if interactive_confirm:
        summary = [
            f"Back up and clear overrides with mode scan on: {', '.join(connectors)}",
            "Startup settings stay unchanged. Screens may go blank. No automatic replay on failure.",
            f"Backup directory: {backup!r}",
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="clear overrides"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC

    results = system.bypass_group(reviews, confirm=True, backup_dir=backup)
    rows: list[dict[str, object]] = []
    verified = True
    for item, result in zip(reviews, results, strict=True):
        status = result.status
        row: dict[str, object] = {
            "connector": result.connector, "backup_path": str(result.backup_path), "cleared": result.cleared,
            "snapshot_ready": item.snapshot_ready, "recovery_verified": status is not None,
        }
        if status is None:
            verified = False
            row.update(code="recovery_unverified", error=result.issue)
        else:
            row.update(status.summary(result.connector))
        rows.append(row)
        if not as_json:
            print(f"{result.connector} backup: {result.backup_path}")
            if status is None:
                state = "Slot cleared." if result.cleared else "Slot clearance unverified."
                print(f"Recovery unverified. {state} {result.issue}")
            else:
                _print_status(result.connector, status, row)
    if as_json:
        emit({"dry_run": False, "recovery_verified": verified, "displays": rows})
    else:
        print("Check every picture and override-status. Startup overrides can return at the next device event.")
    return EX_OK if verified else EX_GENERIC


def _clear_disconnected(
    args: argparse.Namespace, dry_run: bool, key: str | None, *, interactive_confirm: bool = False,
) -> int:
    """Clear only a reviewed, disconnected slot. The saved bytes have no known display baseline."""
    connector = args.connector
    backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    plan = system.review_disconnected_override(connector)
    current = plan.current
    if plan.connector != connector or current.connected or current.connection_unknown or not current.override:
        raise ValueError(f"Cannot verify a disconnected connector with an override on {connector}")
    previous = digest(current.override)
    hint_details = f"connector={connector}, override_sha256={previous[:12]}, backup_dir={backup!r}"
    review = check_review(
        key, "clear-disconnected-override", [(connector, "", previous)], hint_details=hint_details,
        backup_dir=backup, endpoint=plan.endpoint, status_endpoint=plan.status_endpoint,
    )
    result = {
        "connector": connector, "dry_run": dry_run, "mode_scan": False,
        "offline_only": True, "replay_supported": False,
    }
    as_json = json_requested(args)
    if dry_run:
        if as_json:
            emit({
                **result, "connected": False, "snapshot_ready": False, "override_sha256": previous,
                "backup_dir": backup, "review_sha256": review,
            })
        else:
            print(f"Dry run for {connector}. Save the disconnected override for offline inspection and clear its slot.")
            print(f"Override SHA-256 {previous}")
            print(f"Backup directory {backup!r}")
            print("No mode scan. Startup settings remain in place and can reapply the override.")
            print(f"To proceed, replace --dry-run with --review-sha256 {review} --confirm")
        return EX_OK
    if interactive_confirm:
        summary = [
            f"Clear disconnected override on {connector} (no mode scan).",
            f"Override SHA-256: {previous}",
            f"Backup directory: {backup!r}",
            "Startup settings remain in place and can reapply the override.",
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="clear disconnected override"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC

    try:
        path = system.release_disconnected_override(plan, confirm=True, backup_dir=args.backup_dir)
    except system.RecoveryUnverified as exc:
        if as_json:
            emit({**result, **exc.details()})
        else:
            logger.error("%s", exc)
        return EX_GENERIC
    if as_json:
        emit({
            **result, "connected": False, "cleared": True, "previous_override_sha256": previous,
            "backup_path": str(path),
        })
    else:
        print(f"Cleared the disconnected override on {connector}. No mode scan.")
        print(f"Saved the previous override for offline inspection only at {str(path)!r}.")
        print("Startup settings remain in place and can reapply the override.")
    return EX_OK


@command
def cmd_clear_override(args: argparse.Namespace) -> int:
    connector = args.connector
    connectors = [connector, *getattr(args, "additional_connectors", ())]
    for name in connectors:
        validate_connector(name)
    disconnected = getattr(args, "disconnected", False)
    if disconnected and (args.rescan or len(connectors) != 1):
        raise UsageError("Use --disconnected with exactly one connector and without --rescan")
    if len(connectors) > 1:
        if not args.rescan:
            raise UsageError("Use --rescan to recover multiple connectors together")
        if len(connectors) > 16 or len(set(connectors)) != len(connectors):
            raise UsageError("Choose 2 to 16 distinct connectors for group recovery")
    dry_run, key = review_request(args)
    interactive_confirm = False
    if not dry_run:
        if (args.rescan or disconnected) and key is None:
            if is_interactive_tty(args):
                interactive_confirm = True
            else:
                option = "--disconnected" if disconnected else "--rescan"
                raise UsageError(
                    f"Preview {option} with --dry-run first and supply its --review-sha256 with --confirm"
                )
        system.require_root("clear-override")
    if disconnected:
        return _clear_disconnected(args, dry_run, key, interactive_confirm=interactive_confirm)
    if len(connectors) > 1:
        return _clear_group(args, connectors, dry_run, key, interactive_confirm=interactive_confirm)
    bypass = system.review_bypass(connector) if args.rescan else None
    current = bypass.current if bypass else system.override_status(connector)
    if not current.connected or current.connection_unknown:
        raise ValueError(f"Cannot verify a connected display on {connector}")
    if current.override is None:
        raise ValueError(f"No override to clear on {connector}")
    # Preserve recovery of structurally sound bytes even if today's driver
    # or validation rules would refuse to replay them.
    if not bypass:
        validate_complete_edid(current.original)
        validate_complete_edid(current.override)
    backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    override_sha = digest(current.override)
    hint_details = (
        f"connector={connector}, original_sha256={digest(current.original)[:12]}, "
        f"override_sha256={override_sha[:12]}, rescan={args.rescan}, backup_dir={backup!r}"
    )
    review = check_review(
        key, "clear-override", [(connector, digest(current.original), override_sha)],
        hint_details=hint_details,
        backup_dir=backup, issue=current.activation_issue, rescan=args.rescan,
        endpoint=(bypass.endpoint, bypass.status_endpoint, bypass.snapshot_ready) if bypass else current.endpoint,
    )
    if dry_run:
        result = current.summary(connector)
        if json_requested(args):
            emit({
                **result, "dry_run": True, "mode_scan": args.rescan, "backup_dir": backup,
                "review_sha256": review, "replay_supported": current.activation_issue is None,
                "snapshot_ready": bypass.snapshot_ready if bypass else True,
            })
        else:
            if bypass:
                print(f"Dry run for {connector}. Save both readbacks, bypass this override and request one mode scan.")
                print("Startup settings stay unchanged. The screen may go blank. No automatic replay on failure.")
                if bypass.display_id is None:
                    print("The current EDID cannot establish display identity. Recovery will remain unverified.")
            else:
                print(f"Dry run for {connector}. Back up the EDID and clear only the override slot. No mode scan.")
            _print_status(connector, current, result)
            if current.activation_issue:
                print("The saved override cannot currently be replayed. Keep the backup offline.")
            print(f"Backup directory: {backup!r}")
            print(review_hint(review))
        return EX_OK
    if interactive_confirm:
        summary = [
            f"Clear override on {connector} ({'with mode scan' if bypass else 'slot only'}).",
            f"Override SHA-256: {override_sha}",
            f"Backup directory: {backup!r}",
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="clear override"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    if bypass:
        try:
            observed, path = system.bypass_override(bypass, confirm=True, backup_dir=args.backup_dir)
        except system.RecoveryUnverified as exc:
            if json_requested(args):
                emit({"connector": connector, "dry_run": False, **exc.details()})
            else:
                logger.error("%s", exc)
            return EX_GENERIC
        if json_requested(args):
            emit({
                **observed.summary(connector), "dry_run": False, "mode_scan": True, "cleared": True,
                "recovery_verified": True, "backup_path": str(path), "snapshot_ready": bypass.snapshot_ready,
            })
        else:
            print(f"Backup: {path}")
            _print_status(connector, observed, observed.summary(connector))
            print("The live slot is empty. Check the picture. Startup overrides can return at the next device event.")
            if bypass.snapshot_ready and not current.activation_issue:
                print(f"Review the saved slot separately with sudo {admin_cli()} restore-override "
                      f"{shlex.quote(str(path))} --dry-run")
        return EX_OK
    expected: dict[str, Any] = {"expected_original": current.original, "expected_override": current.override}
    if current.endpoint is not None:
        expected["expected_endpoint"] = current.endpoint
    snapshot = system.reset_override(connector, confirm=True, backup_dir=args.backup_dir, **expected)
    if json_requested(args):
        emit({
            "connector": connector, "dry_run": False, "cleared": True, "mode_scan": False,
            "backup_path": str(snapshot.backup_path.absolute()), "previous_override_sha256": override_sha,
            "replay_supported": current.activation_issue is None,
        })
    else:
        _recovery(snapshot)
        print(f"Cleared {connector} override. Check the picture. Linux may still report the previous EDID.")
        print(f"Preview a fresh mode scan with sudo {admin_cli()} reprobe {connector} --dry-run")
    return EX_OK


def _reprobe_group(
    args: argparse.Namespace, reviews: tuple[system.ReprobeReview, ...], *, dry_run: bool, key: str | None,
    seconds: int, backup: str | None, interactive_confirm: bool = False,
) -> int:
    """Review the entire scan order. Only occupied slots participate in the timed trial."""
    trial = backup is not None
    displays = []
    bindings = []
    for item in reviews:
        current = item.current
        displays.append((item.connector, digest(current.original), digest(current.override or b"")))
        bindings.append((item.endpoint, item.status_endpoint, current.override is not None, current.activation_issue))
    hint_details = (
        f"connectors={', '.join(item.connector for item in reviews)}, "
        f"trial={trial}, grace={seconds if trial else None}, backup_dir={backup!r}"
    )
    review = check_review(
        key, "reprobe-group", displays, hint_details=hint_details,
        bindings=bindings, grace=seconds if trial else None, backup_dir=backup,
    )
    as_json = json_requested(args)
    if dry_run:
        if as_json:
            emit({
                "dry_run": True, "mode_scan": True, "review_sha256": review,
                "trial": trial, "grace": seconds if trial else None, "backup_dir": backup,
                "displays": [
                    {**item.current.summary(item.connector), "trial": item.current.override is not None}
                    for item in reviews
                ],
            })
        else:
            print("Dry run. Scan each display once in the listed order. Screens may go blank.")
            for item in reviews:
                _print_status(item.connector, item.current, item.current.summary(item.connector))
            if trial:
                print(f"Backup directory: {backup!r}")
                print(f"Without KEEP within {seconds}s, try to restore the staged overrides and their prior EDIDs.")
                print("Empty slots retain their refreshed EDIDs even when the trial is cancelled.")
            else:
                print("Every slot is empty. Refresh the EDIDs without writing overrides or starting a trial.")
            print(f"Replace --dry-run with --review-sha256 {review} --confirm")
        return preview_exit(args)

    if trial and (sys.stdin is None or not sys.stdin.isatty()):
        raise UsageError("An interactive terminal is required to test staged overrides")
    if interactive_confirm:
        summary = [
            f"Scan connectors in order: {', '.join(item.connector for item in reviews)}. Screens may go blank.",
            (
                f"Staged override trial active ({seconds}s, backup dir {backup!r})."
                if trial
                else "Every slot is empty; refresh EDIDs without starting a trial."
            ),
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="reprobe"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    kept = True
    paths = {}
    reprobe_extra: dict[str, Any] = {}
    if trial and "trial_timeout" in inspect.signature(system.reprobe_group).parameters:
        reprobe_extra["trial_timeout"] = float(seconds)
    with system.reprobe_group(
        reviews, confirm=True, backup_dir=backup, **reprobe_extra,
    ) as (refreshed, snapshots, keep):
        for snapshot in snapshots:
            path = str(snapshot.backup_path.absolute())
            paths[snapshot.connector] = path
            if as_json:
                print(f"{snapshot.connector} backup: {path!r}", file=sys.stderr)
            else:
                print(snapshot.connector)
                _recovery(snapshot)
        if trial:
            print(f"Check every picture. Type KEEP and press Enter within {seconds}s to keep all staged overrides.",
                  file=sys.stderr if as_json else sys.stdout, flush=True)
            kept = system.await_confirmation(seconds, "KEEP")
            if kept:
                keep()

    # A clean cancellation verified the old staged state and the new empty-slot readbacks under lock.
    if trial and kept:
        for item in reviews:
            if item.current.override is not None:
                persist.record_live_trial_witness(item.connector, item.current.original, item.current.override)
    rows = []
    for item, scanned in zip(reviews, refreshed, strict=True):
        staged = item.current.override is not None
        after = item.current if staged and not kept else scanned
        result = after.summary(item.connector)
        rows.append({
            **result, "trial": staged, "kept": kept if staged else None,
            "backup_path": paths.get(item.connector),
        })
        if not as_json:
            _print_status(item.connector, after, result)
    if as_json:
        emit({"dry_run": False, "mode_scan": True, "trial": trial, "kept": kept if trial else None, "displays": rows})
    elif not kept:
        logger.error("Trial not confirmed. Restored the staged overrides and their previous reported EDIDs.")
    return EX_OK if kept else EX_GENERIC


@command
def cmd_reprobe(args: argparse.Namespace) -> int:
    """Scan unforced connectors, supervising any staged overrides together."""
    connector = args.connector
    connectors = [connector, *getattr(args, "additional_connectors", ())]
    if len(connectors) > 16 or len(set(connectors)) != len(connectors):
        raise UsageError("Choose 1 to 16 distinct connectors for a mode scan")
    for name in connectors:
        validate_connector(name)
    dry_run, key = review_request(args)
    interactive_confirm = False
    if not dry_run:
        if key is None:
            if is_interactive_tty(args):
                interactive_confirm = True
            else:
                raise UsageError("Use --dry-run first and supply its --review-sha256 with --confirm")
        system.require_root("reprobe")
    reviews = tuple(system.review_reprobe(name) for name in connectors)
    seconds = args.grace if args.grace is not None else 30
    if any(item.current.override is not None for item in reviews):
        system.validate_confirmation(seconds, "KEEP")
        backup = backup_location(args.backup_dir, default=system._DEFAULT_BACKUP_DIR)
    else:
        if args.grace is not None or args.backup_dir is not None:
            raise UsageError("--grace and --backup-dir require a staged override")
        backup = None
    if len(reviews) > 1:
        return _reprobe_group(
            args, reviews, dry_run=dry_run, key=key, seconds=seconds, backup=backup,
            interactive_confirm=interactive_confirm,
        )
    reviewed, = reviews
    current = reviewed.current
    staged = current.override
    slot_state = "empty" if staged is None else digest(staged)[:12]
    hint_details = (
        f"connector={connector}, original_sha256={digest(current.original)[:12]}, "
        f"override_slot={slot_state}, grace={seconds if staged else None}, backup_dir={backup!r}"
    )
    review = check_review(
        key, "reprobe", [(connector, digest(current.original), digest(staged or b""))],
        hint_details=hint_details,
        grace=seconds if staged else None, backup_dir=backup,
        endpoint=reviewed.endpoint, status_endpoint=reviewed.status_endpoint,
    )
    as_json = json_requested(args)
    if dry_run:
        result = current.summary(connector)
        if as_json:
            emit({
                **result, "dry_run": True, "mode_scan": True, "review_sha256": review,
                "trial": staged is not None, "grace": seconds if staged else None, "backup_dir": backup,
            })
        else:
            print(f"Dry run for {connector}. Request one mode scan. The screen may go blank.")
            _print_status(connector, current, result)
            if staged is None:
                print("The slot is empty. Report the refreshed EDID without writing an override.")
            else:
                print(f"Backup directory: {backup!r}")
                print(f"Test the staged override. Type KEEP within {seconds}s or try to restore both prior readbacks.")
            print(f"Replace --dry-run with --review-sha256 {review} --confirm")
        return preview_exit(args)

    if interactive_confirm:
        summary = [
            f"Request one mode scan on {connector}. The screen may go blank.",
            (
                f"Staged override trial active ({seconds}s, backup dir {backup!r})."
                if staged is not None
                else "The slot is empty; refresh EDID without writing an override."
            ),
            f"Review SHA-256: {review}",
        ]
        if not confirm_interactive(summary, action_label="reprobe"):
            print("Cancelled. No changes made.", file=sys.stderr)
            return EX_GENERIC
    kept = True
    path = None
    if staged is None:
        after = system.reprobe_empty(connector, reviewed=reviewed, confirm=True)
    else:
        if sys.stdin is None or not sys.stdin.isatty():
            raise UsageError("An interactive terminal is required to test a staged override")
        with system.write_trial(
            connector, staged, confirm=True, activate=True, backup_dir=args.backup_dir,
            expected_original=current.original, expected_override=staged, reprobe=reviewed,
            trial_timeout=float(seconds),
        ) as (snapshot, keep):
            path = str(snapshot.backup_path.absolute())
            if as_json:
                print(f"Backup: {path!r}", file=sys.stderr)
            else:
                _recovery(snapshot)
            print(f"Check the picture. Type KEEP and press Enter within {seconds}s to keep it.",
                  file=sys.stderr if as_json else sys.stdout, flush=True)
            kept = system.await_confirmation(seconds, "KEEP")
            if kept:
                keep()
        # Both outcomes were verified while the trial held the connector lock.
        if kept:
            persist.record_live_trial_witness(connector, current.original, staged)
        after = replace(current, original=staged) if kept else current
    result = after.summary(connector)
    if as_json:
        emit({
            **result, "dry_run": False, "mode_scan": True, "trial": staged is not None,
            "kept": kept if staged else None, "backup_path": path,
        })
    else:
        _print_status(connector, after, result)
        if not kept:
            logger.error("Trial not confirmed. Restored the previous override and reported EDID.")
    return EX_OK if kept else EX_GENERIC


def _show_restore_preview(
    args: argparse.Namespace, snapshot: system.OverrideSnapshot, current: system.OverrideStatus,
    review: str, verify: bool,
) -> None:
    backup = snapshot.backup_path.absolute()
    metadata = backup.with_suffix(".override.json")
    result = current.summary(snapshot.connector)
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


_NOT_REPORTED = "Not reported"


def _format_signal_status(reading: _signal.SignalReading) -> str:
    parts: list[str] = []
    if reading.connected is True:
        parts.append("connected")
    elif reading.connected is False:
        parts.append("disconnected")
    if reading.enabled is True:
        parts.append("enabled")
    elif reading.enabled is False:
        parts.append("disabled")
    if reading.dpms:
        parts.append(f"DPMS {reading.dpms}")
    return ", ".join(parts) if parts else _NOT_REPORTED


def _format_signal_mode(reading: _signal.SignalReading) -> str:
    if reading.width is not None and reading.height is not None:
        if reading.refresh_hz is not None:
            return format_mode_line(reading.width, reading.height, False, reading.refresh_hz)
        return f"{reading.width}×{reading.height}"
    if reading.refresh_hz is not None:
        return f"{reading.refresh_hz:.2f} Hz"
    return _NOT_REPORTED


def _format_signal_color(reading: _signal.SignalReading) -> str:
    if reading.bpc is not None and reading.pixel_format:
        return f"{reading.bpc}-bit {reading.pixel_format}"
    if reading.bpc is not None:
        return f"{reading.bpc}-bit"
    return reading.pixel_format or _NOT_REPORTED


def _format_signal_link(reading: _signal.SignalReading) -> str:
    parts: list[str] = []
    if reading.link_rate:
        parts.append(reading.link_rate)
    if reading.link_status:
        parts.append(reading.link_status)
    return ", ".join(parts) if parts else _NOT_REPORTED


def _format_signal_hdr(reading: _signal.SignalReading) -> str:
    if reading.hdr_active is True:
        return f"Active ({reading.hdr_format})" if reading.hdr_format else "Active"
    if reading.hdr_active is False:
        return "Inactive (SDR)"
    return reading.hdr_format or _NOT_REPORTED


def _format_signal_vrr(reading: _signal.SignalReading) -> str:
    if reading.vrr_active is True:
        return "Active"
    if reading.vrr_active is False:
        if reading.vrr_capable is True:
            return "Inactive (capable)"
        if reading.vrr_capable is False:
            return "Unsupported"
        return "Inactive"
    if reading.vrr_capable is True:
        return "Capable (state not reported)"
    if reading.vrr_capable is False:
        return "Unsupported"
    return _NOT_REPORTED


def _format_signal_dsc(reading: _signal.SignalReading) -> str:
    if reading.dsc_active is True:
        return "Active"
    if reading.dsc_active is False:
        return "Inactive"
    return _NOT_REPORTED


def _format_signal_sources(reading: _signal.SignalReading) -> str:
    if not reading.sources:
        return _NOT_REPORTED
    joined = ", ".join(reading.sources)
    return f"{joined} ({reading.compositor})" if reading.compositor else joined


def _signal_edid_identity(
    connector: str, *, drm_base: str | None = None, connected: bool | None = None,
) -> dict[str, str | None]:
    identity: dict[str, str | None] = {
        "manufacturer": None,
        "model_hex": None,
        "display_name": None,
    }
    if connected is False:
        return identity
    try:
        raw = (
            system.read_edid_from_drm(connector, drm_base=drm_base)
            if drm_base is not None
            else system.read_edid_from_drm(connector)
        )
        parsed = parse_edid(raw)
    except (OSError, ValueError):
        return identity
    identity["manufacturer"] = parsed.base.manufacturer_id
    identity["model_hex"] = format_model_code(parsed.base.model_code)
    identity["display_name"] = parsed.display_name
    if parsed.cta is not None and parsed.cta.hf_vsdb is not None and parsed.cta.hf_vsdb.max_frl_rate > 0:
        identity["max_frl"] = format_frl_summary(parsed.cta.hf_vsdb.max_frl_rate)
    return identity


def _print_signal_detail(
    reading: _signal.SignalReading, identity: dict[str, str | None] | None = None,
) -> None:
    scale = f"{reading.scale:g}x" if reading.scale is not None else _NOT_REPORTED
    summary = reading.summary or _signal.format_signal_summary(reading)
    rows: list[tuple[str, str]] = [("Connector", reading.connector)]
    if identity:
        if identity.get("display_name"):
            rows.append(("Display name", str(identity["display_name"])))
        if identity.get("manufacturer"):
            rows.append(("Manufacturer", str(identity["manufacturer"])))
        if identity.get("model_hex"):
            rows.append(("Model", str(identity["model_hex"])))
        if identity.get("max_frl"):
            rows.append(("Max FRL", str(identity["max_frl"])))
    rows.extend((
        ("Status", _format_signal_status(reading)),
        ("Mode", _format_signal_mode(reading)),
        ("Bit depth & format", _format_signal_color(reading)),
        ("Link", _format_signal_link(reading)),
        ("HDR", _format_signal_hdr(reading)),
        ("VRR", _format_signal_vrr(reading)),
        ("DSC", _format_signal_dsc(reading)),
        ("Scale", scale),
        ("Driver", reading.driver or _NOT_REPORTED),
        ("Sources", _format_signal_sources(reading)),
        ("Summary", summary),
    ))
    width = max(len(label) for label, _ in rows)
    for label, value in rows:
        print(f"{label + ':':<{width + 2}}{value}")


@command
def cmd_signal(args: argparse.Namespace) -> int:
    """Show live negotiated display signal telemetry for one or all DRM connectors."""
    signal_kwargs: dict[str, Any] = {}
    drm_base = getattr(args, "drm_base", None)
    if drm_base is not None:
        signal_kwargs["drm_base"] = drm_base
    if getattr(args, "debug_base", None) is not None:
        signal_kwargs["debug_base"] = args.debug_base

    connector = getattr(args, "connector", None)
    if connector is not None:
        validate_connector(connector)
        reading = _signal.read_live_signal(connector, **signal_kwargs)
        identity = _signal_edid_identity(connector, drm_base=drm_base, connected=reading.connected)
        if json_requested(args):
            emit({**reading.to_dict(), **identity})
        else:
            _print_signal_detail(reading, identity)
        return EX_OK

    readings = _signal.read_all_live_signals(**signal_kwargs)
    if json_requested(args):
        emit({
            "signals": [
                {
                    **reading.to_dict(),
                    **_signal_edid_identity(reading.connector, drm_base=drm_base, connected=reading.connected),
                }
                for reading in readings
            ],
        })
    else:
        print(_signal.format_signal_table(readings))
    return EX_OK


_DIAGNOSE_MIN_DIM = 1
_DIAGNOSE_MAX_DIM = 16384
_DIAGNOSE_MIN_HZ = 1.0
_DIAGNOSE_MAX_HZ = 1000.0
_DIAGNOSE_MODE_RE = re.compile(r"\A(\d{1,5})x(\d{1,5})@(\d{1,4}(?:\.\d{1,6})?)\Z", re.ASCII)


def _parse_diagnose_mode(spec: str | None) -> tuple[int | None, int | None, float | None]:
    if spec is None:
        return None, None, None
    match = _DIAGNOSE_MODE_RE.fullmatch(spec)
    if match is None:
        raise UsageError(f"Invalid --mode {spec!r}. Expected WxH@HZ, for example 3840x2160@144.")
    try:
        width = int(match.group(1))
        height = int(match.group(2))
        refresh_hz = float(match.group(3))
    except ValueError as exc:
        raise UsageError(f"Invalid --mode {spec!r}. Expected WxH@HZ, for example 3840x2160@144.") from exc
    if (
        not (_DIAGNOSE_MIN_DIM <= width <= _DIAGNOSE_MAX_DIM)
        or not (_DIAGNOSE_MIN_DIM <= height <= _DIAGNOSE_MAX_DIM)
        or not math.isfinite(refresh_hz)
        or not (_DIAGNOSE_MIN_HZ <= refresh_hz <= _DIAGNOSE_MAX_HZ)
    ):
        raise UsageError(
            f"Invalid --mode {spec!r}. Width and height must be between {_DIAGNOSE_MIN_DIM} and "
            f"{_DIAGNOSE_MAX_DIM}, and refresh rate must be between {_DIAGNOSE_MIN_HZ:g} and "
            f"{_DIAGNOSE_MAX_HZ:g} Hz."
        )
    return width, height, refresh_hz


def _safe_read_live_signal(
    connector: str,
    signal_kwargs: dict[str, Any],
) -> _signal.SignalReading | None:
    try:
        return _signal.read_live_signal(connector, **signal_kwargs)
    except Exception:
        logger.debug("Live signal telemetry unavailable for %s", connector, exc_info=True)
        return None


def _is_drm_connector_name(value: str) -> bool:
    """Return True when value is a bare DRM connector name rather than a filesystem path."""
    if not value or "/" in value or "\\" in value or value.startswith("."):
        return False
    try:
        validate_connector(value)
    except ValueError:
        return False
    return True


def _connector_sort_key(name: str) -> tuple[int, int, str, int, str]:
    match = _CONNECTOR_RE.match(name)
    if match is None:
        return (1, 0, name, 0, name)
    return (0, int(match.group(1)), str(match.group(2)), int(match.group(3)), name)


def _connector_enabled_state(connector: str, *, drm_base: str | None = None) -> bool | None:
    """Best-effort read of sysfs enabled state: True ('enabled'), False ('disabled'), or None."""
    path = Path(system._DRM if drm_base is None else drm_base) / connector / "enabled"
    try:
        with path.open("rb") as stream:
            raw = stream.read(64)
    except OSError:
        return None
    value = raw.decode("ascii", errors="replace").strip().lower()
    if value == "enabled":
        return True
    if value == "disabled":
        return False
    return None


def _select_diagnose_connector(
    *,
    drm_base: str | None = None,
    quiet: bool = False,
) -> tuple[str, bytes]:
    connectors = (
        system.list_drm_connectors(drm_base=drm_base)
        if drm_base is not None
        else system.list_drm_connectors()
    )
    candidates: list[tuple[int, str, bytes]] = []
    connected_errors: list[tuple[str, Exception]] = []
    status_errors: list[tuple[str, Exception]] = []

    for name in sorted(connectors, key=_connector_sort_key):
        if extract_connector_suffix(name).startswith("Writeback-"):
            continue
        try:
            connected = (
                system.connector_connected(name, drm_base=drm_base)
                if drm_base is not None
                else system.connector_connected(name)
            )
        except (OSError, ValueError) as exc:
            status_errors.append((name, exc))
            continue
        if not connected:
            continue
        try:
            raw = (
                read_drm_edid(name, drm_base=drm_base)
                if drm_base is not None
                else read_drm_edid(name)
            )
            parse_edid(raw)
        except (OSError, ValueError) as exc:
            connected_errors.append((name, exc))
            continue
        enabled = _connector_enabled_state(name, drm_base=drm_base)
        rank = 0 if enabled is True else (1 if enabled is None else 2)
        candidates.append((rank, name, raw))

    if candidates:
        candidates.sort(key=lambda item: (item[0], _connector_sort_key(item[1])))
        best_rank, chosen, chosen_raw = candidates[0]
        skipped = [name for rank, name, _ in candidates[1:] if rank == best_rank]
        if skipped and not quiet and sys.stderr is not None:
            print(
                f"Note: Multiple connected displays found; diagnosing {chosen} "
                f"(skipped: {', '.join(skipped)}). Pass a connector name to diagnose another display.",
                file=sys.stderr,
            )
        return chosen, chosen_raw

    errors = connected_errors or status_errors
    if errors:
        details = "; ".join(
            f"{name}: {' '.join(str(exc).split()) or type(exc).__name__}"
            for name, exc in errors
        )
        msg = f"No connected display with a readable EDID found ({details}). Pass a connector name or EDID file path."
        if any(isinstance(exc, PermissionError) for _, exc in errors):
            raise PermissionError(msg)
        if any(isinstance(exc, ValueError) for _, exc in errors):
            raise ValueError(msg)
        if all(isinstance(exc, FileNotFoundError) for _, exc in errors):
            raise FileNotFoundError(msg)
        raise OSError(msg)

    raise FileNotFoundError("No connected display with a readable EDID found. Pass a connector name or EDID file path.")


@command
def cmd_diagnose(args: argparse.Namespace) -> int:
    """Analyze EDID, kernel mode pruning, and active link bottlenecks."""
    tw, th, thz = _parse_diagnose_mode(getattr(args, "mode", None))
    raw_bpc = getattr(args, "bpc", 8)
    target_bpc = 8 if raw_bpc is None else int(raw_bpc)
    input_format = str(getattr(args, "input_format", None) or "auto")
    signal_kwargs: dict[str, Any] = {}
    raw_drm_base = getattr(args, "drm_base", None)
    drm_base: str | None = None if raw_drm_base is None else str(raw_drm_base)
    if drm_base is not None:
        signal_kwargs["drm_base"] = drm_base
    if getattr(args, "debug_base", None) is not None:
        signal_kwargs["debug_base"] = args.debug_base

    raw_target = getattr(args, "target", None)
    target: str | None = None if raw_target is None else str(raw_target)
    connector: str | None = None
    signal: _signal.SignalReading | None = None
    if target is None:
        if input_format != "auto":
            raise UsageError("--input-format applies only to offline EDID files, not live DRM connectors.")
        connector, raw = _select_diagnose_connector(drm_base=drm_base, quiet=json_requested(args))
        edid = parse_edid(raw)
        signal = _safe_read_live_signal(connector, signal_kwargs)
    elif not target:
        raise UsageError("Target must be a DRM connector name or EDID file path.")
    elif _is_drm_connector_name(target):
        if input_format != "auto":
            raise UsageError(
                f"--input-format applies only to offline EDID files, not live DRM connector {target!r}. "
                f"Use './{target}' to read a local file."
            )
        connector = target
        raw = read_drm_edid(target, drm_base=drm_base) if drm_base is not None else read_drm_edid(target)
        edid = parse_edid(raw)
        signal = _safe_read_live_signal(target, signal_kwargs)
    else:
        try:
            edid = load_document(target, input_format, profiles={})
        except FileNotFoundError as exc:
            if (
                input_format == "auto"
                and "/" not in target
                and "\\" not in target
                and not target.startswith(".")
                and "." not in target
            ):
                raise FileNotFoundError(
                    errno.ENOENT,
                    f"EDID file not found and {target!r} is not a valid DRM connector name "
                    "(expected format like 'card0-HDMI-A-1'; run 'edid-wizard list' to see connectors)",
                    target,
                ) from exc
            raise

    kernel_modes = (
        signal.kernel_modes
        if signal is not None and (signal.kernel_modes or signal.kernel_modes_present)
        else None
    )
    report = analyze_connector_bottlenecks(
        edid,
        connector=connector,
        signal=signal,
        kernel_modes=kernel_modes,
        target_width=tw,
        target_height=th,
        target_hz=thz,
        target_bpc=target_bpc,
    )
    if json_requested(args):
        emit(report.to_dict())
    else:
        print(format_bottleneck_report(report))
    return EX_OK


def _polkit_options(args: argparse.Namespace) -> dict[str, Any]:
    options: dict[str, Any] = {}
    policy_dir = getattr(args, "policy_dir", None)
    if policy_dir is not None:
        options["policy_dir"] = policy_dir
    libexec_dir = getattr(args, "libexec_dir", None)
    if libexec_dir is not None:
        options["libexec_dir"] = libexec_dir
    return options


def _print_polkit_result(result: _polkit.PolkitInstallResult) -> None:
    if result.action == "install":
        if result.dry_run:
            action_label = "Preview (would install)" if result.changed else "Preview (already up to date)"
        else:
            action_label = "Installed" if result.changed else "Installed (already up to date)"
    elif result.dry_run:
        action_label = "Preview (would uninstall)" if result.changed else "Preview (nothing to remove)"
    else:
        action_label = "Uninstalled" if result.changed else "Uninstalled (nothing to remove)"

    print(f"Action:         {action_label}")
    print(f"Policy path:    {result.policy_path}")
    print(f"Live helper:    {result.live_helper_path}")
    print(f"Persist helper: {result.persist_helper_path}")
    if result.python_path:
        print(f"Python:         {result.python_path}")
    if result.dry_run:
        print("No files were modified. Re-run with --confirm to apply.")


@command
def cmd_install_polkit(args: argparse.Namespace) -> int:
    """Preview or install scoped Polkit policy and helper wrappers."""
    dry_run = bool(getattr(args, "dry_run", False))
    confirm = bool(getattr(args, "confirm", False))
    if dry_run == confirm:
        raise UsageError("Specify either --dry-run to preview or --confirm to install Polkit integration.")
    result = _polkit.install_polkit(confirm=confirm, dry_run=dry_run, **_polkit_options(args))
    if json_requested(args):
        emit(result.to_dict())
    else:
        _print_polkit_result(result)
    return EX_OK


@command
def cmd_uninstall_polkit(args: argparse.Namespace) -> int:
    """Preview or remove managed Polkit policy and helper wrappers."""
    dry_run = bool(getattr(args, "dry_run", False))
    confirm = bool(getattr(args, "confirm", False))
    if dry_run == confirm:
        raise UsageError("Specify either --dry-run to preview or --confirm to uninstall Polkit integration.")
    result = _polkit.uninstall_polkit(confirm=confirm, dry_run=dry_run, **_polkit_options(args))
    if json_requested(args):
        emit(result.to_dict())
    else:
        _print_polkit_result(result)
    return EX_OK
