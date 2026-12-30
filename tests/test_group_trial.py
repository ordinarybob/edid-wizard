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
from edid_wizard._cli_common import EX_DATAERR, EX_GENERIC, EX_IOERR, EX_NOPERM, EX_OK, EX_USAGE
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

    def after_scan(target, expected, **kwargs):
        detect(target, expected, **kwargs)
        if when == "peer-scan" and target.connector == HDMI:
            live.force.write_bytes(b"on\n")

    monkeypatch.setattr(system, "load_override_snapshot", after_backup)
    monkeypatch.setattr(system._Endpoint, "detect", after_scan)
    with pytest.raises(ValueError, match="forced"), system.write_group_trial(edits, confirm=True, **device.options):
        pytest.fail("A forced display cannot enter a group trial")
    assert device.commands == ([] if when == "backup" else [edits[0].candidate, edits[0].original])
    assert live.notices == ([] if when == "backup" else [HDMI, HDMI])
    _check(device, edits, active=False)


@pytest.mark.parametrize("phase", ["keep", "exit"])
def test_group_trial_rechecks_force_on_an_unchanged_peer(live, edits, phase):
    device = live.device
    hdmi, dp = edits
    unchanged = replace(hdmi, candidate=hdmi.original)
    force = device.node(HDMI).with_name("force")
    trial = system.write_group_trial([unchanged, dp], confirm=True, **device.options)
    with pytest.raises(ValueError, match="forced"), trial as (_, keep):
        assert live.notices == [HDMI, DP]
        if phase == "exit":
            keep()
        force.write_bytes(b"on\n")
        if phase == "keep":
            keep()
            pytest.fail("Confirmed a forced peer")
    assert force.read_bytes() == b"on\n" and live.notices == [HDMI, DP, DP]
    assert device.commands == [dp.candidate, b"reset", device.previous]
    _check(device, edits, active=False)


@pytest.mark.parametrize("change", ["staged", "mirror", "foreign", "unknown", "status"])
def test_group_trial_handles_indirect_activation_before_the_next_write(live, edits, monkeypatch, change):
    device = live.device
    hdmi, dp = edits
    detect = system._Endpoint.detect
    foreign = _change(device.original, step=3)
    unknown = _change(device.original, index=12)
    dp_writes = []

    def affect_peer(target, expected, **kwargs):
        detect(target, expected, **kwargs)
        if target.connector == HDMI and expected == hdmi.candidate:
            live.active.write_bytes(unknown if change == "unknown" else device.previous)
            if change == "foreign":
                device.node().write_bytes(foreign)
            elif change == "status":
                live.status.rename(live.status.with_name("old"))
                live.status.write_bytes(b"connected\n")

    def program(fd, payload):
        device.program(fd, payload)
        if os.path.samestat(os.fstat(fd), device.node().stat()):
            dp_writes.append((payload, live.notices.count(DP)))
            if payload == b"reset" and change == "mirror":
                live.active.write_bytes(device.original)

    monkeypatch.setattr(system._Endpoint, "detect", affect_peer)
    monkeypatch.setattr(system, "_write_once", program)
    unsafe = change in ("foreign", "unknown", "status")
    error = system.OverrideRollbackError if unsafe else ValueError
    trial = system.write_group_trial(edits, confirm=True, **device.options)
    with pytest.raises(error) as caught, trial:
        pytest.fail("A peer changed before its reviewed edit was applied")
    assert dp.candidate not in device.commands and live.notices.count(HDMI) == 2
    assert (device.drm / HDMI / "edid").read_bytes() == device.node(HDMI).read_bytes() == hdmi.original
    if unsafe:
        assert DP in str(caught.value) and not dp_writes and DP not in live.notices
        assert device.node().read_bytes() == (foreign if change == "foreign" else device.previous)
        assert live.active.read_bytes() == (unknown if change == "unknown" else device.previous)
    else:
        assert dp_writes == [(b"reset", 0), (device.previous, 1)] and live.notices.count(DP) == 1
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


def _reprobe_pair(device):
    return tuple(system.review_reprobe(name, **device.options) for name in (HDMI, DP))


@pytest.mark.parametrize("staged", [(), (HDMI,), (DP,), (HDMI, DP)])
def test_group_reprobe_scans_in_order_and_archives_only_staged_slots(live, staged, monkeypatch):
    device = live.device
    slots = {name: device.candidate if name == HDMI else device.previous for name in staged}
    for name, payload in slots.items():
        device.node(name).write_bytes(payload)
    if DP not in slots:
        live.active.write_bytes(b"")
    elif HDMI in slots:
        live.active.write_bytes(slots[DP])  # Already active, still needs exactly one scan.
    reviews = _reprobe_pair(device)
    originals = {item.connector: item.current.original for item in reviews}
    detect = system._Endpoint.detect

    def inspect_backups(target, *args, **kwargs):
        if not live.notices:
            paths = dict(list_backups(str(device.backup)))
            assert set(paths) == set(staged)
            for name, path in paths.items():
                snapshot = system.load_override_snapshot(path)
                assert snapshot.connector == name and snapshot.original == originals[name]
                assert snapshot.applied == snapshot.previous == slots[name] and snapshot.activate
        detect(target, *args, **kwargs)

    monkeypatch.setattr(system._Endpoint, "detect", inspect_backups)
    with system.reprobe_group(reviews, confirm=True, **device.options) as (after, snapshots, keep):
        assert live.notices == [HDMI, DP] and not device.commands
        assert tuple(item.connector for item in snapshots) == staged
        for name, status in zip((HDMI, DP), after, strict=True):
            assert status.connected and status.active is (name in slots)
            assert status.override == slots.get(name) and status.original == slots.get(name, device.original)
        if staged:
            keep()
    assert live.notices == [HDMI, DP] and not device.commands
    assert device.backup.exists() is bool(staged)
    for name in (HDMI, DP):
        assert device.node(name).read_bytes() == slots.get(name, b"")
        assert (device.drm / name / "edid").read_bytes() == slots.get(name, device.original)


def test_group_reprobe_checks_members_confirmation_and_privilege(live, monkeypatch):
    device = live.device
    reviews = _reprobe_pair(device)
    too_many = tuple(replace(reviews[0], connector=f"card0-DP-{n}") for n in range(1, 18))
    for invalid in ((), (reviews[0], reviews[1].current), reviews[:1], (reviews[0], reviews[0]), too_many):
        with pytest.raises(ValueError), system.reprobe_group(invalid, confirm=True, **device.options):
            pytest.fail("Accepted an invalid reprobe group")
    with pytest.raises(ValueError), system.reprobe_group(reviews, **device.options):
        pytest.fail("Scanned without confirmation")
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    with pytest.raises(PermissionError), system.reprobe_group(reviews, confirm=True, **device.options):
        pytest.fail("Scanned without privilege")
    assert not device.backup.exists() and not live.notices and not device.commands


def test_staged_scan_review_cannot_authorize_an_empty_scan_or_a_different_payload(live):
    device = live.device
    device.node().write_bytes(device.previous)
    review = system.review_reprobe(DP, **device.options)
    with pytest.raises(ValueError, match="empty override"):
        system.reprobe_empty(DP, reviewed=review, confirm=True, **device.options)
    with pytest.raises(ValueError, match="exact reviewed"), system.write_trial(
        DP, device.candidate, confirm=True, activate=True, reprobe=review,
        expected_original=device.original, expected_override=device.previous, **device.options,
    ):
        pytest.fail("Applied a different payload under a scan approval")
    assert not device.backup.exists() and not device.commands and not live.notices
    assert device.node().read_bytes() == device.previous and live.active.read_bytes() == device.original


@pytest.mark.parametrize("change", ["status", "endpoint", "force", "disconnect", "slot", "property"])
def test_group_reprobe_checks_every_review_before_backup_or_scan(live, change):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    reviews = _reprobe_pair(device)
    if change in ("status", "endpoint"):
        path = live.status if change == "status" else device.node()
        prior = path.rename(path.with_name("previous-node"))
        path.write_bytes(prior.read_bytes())
    elif change == "force":
        live.force.write_bytes(b"off\n")
    elif change == "disconnect":
        live.status.write_bytes(b"disconnected\n")
    elif change == "slot":
        device.node().write_bytes(device.previous)
    else:
        live.active.write_bytes(device.previous)
    with pytest.raises(ValueError), system.reprobe_group(reviews, confirm=True, **device.options):
        pytest.fail("A stale second member must block the entire scan")
    assert not device.backup.exists() and not live.notices and not device.commands
    assert device.node(HDMI).read_bytes() == device.candidate


@pytest.mark.parametrize("change", ["empty-property", "empty-status", "staged-status"])
def test_group_reprobe_rechecks_the_second_port_after_backup(live, monkeypatch, change):
    device = live.device
    staged = DP if change == "staged-status" else HDMI
    device.node(staged).write_bytes(device.candidate)
    if staged == HDMI:
        live.active.write_bytes(b"")
    reviews = _reprobe_pair(device)
    create = system.create_backup

    def save(raw, connector, directory):
        path = create(raw, connector, directory)
        if change == "empty-property":
            live.active.write_bytes(device.original)
        else:
            live.status.rename(live.status.with_name("old-status"))
            live.status.write_bytes(b"connected\n")
        return path

    monkeypatch.setattr(system, "create_backup", save)
    message = "property changed during the group scan" if change == "empty-property" else "DRM status endpoint changed"
    with pytest.raises(ValueError, match=f"{message}.*{DP}"), system.reprobe_group(
        reviews, confirm=True, **device.options,
    ):
        pytest.fail("A change during backup allowed the first scan")
    (name, path), = list_backups(str(device.backup))
    assert name == staged and system.load_override_snapshot(path).previous == device.candidate
    assert not device.commands and not live.notices and device.node(staged).read_bytes() == device.candidate
    assert not device.node(HDMI if staged == DP else DP).read_bytes()
    assert live.active.read_bytes() == (b"" if change == "empty-status" else device.original)


@pytest.mark.parametrize("operation", ["reprobe", "write"])
@pytest.mark.parametrize("fault", ["second-backup", "first-metadata", "valid-substitution"])
def test_group_verifies_the_complete_backup_set_before_writing_or_scanning(live, monkeypatch, fault, operation):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    device.node().write_bytes(device.previous)
    if operation == "reprobe":
        trial = system.reprobe_group(_reprobe_pair(device), confirm=True, **device.options)
    else:
        edits = [
            system.DisplayEdit(HDMI, device.original, device.previous),
            system.DisplayEdit(DP, device.original, device.candidate),
        ]
        trial = system.write_group_trial(edits, confirm=True, **device.options)
    create = system.create_backup
    attempts = []
    saved = []

    def save(raw, connector, directory):
        attempts.append(connector)
        if saved and fault == "second-backup":
            raise OSError("No space for the second snapshot")
        path = create(raw, connector, directory)
        if saved:
            sidecar = saved[0].with_suffix(".override.json")
            if fault == "valid-substitution":
                first = system.load_override_snapshot(saved[0])
                other = replace(first, previous=device.previous)
                sidecar.write_bytes(system._metadata(other))
                assert system.load_override_snapshot(saved[0]) == other != first
            else:
                sidecar.write_bytes(b"{}")
        saved.append(path)
        return path

    monkeypatch.setattr(system, "create_backup", save)
    with pytest.raises((OSError, ValueError)), trial:
        pytest.fail("An incomplete backup set reached the trial")
    assert sorted(attempts) == [DP, HDMI] and not device.commands and not live.notices
    assert device.node(HDMI).read_bytes() == device.candidate and device.node().read_bytes() == device.previous


@pytest.mark.parametrize("mode", ["single", "mixed", "both-staged"])
def test_reprobe_preserves_concurrent_activation_before_first_detect(live, monkeypatch, mode):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    if mode == "both-staged":
        device.node().write_bytes(device.previous)
    if mode == "single":
        review = system.review_reprobe(HDMI, **device.options)
        trial = system.write_trial(
            HDMI, device.candidate, confirm=True, activate=True, reprobe=review,
            expected_original=device.original, expected_override=device.candidate, **device.options,
        )
    else:
        trial = system.reprobe_group(_reprobe_pair(device), confirm=True, **device.options)
    detect = system._Endpoint.detect
    first = device.drm / HDMI / "edid"

    def activate_elsewhere(target, expected, **kwargs):
        # The staged bytes became active after preflight, before this request issued any command.
        if target.connector == HDMI and expected == device.candidate:
            first.write_bytes(device.candidate)
            if mode == "both-staged":
                live.active.write_bytes(device.previous)
        detect(target, expected, **kwargs)

    monkeypatch.setattr(system._Endpoint, "detect", activate_elsewhere)
    with pytest.raises(ValueError, match="DRM property changed"), trial:
        pytest.fail("A different writer activated the reviewed override before the first scan")
    assert not live.notices and not device.commands
    assert first.read_bytes() == device.node(HDMI).read_bytes() == device.candidate
    assert live.active.read_bytes() == (device.previous if mode == "both-staged" else device.original)
    assert device.node().read_bytes() == (device.previous if mode == "both-staged" else b"")


@pytest.mark.parametrize("staged_first", [False, True])
def test_group_reprobe_preserves_independent_activation_on_an_unscanned_card(live, monkeypatch, staged_first):
    device = live.device
    if staged_first:
        device.node(HDMI).write_bytes(device.candidate)
    other = "card1-DP-1"
    port = device.drm / other
    port.mkdir()
    (port / "status").write_bytes(b"connected\n")
    active = port / "edid"
    active.write_bytes(device.original)
    slot = device.debug / "1" / "DP-1" / "edid_override"
    slot.parent.mkdir(parents=True)
    slot.write_bytes(device.previous)
    slot.with_name("force").write_bytes(b"unspecified\n")
    reviews = tuple(system.review_reprobe(name, **device.options) for name in (HDMI, other))
    detect = system._Endpoint.detect

    def scan(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if len(live.notices) == 1:
            active.write_bytes(device.previous)

    monkeypatch.setattr(system._Endpoint, "detect", scan)
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    with pytest.raises(system.OverrideRollbackError, match=other), trial:
        pytest.fail("A changed peer reached confirmation")
    assert active.read_bytes() == slot.read_bytes() == device.previous
    assert live.notices == ([HDMI, HDMI] if staged_first else [HDMI])
    assert device.commands == ([b"reset", device.candidate] if staged_first else [])
    assert (device.drm / HDMI / "edid").read_bytes() == device.original


@pytest.mark.parametrize("empty_first", [False, True])
@pytest.mark.parametrize("mirror", [False, True])
def test_group_reprobe_interrupted_first_detect_restores_staged_members(live, monkeypatch, empty_first, mirror):
    device = live.device
    staged = DP if empty_first else HDMI
    device.node(staged).write_bytes(device.candidate)
    reviews = _reprobe_pair(device)
    detect = system._Endpoint.detect

    def interrupt(target, *args, **kwargs):
        try:
            detect(target, *args, **kwargs)
        except KeyboardInterrupt:
            # A shared GPU may apply the second slot during the first connector's scan.
            if empty_first:
                live.active.write_bytes(device.candidate)
            raise

    def mirror_reset(fd, payload):
        device.program(fd, payload)
        if payload == b"reset":
            (device.drm / staged / "edid").write_bytes(device.original)
        else:
            assert live.notices == [HDMI, staged]  # Native modes must be detected before restaging.

    if mirror:
        monkeypatch.setattr(system, "_write_once", mirror_reset)
    monkeypatch.setattr(system._Endpoint, "detect", interrupt)
    live.actions.append("interrupt")
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    with pytest.raises(KeyboardInterrupt), trial:
        pytest.fail("An interrupted scan reached confirmation")
    assert live.notices == [HDMI, staged] and device.commands == [b"reset", device.candidate]
    assert device.node(staged).read_bytes() == device.candidate
    assert not device.node(HDMI if empty_first else DP).read_bytes()
    assert live.active.read_bytes() == (device.drm / HDMI / "edid").read_bytes() == device.original


@pytest.mark.parametrize("claimed", [False, True])
def test_group_reprobe_defers_restaging_until_all_shared_scans_finish(live, monkeypatch, claimed):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    device.node(DP).write_bytes(device.previous)
    reviews = _reprobe_pair(device)
    foreign = _change(device.original, step=3)
    detect = system._Endpoint.detect

    def shared_scan(target, expected, **kwargs):
        detect(target, expected, **kwargs)
        # Every scan, including undo, also activates the other connector's current slot.
        peer = DP if target.connector == HDMI else HDMI
        (device.drm / peer / "edid").write_bytes(device.node(peer).read_bytes() or device.original)
        if claimed and target.connector == HDMI and expected is None:
            device.node(DP).write_bytes(foreign)

    monkeypatch.setattr(system._Endpoint, "detect", shared_scan)
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    error = system.OverrideRollbackError if claimed else ValueError
    message = DP if claimed else f"Display changed during preparation for {DP}"
    with pytest.raises(error, match=message), trial:
        pytest.fail("The first scan activated the second staged override before its own scan")
    assert live.notices == [HDMI, DP, HDMI]
    replay = [device.candidate] if claimed else [device.previous, device.candidate]
    assert device.commands == [b"reset", b"reset", *replay]
    assert device.node(DP).read_bytes() == (foreign if claimed else device.previous)
    assert device.node(HDMI).read_bytes() == device.candidate
    assert live.active.read_bytes() == (device.drm / HDMI / "edid").read_bytes() == device.original


@pytest.mark.parametrize("replaced", [False, True])
def test_group_reprobe_requires_staged_adoption_through_the_final_read(live, monkeypatch, replaced):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    reviews = _reprobe_pair(device)
    status = system.override_status
    active = device.drm / HDMI / "edid"

    def lost_activation(name, **options):
        if live.notices == [HDMI] and name == HDMI:
            if replaced:
                device.node(HDMI).write_bytes(device.previous)
            active.write_bytes(device.previous if replaced else device.original)
        return status(name, **options)

    monkeypatch.setattr(system, "override_status", lost_activation)
    error = system.OverrideRollbackError if replaced else ValueError
    message = "newer override" if replaced else "did not become active"
    with pytest.raises(error, match=message), system.reprobe_group(reviews, confirm=True, **device.options):
        pytest.fail("A transient match allowed a second scan")
    assert live.notices == [HDMI] and not device.commands and not device.node().read_bytes()
    assert device.node(HDMI).read_bytes() == (device.previous if replaced else device.candidate)
    assert active.read_bytes() == (device.previous if replaced else device.original)


def test_group_reprobe_rechecks_empty_peer_after_rollback_scan(live, monkeypatch):
    device = live.device
    device.node().write_bytes(device.previous)
    reviews = _reprobe_pair(device)
    peer = device.drm / HDMI / "edid"
    detect = system._Endpoint.detect

    def change_peer(target, expected, **kwargs):
        detect(target, expected, **kwargs)
        if target.connector == DP and expected is None:
            peer.write_bytes(device.candidate)

    monkeypatch.setattr(system._Endpoint, "detect", change_peer)
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    with pytest.raises(ValueError, match=HDMI), trial:
        assert live.notices == [HDMI, DP] and not device.commands
    assert live.notices == [HDMI, DP, DP] and device.commands == [b"reset", device.previous]
    assert peer.read_bytes() == device.candidate and not device.node(HDMI).read_bytes()
    assert device.node().read_bytes() == device.previous and live.active.read_bytes() == device.original


@pytest.mark.parametrize("second_staged", [False, True])
def test_group_reprobe_interruption_after_keep_restores_in_reverse_order(live, second_staged):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    if second_staged:
        device.node().write_bytes(device.previous)
    trial = system.reprobe_group(_reprobe_pair(device), confirm=True, **device.options)
    with pytest.raises(KeyboardInterrupt), trial as (_, snapshots, keep):
        keep()
        snapshots.clear()  # A caller must not be able to discard the rollback records.
        raise KeyboardInterrupt
    assert live.notices == ([HDMI, DP, DP, HDMI] if second_staged else [HDMI, DP, HDMI])
    replay = [device.previous, device.candidate] if second_staged else [device.candidate]
    assert device.commands == [b"reset"] * len(replay) + replay
    assert device.node(HDMI).read_bytes() == device.candidate
    assert device.node().read_bytes() == (device.previous if second_staged else b"")
    assert live.active.read_bytes() == (device.drm / HDMI / "edid").read_bytes() == device.original


@pytest.mark.parametrize("phase", ["before-scan", "after-scan", "keep", "exit"])
def test_group_reprobe_preserves_a_new_override_on_an_empty_peer(live, phase, monkeypatch):
    device = live.device
    empty, staged = (DP, HDMI) if phase == "before-scan" else (HDMI, DP)
    device.node(staged).write_bytes(device.candidate)
    reviews = _reprobe_pair(device)
    detect = system._Endpoint.detect

    def claim(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if phase in ("before-scan", "after-scan") and target.connector == staged and live.notices.count(staged) == 1:
            device.node(empty).write_bytes(device.previous)

    monkeypatch.setattr(system._Endpoint, "detect", claim)
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    with pytest.raises((ValueError, OSError)), trial as (_, _, keep):
        if phase in ("before-scan", "after-scan"):
            pytest.fail("A changed peer reached confirmation")
        if phase == "keep":
            device.node(empty).write_bytes(device.previous)
            keep()
            pytest.fail("Kept a trial with a changed peer")
        keep()
        device.node(empty).write_bytes(device.previous)
    assert live.notices == ([HDMI, HDMI] if phase == "before-scan" else [HDMI, DP, DP])
    assert device.commands == [b"reset", device.candidate]
    assert device.node(empty).read_bytes() == device.previous and device.node(staged).read_bytes() == device.candidate
    assert (device.drm / staged / "edid").read_bytes() == device.original


def test_group_reprobe_reports_replaced_staged_peer_without_overwriting_it(live, monkeypatch):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    reviews = _reprobe_pair(device)
    detect = system._Endpoint.detect

    def claim(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if target.connector == DP:
            device.node(HDMI).write_bytes(device.previous)

    monkeypatch.setattr(system._Endpoint, "detect", claim)
    trial = system.reprobe_group(reviews, confirm=True, **device.options)
    with pytest.raises(system.OverrideRollbackError, match=HDMI) as error, trial:
        pytest.fail("A replaced staged override reached confirmation")
    saved, = error.value.snapshots
    assert saved.connector == HDMI and str(saved.backup_path) in str(error.value)
    assert system.load_override_snapshot(saved.backup_path) == saved
    assert live.notices == [HDMI, DP] and not device.commands
    assert device.node(HDMI).read_bytes() == device.previous and not device.node().read_bytes()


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
    assert main(command) == EX_USAGE
    captured = capsys.readouterr()
    assert "--dry-run to preview" in captured.err and captured.out == ""
    assert main([*command, "--dry-run"]) == EX_OK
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
        ([*command, "--grace", "0"], EX_DATAERR),
        ([*command, "--confirm-word", " "], EX_DATAERR),
        (["write-group", *first], EX_USAGE),
        (["write-group", *first, *first], EX_USAGE),
        (["write-group", *first, *second[:2], first[2], second[3]], EX_DATAERR),
        (["write-group", *first, *second[:3], first[3]], EX_DATAERR),
    ):
        assert main([*invalid, "--confirm"]) == expected
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    assert main([*command, "--confirm"]) == EX_NOPERM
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
    assert main([*command, "--confirm"]) == EX_DATAERR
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
    expected_result = EX_OK if outcome == "keep" else EX_IOERR if outcome == "lost_property" else EX_GENERIC
    assert result == expected_result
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
