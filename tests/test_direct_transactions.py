"""Exercise the Linux override protocol against temporary, instrumented endpoints."""

from __future__ import annotations

import os
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import system
from edid_wizard.backup import create_backup, list_backups
from edid_wizard.editor import review_document
from tests.test_displayport import _port

DP = "card0-DP-1"
HDMI = "card0-HDMI-A-1"


def _change(original: bytes, index: int = 23, step: int = 1) -> bytes:
    data = bytearray(original)
    data[index] = (data[index] + step) % 256
    data[127] = (-sum(data[:127])) % 256
    return bytes(data)


class Device:
    """Simulate the kernel's single-command semantics and independent DRM property."""

    def __init__(self, root: Path, original: bytes):
        self.drm = root / "drm"
        self.debug = root / "dri"
        self.backup = root / "backups"
        self.options = {"drm_base": str(self.drm), "debug_base": str(self.debug)}
        self.original = original
        self.candidate = _change(original)
        self.previous = _change(original, step=2)
        self.commands: list[bytes] = []
        for name in (DP, HDMI):
            (self.drm / name).mkdir(parents=True)
            (self.drm / name / "status").write_bytes(b"connected\n")
            (self.drm / name / "edid").write_bytes(self.original)
            self.node(name).parent.mkdir(parents=True)
            self.node(name).touch()

    def node(self, name=DP):
        return self.debug / "0" / name[6:] / "edid_override"

    def program(self, fd, payload):
        self.commands.append(payload)
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        if payload != b"reset":
            assert os.write(fd, payload) == len(payload)

    def apply(self, **extra):
        return system.write_edid_to_drm(DP, self.candidate, confirm=True, **self.options, **extra)


@pytest.fixture
def device(tmp_path, monkeypatch, lg_g4_raw):
    target = Device(tmp_path, lg_g4_raw)
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(target.backup))
    if os.name != "posix":
        monkeypatch.setattr(system, "_lock", lambda fd: None)
    monkeypatch.setattr(system, "_write_once", target.program)
    return target


@pytest.mark.parametrize("activate", [False, True])
def test_dsc_only_timing_can_be_exported_but_not_staged_or_applied(device, activate):
    port = "3a0292 81 00 0a 0f"
    device.original = _port(port, flags=9, split=True)
    device.candidate = _port(port, flags=1, split=True)
    (device.drm / DP / "edid").write_bytes(device.original)

    issue = "only with DSC pass-through"
    review = review_document(device.original, device.candidate)
    assert review["valid_export"] and not review["can_activate"]
    assert any(issue in error for error in review["activation_errors"])
    with pytest.raises(ValueError, match=issue):
        device.apply(activate=activate)
    assert not device.commands and not device.backup.exists()


@pytest.mark.parametrize("initial", ["absent", "same", "different"])
def test_prior_override_is_independent_of_drm_property(device, initial):
    before = {"absent": None, "same": device.original, "different": device.previous}[initial]
    device.node().write_bytes(before or b"")
    snapshot = device.apply(expected_original=device.original)
    assert snapshot.previous == before
    assert snapshot.original == device.original
    assert snapshot.applied == device.candidate
    assert device.node().read_bytes() == device.candidate
    status = system.override_status(DP, **device.options)
    assert status.connected and not status.active
    assert status.original == device.original and status.override == device.candidate
    (device.drm / DP / "edid").write_bytes(device.candidate)
    assert system.override_status(DP, **device.options).active

    # A matching label with a newer timestamp must never be used for undo.
    competitor = create_backup(device.previous, DP, str(device.backup))
    os.utime(competitor, (2_000_000_000, 2_000_000_000))
    recovered = system.load_override_snapshot(snapshot.backup_path)
    assert recovered == snapshot
    system.restore_override(recovered, confirm=True, **device.options)
    assert device.commands == [device.candidate, before or b"reset"]
    assert device.node().read_bytes() == (before or b"")
    system.restore_override(recovered, confirm=True, **device.options)
    assert len(device.commands) == 2


@pytest.mark.parametrize("present", [False, True])
def test_empty_edid_status_is_diagnostic_only(device, present):
    active = device.drm / DP / "edid"
    active.write_bytes(b"")
    override = device.previous if present else None
    device.node().write_bytes(override or b"")
    with pytest.raises(system._EmptyEdid):
        system.override_status(DP, **device.options)
    with pytest.raises(ValueError, match="allow_empty"):
        system.override_status(DP, allow_empty=1, **device.options)
    status = system.override_status(DP, allow_empty=True, **device.options)
    assert status.connected and status.original == b"" and status.override == override
    assert not status.active and status.activation_issue and "empty EDID" in status.activation_issue
    assert not active.read_bytes() and device.node().read_bytes() == (override or b"")
    assert not device.commands and not device.backup.exists()


@pytest.mark.parametrize("change", ["property", "hotplug", "override", "endpoint"])
def test_empty_edid_status_rechecks_both_endpoints(device, monkeypatch, change):
    active = device.drm / DP / "edid"
    active.write_bytes(b"")
    slot = device.node()
    read = system._read_file
    changed = False

    def observe(path, limit):
        nonlocal changed
        data = read(path, limit)
        if path == slot and not changed:
            changed = True
            if change == "property":
                active.write_bytes(device.original)
            elif change == "hotplug":
                active.with_name("status").write_bytes(b"disconnected\n")
            elif change == "override":
                slot.write_bytes(device.previous)
            else:
                slot.rename(slot.with_name("old-slot"))
                slot.write_bytes(data)
        return data

    monkeypatch.setattr(system, "_read_file", observe)
    with pytest.raises(ValueError, match="changed"):
        system.override_status(DP, allow_empty=True, **device.options)
    assert changed and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.parametrize("initial", ["empty", "matching"])
def test_status_rechecks_slot_after_second_display_read(device, monkeypatch, connected, initial):
    status = device.drm / DP / "status"
    if not connected:
        status.write_bytes(b"disconnected\n")
    slot = device.node()
    if initial == "matching":
        slot.write_bytes(device.original)
    read = system._read_file
    checked_slot = False

    def stage(path, limit):
        nonlocal checked_slot
        data = read(path, limit)
        if path == slot:
            checked_slot = True
        elif checked_slot and path == status:
            slot.write_bytes(device.previous)
        return data

    monkeypatch.setattr(system, "_read_file", stage)
    with pytest.raises(ValueError, match="Override changed"):
        system.override_status(DP, **device.options)
    assert slot.read_bytes() == device.previous
    assert not device.commands and not device.backup.exists()


@pytest.mark.parametrize("fault", ["malformed", "missing", "read", "slot"])
def test_empty_edid_status_does_not_hide_other_failures(device, monkeypatch, fault):
    active = device.drm / DP / "edid"
    active.write_bytes(b"short" if fault == "malformed" else b"")
    if fault == "missing":
        active.unlink()
    if fault in ("read", "slot"):
        read = system._read_file
        unreadable = active if fault == "read" else device.node()

        def fail(path, limit):
            if path == unreadable:
                raise OSError("injected read failure")
            return read(path, limit)

        monkeypatch.setattr(system, "_read_file", fail)
    with pytest.raises(OSError if fault in ("read", "slot") else ValueError):
        system.override_status(DP, allow_empty=True, **device.options)
    assert not device.commands and not device.backup.exists()


def test_reset_can_be_undone_without_inventing_an_override(device):
    device.node().write_bytes(device.previous)
    with pytest.raises(ValueError, match="confirm=True"):
        system.reset_override(DP, **device.options)
    snapshot = system.reset_override(DP, confirm=True, **device.options)
    assert snapshot.applied == b"" and snapshot.previous == device.previous
    assert not device.node().read_bytes()
    assert device.commands == [b"reset"]
    with pytest.raises(ValueError, match="confirm=True"):
        system.restore_override(snapshot, **device.options)
    system.restore_override(snapshot, confirm=True, **device.options)
    assert device.commands == [b"reset", device.previous]


def test_explicit_reset_refuses_an_initially_empty_property(device):
    device.node().write_bytes(device.previous)
    (device.drm / DP / "edid").write_bytes(b"")
    with pytest.raises(system._EmptyEdid):
        system.reset_override(DP, confirm=True, **device.options)
    assert device.node().read_bytes() == device.previous
    assert not device.commands and not device.backup.exists()


@pytest.fixture
def clearing_device(device, monkeypatch):
    """Linux 6.1 clears the property when it clears the override."""
    active = device.drm / DP / "edid"
    device.node().write_bytes(device.previous)
    active.write_bytes(device.previous)

    def program(fd, data):
        device.program(fd, data)
        if data == b"reset":
            active.write_bytes(b"")

    monkeypatch.setattr(system, "_write_once", program)
    with patch.object(system._Endpoint, "detect") as detect:
        yield device
    detect.assert_not_called()


def _change_after_empty_read(monkeypatch, active, target, value):
    read = system._read_file
    changed = False

    def observe(path, limit):
        nonlocal changed
        data = read(path, limit)
        if path == active and not data and not changed:
            changed = True
            target.write_bytes(value)
        return data

    monkeypatch.setattr(system, "_read_file", observe)


@pytest.mark.parametrize("republished", [False, True])
def test_explicit_reset_accepts_empty_or_republished_native_property(clearing_device, monkeypatch, republished):
    device = clearing_device
    active = device.drm / DP / "edid"
    if republished:
        _change_after_empty_read(monkeypatch, active, active, device.original)
    saved = system.reset_override(DP, confirm=True, **device.options)
    assert saved.previous == saved.original == device.previous and saved.applied == b"" and not saved.activate
    assert system.load_override_snapshot(saved.backup_path) == saved
    assert active.read_bytes() == (device.original if republished else b"")
    with pytest.raises(ValueError, match="activate"):
        system.restore_override(saved, confirm=True, activate=True, **device.options)
    if not republished:
        status = system.override_status(DP, allow_empty=True, **device.options)
        assert status.connected and status.original == b"" and status.override is None
        assert not status.active and status.activation_issue
        with pytest.raises(system._EmptyEdid):
            system.restore_override(saved, confirm=True, **device.options)
    assert device.commands == [b"reset"] and not device.node().read_bytes()


@pytest.mark.parametrize("change", ["override", "disconnect", "display", "malformed"])
def test_explicit_reset_rechecks_ownership_and_connection_after_empty_read(clearing_device, monkeypatch, change):
    device = clearing_device
    active = device.drm / DP / "edid"
    target, value = {
        "override": (device.node(), device.candidate),
        "disconnect": (active.with_name("status"), b"disconnected\n"),
        "display": (active, _change(device.original, 12)),
        "malformed": (active, b"short"),
    }[change]
    _change_after_empty_read(monkeypatch, active, target, value)
    with pytest.raises((ValueError, OSError)):
        system.reset_override(DP, confirm=True, **device.options)
    assert target.read_bytes() == value and device.commands == [b"reset"]
    assert device.node().read_bytes() == (device.candidate if change == "override" else b"")


@pytest.mark.parametrize("reason", ["missing", "disconnected", "checksum", "invalid-prior", "changed", "foreign"])
def test_preflight_refuses_unrecoverable_targets(device, reason):
    original = device.original
    args = {}
    if reason == "missing":
        device.node().unlink()
    elif reason == "disconnected":
        (device.drm / DP / "status").write_bytes(b"disconnected\n")
        assert not system.override_status(DP, **device.options).connected
    elif reason == "checksum":
        (device.drm / DP / "edid").write_bytes(bytes([1]) + original[1:])
    elif reason == "invalid-prior":
        device.node().write_bytes(bytes(128))
    elif reason == "changed":
        args["expected_original"] = device.previous
    else:
        device.candidate = _change(original, 12)
    with pytest.raises((OSError, ValueError)):
        device.apply(**args)
    assert not device.commands and not device.backup.exists()
    if reason == "missing":
        assert not device.node().exists()


@pytest.mark.parametrize("expand", [False, True])
def test_excessive_clock_is_blocked_before_backup_or_write(device, expand):
    # The synthetic display permits 600 MHz and the new preferred timing uses 655.35 MHz.
    data = bytearray(device.original)
    data[99] = 60
    data[127] = (-sum(data[:127])) % 256
    (device.drm / DP / "edid").write_bytes(data)
    if expand:
        data[99] = 70
    data[54:56] = b"\xff\xff"
    data[127] = (-sum(data[:127])) % 256
    device.candidate = bytes(data)
    with pytest.raises(ValueError, match="Timing|range|clock|MHz"):
        device.apply()
    assert not device.commands and not device.backup.exists()


@pytest.mark.parametrize("failure", ["file", "record", "record-check"])
def test_backup_must_be_durable_and_loadable_before_any_write(device, failure):
    if failure == "file":
        error = patch("edid_wizard.backup.atomic_write", side_effect=OSError("no space"))
    elif failure == "record":
        error = patch.object(system, "atomic_write", side_effect=OSError("no space"))
    else:
        error = patch.object(system, "load_override_snapshot", side_effect=ValueError("changed"))
    with error, pytest.raises((OSError, ValueError)):
        device.apply()
    assert not device.commands and not device.node().read_bytes()


def test_snapshot_decoder_recursion_failure_stops_before_the_first_write(device):
    # Decoder nesting limits vary across Python runtimes.
    with patch.object(system, "json", wraps=system.json) as codec:
        codec.loads.side_effect = RecursionError("metadata too deep")
        with pytest.raises(ValueError, match="Invalid override snapshot") as failure:
            device.apply()
    assert isinstance(failure.value.__cause__, RecursionError)
    assert not device.commands and not device.node().read_bytes()


@pytest.mark.parametrize("part", ["record", "file"])
def test_changed_snapshot_does_not_load(device, part):
    saved = device.apply()
    if part == "record":
        path = saved.backup_path.with_suffix(".override.json")
        path.write_bytes(path.read_bytes().replace(device.candidate.hex().encode(), device.previous.hex().encode()))
    else:
        saved.backup_path.write_bytes(device.previous)
    with pytest.raises(ValueError, match="snapshot"):
        system.load_override_snapshot(saved.backup_path)
    assert device.node().read_bytes() == device.candidate


def test_stale_snapshot_does_not_overwrite_newer_success(device):
    saved = device.apply()
    device.node().write_bytes(device.previous)
    with pytest.raises(ValueError, match="newer override"):
        system.restore_override(saved, confirm=True, **device.options)
    assert device.node().read_bytes() == device.previous


def test_replaced_endpoint_is_refused_even_when_bytes_match(device):
    saved = device.apply()
    old = device.node().with_name("prior-node")
    device.node().rename(old)
    device.node().write_bytes(device.candidate)
    with pytest.raises(ValueError, match="endpoint changed"):
        system.restore_override(saved, confirm=True, **device.options)
    assert device.node().read_bytes() == device.candidate


@pytest.mark.parametrize("result", ["exception", "mismatch", "interrupt"])
def test_a_failed_write_restores_exact_prior_even_after_mutation(device, monkeypatch, result):
    device.node().write_bytes(device.previous)

    def faulty(fd, data):
        if data != device.candidate:
            return device.program(fd, data)
        device.program(fd, data[:7])
        if result == "exception":
            raise OSError("short write")
        if result == "interrupt":
            raise KeyboardInterrupt

    monkeypatch.setattr(system, "_write_once", faulty)
    with pytest.raises(KeyboardInterrupt if result == "interrupt" else OSError):
        device.apply()
    assert device.node().read_bytes() == device.previous
    assert device.commands == [device.candidate[:7], device.previous]


def test_short_write_is_not_retried_as_a_second_command():
    with patch.object(os, "write", return_value=2) as write, pytest.raises(OSError, match="Short override"):
        system._write_once(17, b"reset")
    write.assert_called_once_with(17, b"reset")


def test_unverified_rollback_reports_exact_snapshot(device, monkeypatch):
    def fail(fd, data):
        if data != b"reset":
            device.program(fd, data)
        raise OSError("interrupted")

    monkeypatch.setattr(system, "_write_once", fail)
    with pytest.raises(system.OverrideRollbackError) as caught:
        device.apply()
    [(name, path)] = list_backups(str(device.backup))
    assert name == DP and str(path) in str(caught.value)
    assert caught.value.rollback_failed
    monkeypatch.setattr(system, "_write_once", device.program)
    system.restore_override(system.load_override_snapshot(path), confirm=True, **device.options)
    assert not device.node().read_bytes()


def test_bad_second_original_blocks_entire_batch(device):
    (device.drm / HDMI / "edid").write_bytes(bytes(128))
    result = system.write_edid_to_connectors([DP, HDMI], device.candidate, confirm=True, **device.options)
    assert all(value and "header" in value for value in result.values())
    assert device.commands == []


def test_batch_restores_all_changed_endpoints_in_reverse_order(device, monkeypatch):
    device.node(HDMI).write_bytes(device.previous)

    def fail_second(fd, data):
        assert len(list_backups(str(device.backup))) == 2
        device.program(fd, data)
        if len(device.commands) == 2:
            raise OSError("second write interrupted")

    monkeypatch.setattr(system, "_write_once", fail_second)
    result = system.write_edid_to_connectors([DP, HDMI], device.candidate, confirm=True, **device.options)
    assert all(value and "second write" in value for value in result.values())
    assert device.commands == [device.candidate, device.candidate, device.previous, b"reset"]
    assert not device.node().read_bytes()
    assert device.node(HDMI).read_bytes() == device.previous


def test_change_after_backup_blocks_the_write(device, monkeypatch):
    load = system.load_override_snapshot

    def replace_monitor(path):
        (device.drm / DP / "edid").write_bytes(_change(device.original, 12))
        return load(path)

    monkeypatch.setattr(system, "load_override_snapshot", replace_monitor)
    with pytest.raises(ValueError, match="changed during preparation"):
        device.apply()
    assert not device.commands


@pytest.fixture
def adopting_device(device, monkeypatch):
    """Simulate a driver which refreshes its property immediately after writing."""

    def program(fd, data):
        device.program(fd, data)
        active = device.candidate if data == device.candidate else device.original
        (device.drm / DP / "edid").write_bytes(active)

    write = os.write

    def detect(fd, data):
        if data != b"detect\n":
            return write(fd, data)
        assert os.path.samestat(os.fstat(fd), (device.drm / DP / "status").stat())
        (device.drm / DP / "edid").write_bytes(device.node().read_bytes() or device.original)
        return len(data)

    monkeypatch.setattr(os, "write", detect)
    monkeypatch.setattr(system, "_write_once", program)
    return device


@pytest.mark.parametrize("swapped", [False, True])
def test_interrupted_undo_rechecks_display_before_restaging(adopting_device, monkeypatch, swapped):
    device = adopting_device
    active = device.drm / DP / "edid"
    active.write_bytes(device.previous)
    device.node().write_bytes(device.previous)
    device.node().with_name("force").write_bytes(b"unspecified\n")
    saved = device.apply(activate=True, expected_override=device.previous, expected_baseline=device.original)
    foreign = _change(device.original, 12)
    validate = system.validate_candidate

    def interrupt(target, expected, **kwargs):
        raise KeyboardInterrupt

    def check(original, candidate):
        validate(original, candidate)
        if swapped and candidate == saved.applied and not device.node().read_bytes():
            active.write_bytes(foreign)

    # The reset clears debugfs but the property still shows the applied EDID.
    monkeypatch.setattr(system, "_write_once", device.program)
    monkeypatch.setattr(system._Endpoint, "detect", interrupt)
    monkeypatch.setattr(system, "validate_candidate", check)
    with pytest.raises(KeyboardInterrupt):
        system.restore_override(saved, confirm=True, **device.options)
    assert active.read_bytes() == (foreign if swapped else device.candidate)
    assert device.node().read_bytes() == (b"" if swapped else device.candidate)
    assert device.commands == [b"reset", device.candidate, b"reset"] + ([] if swapped else [device.candidate])


@pytest.mark.parametrize("outcome", ["keep", "cancel", "error", "interrupt", "error-after-keep"])
def test_trial_restores_on_unconfirmed_or_abnormal_exits(adopting_device, outcome):
    device = adopting_device
    saved = device.apply()
    expectation = (
        pytest.raises((BrokenPipeError, KeyboardInterrupt))
        if outcome in {"error", "interrupt", "error-after-keep"}
        else nullcontext()
    )
    with expectation, system.direct_trial(saved, **device.options) as keep:
        if outcome == "interrupt":
            raise KeyboardInterrupt
        if outcome in {"keep", "error-after-keep"}:
            keep()
        if outcome.startswith("error"):
            raise BrokenPipeError()
    assert device.node().read_bytes() == (device.candidate if outcome == "keep" else b"")


def test_trial_rechecks_connected_display_even_after_keep(device):
    saved = device.apply()
    with (
        pytest.raises(system.OverrideRollbackError, match="not connected"),
        system.direct_trial(saved, **device.options) as keep,
    ):
        (device.drm / DP / "status").write_text("disconnected")
        keep()
    assert device.commands[-1] == b"reset"


def test_trial_unplug_does_not_leave_the_candidate_on_a_new_display(device):
    device.node().write_bytes(device.previous)
    with (
        pytest.raises(system.OverrideRollbackError, match="backup"),
        system.write_trial(DP, device.candidate, confirm=True, **device.options) as (snapshot, _),
    ):
        (device.drm / DP / "status").write_text("disconnected")
    assert device.commands == [device.candidate, b"reset"]
    assert system.load_override_snapshot(snapshot.backup_path).previous == device.previous


def test_io_error_during_verification_still_attempts_locked_undo(device, monkeypatch):
    read = system._Endpoint.read

    def unreliable(target):
        if device.commands == [device.candidate]:
            raise OSError("could not verify")
        return read(target)

    monkeypatch.setattr(system._Endpoint, "read", unreliable)
    with pytest.raises(OSError, match="could not verify"):
        device.apply()
    assert device.commands == [device.candidate, b"reset"]


@pytest.mark.parametrize("outcome", ["keep", "cancel", "print_failure", "late_failure"])
def test_write_trial_arms_rollback_before_prompt_setup(adopting_device, outcome):
    device = adopting_device
    initial = device.previous
    device.node().write_bytes(initial)
    expectation = pytest.raises(BrokenPipeError) if outcome.endswith("failure") else nullcontext()
    with (
        expectation,
        system.write_trial(DP, device.candidate, confirm=True, expected_original=device.original, **device.options) as (
            snapshot,
            keep,
        ),
    ):
        if outcome == "print_failure":
            raise BrokenPipeError("prompt failed")
        assert snapshot.previous == initial and snapshot.applied == device.candidate
        if outcome != "cancel":
            keep()
        if outcome == "late_failure":
            raise BrokenPipeError("could not print acknowledgement")
    assert device.node().read_bytes() == (device.candidate if outcome == "keep" else initial)


def test_write_trial_does_not_bypass_confirmation_or_baseline(device):
    with pytest.raises(ValueError, match="confirm=True"), system.write_trial(DP, device.candidate, **device.options):
        pytest.fail("entered an unconfirmed trial")
    with (
        pytest.raises(ValueError, match="changed since preview"),
        system.write_trial(DP, device.candidate, confirm=True, expected_original=device.previous, **device.options),
    ):
        pytest.fail("entered a stale trial")
    assert not device.commands


@pytest.mark.skipif(os.name != "posix", reason="Linux flock")
def test_trial_excludes_other_writers_until_release(device):
    with system.write_trial(DP, device.candidate, confirm=True, **device.options) as (_, keep):
        for _ in range(2):
            with pytest.raises(ValueError, match="Another operation"):
                device.apply()
        (device.drm / DP / "edid").write_bytes(device.candidate)
        keep()
    device.apply()
    assert device.commands == [device.candidate]


@pytest.mark.skipif(os.name != "posix", reason="Linux debugfs minor symlinks")
def test_minor_link_in_dri_tree_is_supported_but_endpoint_link_is_rejected(device):
    card = device.debug / "0"
    real = device.debug / "0000:00:00.0"
    card.rename(real)
    card.symlink_to(real, target_is_directory=True)
    assert device.apply().applied == device.candidate
    device.node().unlink()
    device.node().symlink_to(device.node(HDMI))
    with pytest.raises(ValueError, match="existing debugfs"):
        device.apply()
    assert not device.node(HDMI).read_bytes()


@pytest.mark.parametrize(
    "seconds,word", [(0, "KEEP"), (-1, "KEEP"), (float("nan"), "yes"), (True, "x"), (1, ""), (1, " \t"), (1, "x\ny")]
)
def test_confirmation_requires_positive_deadline_and_nonblank_word(seconds, word):
    with pytest.raises(ValueError):
        system.validate_confirmation(seconds, word)


@pytest.mark.skipif(os.name != "posix", reason="Linux pipe select")
@pytest.mark.parametrize(
    "text,accepted", [(b"KEEP\n", True), (b"KEEP\r\n", True), (b"", False), (b"KEEP", False), (b"NO\n", False)]
)
def test_confirmation_reads_one_complete_line_and_restores_descriptor_flags(text, accepted):
    read, write = os.pipe()
    with os.fdopen(read, "r") as stream:
        with os.fdopen(write, "wb") as writer:
            writer.write(text)
        assert system.await_confirmation(1, "KEEP", stream=stream) is accepted
        assert os.get_blocking(read)


@pytest.mark.skipif(os.name != "posix", reason="Linux pipe select")
def test_partial_confirmation_does_not_wait_forever_for_newline():
    read, write = os.pipe()
    with os.fdopen(read, "r") as stream, os.fdopen(write, "wb") as writer:
        writer.write(b"KEEP")
        writer.flush()
        start = time.monotonic()
        assert not system.await_confirmation(0.02, "KEEP", stream=stream)
        assert time.monotonic() - start < 1


def test_late_full_line_and_input_failures_are_cancellation(monkeypatch):
    monkeypatch.setattr(os, "get_blocking", lambda fd: False, raising=False)
    with (
        patch.object(system.select, "select", return_value=([5], [], [])),
        patch.object(os, "read", side_effect=[b"Y", b"\n"]),
        patch.object(time, "monotonic", side_effect=[0, 0, 1, 2, 6]),
        patch("sys.stdin") as stream,
    ):
        stream.fileno.return_value = 5
        assert not system.await_confirmation(5, "Y", stream=stream)
    with patch.object(system.select, "select", side_effect=OSError("input failed")), patch("sys.stdin") as stream:
        stream.fileno.return_value = 5
        assert not system.await_confirmation(5, "Y", stream=stream)


@pytest.mark.skipif(os.name != "posix", reason="Linux pipe select")
@pytest.mark.parametrize("blocking", [True, False])
def test_interrupt_during_confirmation_unwinds_trial_and_restores_flags(adopting_device, blocking):
    device = adopting_device
    device.node().with_name("force").write_bytes(b"unspecified\n")
    read, write = os.pipe()

    def interrupt(*_):
        assert not os.get_blocking(read)
        assert device.node().read_bytes() == device.candidate
        raise KeyboardInterrupt

    with os.fdopen(read, "r") as stream, os.fdopen(write, "wb"):
        os.set_blocking(read, blocking)
        with (
            pytest.raises(KeyboardInterrupt),
            system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
            patch.object(system.select, "select", side_effect=interrupt),
        ):
            system.await_confirmation(5, "KEEP", stream=stream)
        assert os.get_blocking(read) is blocking
    assert device.commands == [device.candidate, b"reset"]
    assert not device.node().read_bytes()
    assert (device.drm / DP / "edid").read_bytes() == device.original
