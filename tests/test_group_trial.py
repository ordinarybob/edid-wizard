"""Per-display trials and the write-group CLI on private DRM and debugfs trees."""

from __future__ import annotations

import hashlib
import os
import shlex
import sys
from dataclasses import replace
from functools import partial
from types import SimpleNamespace

import pytest

from edid_wizard import system
from edid_wizard._cli_common import EX_GENERIC, EX_OK, EX_USAGE
from edid_wizard.backup import list_backups
from edid_wizard.cli import main
from tests import test_direct_activation
from tests.test_direct_transactions import DP, HDMI, _change

live = test_direct_activation.live


@pytest.fixture
def edits(live):
    device = live.device
    # A previous active override on HDMI, a staged override on DisplayPort.
    # Distinct serials make a crossed input or a broadcast edit detectable.
    hdmi = _change(device.previous, index=12)
    (device.drm / HDMI / "edid").write_bytes(hdmi)
    device.node(HDMI).write_bytes(hdmi)
    device.node(DP).write_bytes(device.previous)
    return [
        system.DisplayEdit(HDMI, hdmi, _change(hdmi)),
        system.DisplayEdit(DP, device.original, device.candidate),
    ]


def _check(device, edits, *, active):
    for edit in edits:
        prior = edit.original if edit.connector == HDMI else device.previous
        assert device.node(edit.connector).read_bytes() == (edit.candidate if active else prior)
        actual = (device.drm / edit.connector / "edid").read_bytes()
        assert actual == (edit.candidate if active else edit.original)


def test_group_requires_explicit_confirmation_and_privilege(live, edits, monkeypatch):
    for flags in ({}, {"confirm": False}, {"confirm": 1}):
        with pytest.raises(ValueError, match="confirm=True"), system.write_group_trial(
            edits, **flags, **live.device.options,
        ):
            pytest.fail("Entered an unauthorized trial")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    with pytest.raises(PermissionError), system.write_group_trial(edits, confirm=True, **live.device.options):
        pytest.fail("Entered an unprivileged trial")
    assert not live.device.backup.exists() and not live.device.commands and not live.notices
    _check(live.device, edits, active=False)


def test_group_rejects_missing_malformed_or_crossed_bindings_before_backup(live, edits):
    hdmi, dp = edits
    for invalid in (
        [], [hdmi], [dp, dp], [hdmi, None], [hdmi, replace(dp, original=None)],
        [hdmi, replace(dp, original=b"")], [hdmi, replace(dp, candidate=b"")],
        [hdmi, replace(dp, connector="../DP-1")], [hdmi, replace(dp, candidate=hdmi.candidate)],
    ):
        with pytest.raises(ValueError), system.write_group_trial(invalid, confirm=True, **live.device.options):
            pytest.fail("Entered a trial with an invalid binding")
    assert not live.device.backup.exists() and not live.device.commands and not live.notices
    _check(live.device, edits, active=False)


@pytest.mark.parametrize("refusal", ["changed", "forced", "disconnected", "damaged", "backup"])
def test_second_preflight_refusal_prevents_any_commands(live, edits, monkeypatch, refusal):
    device = live.device
    if refusal == "changed":
        live.active.write_bytes(device.previous)
    elif refusal == "forced":
        live.force.write_bytes(b"off\n")
    elif refusal == "disconnected":
        live.status.write_bytes(b"disconnected\n")
    elif refusal == "damaged":
        device.node().write_bytes(b"damaged")
    else:
        save = system.create_backup

        def only_first(raw, connector, directory):
            if connector == DP:
                raise OSError("No space for second backup")
            return save(raw, connector, directory)

        monkeypatch.setattr(system, "create_backup", only_first)
    before = [device.node(edit.connector).read_bytes() for edit in edits]
    with pytest.raises((ValueError, OSError)), system.write_group_trial(edits, confirm=True, **device.options):
        pytest.fail("A failed preflight must not reach the trial")
    assert [device.node(edit.connector).read_bytes() for edit in edits] == before
    assert not device.commands and not live.notices


@pytest.mark.parametrize("when", ["backup", "peer-scan"])
def test_group_checks_force_before_first_command_and_at_each_target(live, edits, monkeypatch, when):
    device = live.device
    load = system.load_override_snapshot
    detect = system._Endpoint.detect

    def after_backup(path):
        saved = load(path)
        if when == "backup" and saved.connector == DP:
            live.force.write_bytes(b"on\n")
        return saved

    def after_scan(target, expected):
        detect(target, expected)
        if when == "peer-scan" and target.connector == HDMI:
            live.force.write_bytes(b"on\n")

    monkeypatch.setattr(system, "load_override_snapshot", after_backup)
    monkeypatch.setattr(system._Endpoint, "detect", after_scan)
    with pytest.raises(ValueError, match="forced"), system.write_group_trial(edits, confirm=True, **device.options):
        pytest.fail("A forced display cannot enter a group trial")
    assert device.commands == ([] if when == "backup" else [edits[0].candidate, edits[0].original])
    assert live.notices == ([] if when == "backup" else [HDMI, HDMI])
    _check(device, edits, active=False)


@pytest.mark.parametrize("group", [False, True])
@pytest.mark.parametrize("expected_empty", [False, True])
def test_bound_slot_mismatch_refuses_every_backup(live, edits, group, expected_empty):
    device = live.device
    expected = b"" if expected_empty else device.previous
    actual = device.previous if expected_empty else b""
    device.node().write_bytes(actual)
    hdmi, dp = edits
    if group:
        request = [replace(hdmi, expected_override=hdmi.original), replace(dp, expected_override=expected)]
        trial = system.write_group_trial(request, confirm=True, **device.options)
    else:
        trial = system.write_trial(
            DP, dp.candidate, expected_override=expected, confirm=True, activate=True, **device.options,
        )
    with pytest.raises(ValueError, match="override"), trial:
        pytest.fail("The staged override changed after review")
    assert not device.backup.exists() and not device.commands and not live.notices
    assert device.node().read_bytes() == actual and device.node(HDMI).read_bytes() == hdmi.original


@pytest.mark.parametrize("staged_match", [False, True])
@pytest.mark.parametrize("retain", [False, True])
def test_distinct_candidates_restore_independent_states_and_backups(live, edits, monkeypatch, staged_match, retain):
    device = live.device
    if staged_match:
        device.previous = edits[1].candidate
        device.node(DP).write_bytes(device.previous)

    def verify_before_first_send(fd, raw):
        if not device.commands:
            backups = dict(list_backups(str(device.backup)))
            assert set(backups) == {DP, HDMI}
            for edit in edits:
                saved = system.load_override_snapshot(backups[edit.connector])
                assert saved.original == edit.original and saved.applied == edit.candidate and saved.activate
        device.program(fd, raw)

    monkeypatch.setattr(system, "_write_once", verify_before_first_send)
    with system.write_group_trial(edits, confirm=True, **device.options) as (snapshots, keep):
        assert [item.connector for item in snapshots] == [HDMI, DP]
        assert [item.previous for item in snapshots] == [edits[0].original, device.previous]
        assert live.notices == [HDMI, DP]
        _check(device, edits, active=True)
        if retain:
            keep()
    _check(device, edits, active=retain)
    if retain:
        assert live.notices == [HDMI, DP]
        for snapshot in reversed(snapshots):
            recovery = system.load_override_snapshot(snapshot.backup_path)
            system.restore_override(recovery, confirm=True, **device.options)
    assert live.notices == [HDMI, DP, DP, HDMI]
    _check(device, edits, active=False)


@pytest.mark.parametrize("failure", ["late_exception", "inactive_after_keep", "inactive_before_keep"])
def test_keep_is_conditional_until_group_exits_cleanly(live, edits, failure):
    device = live.device
    error = BrokenPipeError if failure == "late_exception" else OSError
    with pytest.raises(error), system.write_group_trial(edits, confirm=True, **device.options) as (snapshots, keep):
        # The caller can consume its list without removing devices from rollback.
        snapshots.clear()
        if failure == "inactive_before_keep":
            live.active.write_bytes(device.original)
        keep()
        if failure == "inactive_before_keep":
            pytest.fail("Confirmed an inactive display")
        if failure == "late_exception":
            raise BrokenPipeError("Output closed after confirmation")
        live.active.write_bytes(device.original)
    _check(device, edits, active=False)


@pytest.mark.skipif(os.name != "posix", reason="Linux flock on each active connector")
def test_group_locks_every_target_until_compensation_finishes(live, edits):
    device = live.device
    with system.write_group_trial(edits, confirm=True, **device.options):
        for edit in edits:
            with pytest.raises(ValueError, match="Another operation"):
                system.reset_override(edit.connector, confirm=True, **device.options)
        _check(device, edits, active=True)
    _check(device, edits, active=False)
    with system.write_group_trial(edits, confirm=True, **device.options):
        _check(device, edits, active=True)
    _check(device, edits, active=False)


@pytest.fixture
def command(live, edits, monkeypatch, tmp_path):
    device = live.device
    read = partial(system.read_edid_from_drm, drm_base=str(device.drm))
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    monkeypatch.setattr(system, "override_status", partial(system.override_status, **device.options))
    monkeypatch.setattr(system, "write_group_trial", partial(system.write_group_trial, **device.options))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    args = ["write-group"]
    for edit in edits:
        original = tmp_path / f"{edit.connector} original.bin"
        candidate = tmp_path / f"{edit.connector} candidate.bin"
        original.write_bytes(edit.original)
        candidate.write_bytes(edit.candidate)
        args.extend(["--display", edit.connector, str(original), str(candidate)])
    return args


def test_cli_default_preview_and_unprivileged_dry_run_are_read_only(command, live, edits, monkeypatch, capsys):
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(sys, "stdin", None)
    for flags, expected in [([], EX_GENERIC), (["--dry-run"], EX_OK)]:
        assert main([*command, *flags]) == expected
        output = capsys.readouterr().out
        for edit in edits:
            assert edit.connector in output
            assert hashlib.sha256(edit.original).hexdigest() in output
            assert hashlib.sha256(edit.candidate).hexdigest() in output
        assert "30s" in output
    assert not live.device.commands and not live.notices and not live.device.backup.exists()
    _check(live.device, edits, active=False)


def test_cli_refusals_precede_every_backup_or_write(command, live, edits, monkeypatch):
    first, second = command[1:5], command[5:]
    for invalid, expected in (
        ([*command, "--dry-run"], EX_USAGE),
        ([*command, "--grace", "0"], EX_GENERIC),
        ([*command, "--confirm-word", " "], EX_GENERIC),
        (["write-group", *first], EX_USAGE),
        (["write-group", *first, *first], EX_USAGE),
        (["write-group", *first, *second[:2], first[2], second[3]], EX_GENERIC),
        (["write-group", *first, *second[:3], first[3]], EX_GENERIC),
    ):
        assert main([*invalid, "--confirm"]) == expected
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert main([*command, "--confirm"]) == EX_GENERIC
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert main([*command, "--confirm"]) == EX_USAGE
    assert not live.device.commands and not live.notices and not live.device.backup.exists()
    _check(live.device, edits, active=False)


def test_cli_rechecks_the_bound_original_under_lock_before_writing(command, live, monkeypatch):
    write = system.write_group_trial

    def changed_after_read(*args, **kwargs):
        live.active.write_bytes(live.device.previous)
        return write(*args, **kwargs)

    monkeypatch.setattr(system, "write_group_trial", changed_after_read)
    monkeypatch.setattr(system, "await_confirmation", lambda *_: pytest.fail("Prompted after a stale read"))
    assert main([*command, "--confirm"]) == EX_GENERIC
    assert not live.device.commands and not live.notices


@pytest.mark.parametrize("outcome", ["keep", "timeout", "interrupt", "lost_property"])
def test_cli_one_timed_prompt_and_independent_recovery(command, live, edits, monkeypatch, tmp_path, capsys, outcome):
    device = live.device
    prompts = []
    directory = tmp_path / "group backups"

    def decide(seconds, word):
        prompts.append((seconds, word))
        _check(device, edits, active=True)
        if outcome == "interrupt":
            raise KeyboardInterrupt
        if outcome == "lost_property":
            live.active.write_bytes(device.original)
        return outcome != "timeout"

    monkeypatch.setattr(system, "await_confirmation", decide)
    result = main([*command, "--confirm", "--grace", "9", "--confirm-word", "OK", "--backup-dir", str(directory)])
    assert result == (EX_OK if outcome == "keep" else EX_GENERIC)
    assert prompts == [(9, "OK")]
    output = capsys.readouterr().out
    assert output.count("Check every picture") == 1 and "9s" in output and "'OK'" in output
    assert ("Verified the active EDIDs" in output) == (outcome == "keep")
    backups = dict(list_backups(str(directory)))
    assert set(backups) == {DP, HDMI} and not device.backup.exists()
    for edit in edits:
        path = backups[edit.connector]
        preview = f"restore-override {shlex.quote(str(path))} --dry-run"
        undo = f"restore-override {shlex.quote(str(path))} --confirm"
        assert preview in output and undo in output and output.index(preview) < output.index(undo)
        assert "--review-sha256" in output
        assert system.load_override_snapshot(path).applied == edit.candidate
    _check(device, edits, active=outcome == "keep")


@pytest.mark.skipif(os.name != "posix", reason="POSIX terminal input and select timeout")
@pytest.mark.parametrize("line", [b"KEEP\n", b"KEEP extra\n", None])
def test_cli_reads_one_complete_line_under_one_deadline(command, live, edits, monkeypatch, line):
    reader, writer = os.pipe()
    try:
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True, fileno=lambda: reader))
        if line is not None:
            os.write(writer, line)
        result = main([*command, "--confirm", "--grace", "1"])
        assert result == (EX_OK if line == b"KEEP\n" else EX_GENERIC)
        assert os.get_blocking(reader)
        _check(live.device, edits, active=line == b"KEEP\n")
    finally:
        os.close(reader)
        os.close(writer)
