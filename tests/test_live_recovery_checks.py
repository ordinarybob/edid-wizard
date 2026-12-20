"""Offline Linux transaction races and recovery outcomes on temporary endpoints."""

import json
import os
import shlex
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import persist, system
from tests import test_delivery_integrity, test_direct_activation
from tests.persist_lab import PORT
from tests.test_direct_transactions import DP, _change
from tests.test_system import FAKE_EDID_128

live = test_direct_activation.live
delivery = test_delivery_integrity.delivery


@pytest.fixture(name="lg_g4_raw")
def synthetic_edid():
    """Supply the existing live fixture with a synthetic 640x480 display."""
    return FAKE_EDID_128


def exchange(path, data):
    path.rename(path.with_name("previous-node"))
    path.write_bytes(data)


@pytest.mark.parametrize("mode", ["regular", "confirmed", "consumed", "replacement"])
def test_udev_disconnect_releases_owned_slot_and_rechecks_native_display(delivery, live, mode):
    lab, device = delivery, delivery.device
    payload = device.previous if mode == "replacement" else device.candidate
    owner = lab.install("udev", payload, oneshot=mode in {"confirmed", "consumed"})
    if mode in {"regular", "replacement"}:
        assert lab.apply(owner)
        if mode == "replacement":
            owner = lab.install(
                "udev", device.candidate, expected_original=payload,
                expected_previous_installation_id=owner.installation_id,
            )
    elif mode == "confirmed":
        assert persist.confirm_oneshot(
            PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=owner.installation_id,
        )
    saved = {p: p.read_bytes() for p in [*owner.paths, owner.backup_path, lab.roots.record(PORT)]}
    assert device.commands == [payload] and live.notices == [PORT]

    # HPD may precede the client refresh, or the cached property may already be gone.
    cached = b"" if mode == "confirmed" else payload
    lab.edid_path.write_bytes(cached)
    lab.status_path.write_bytes(b"disconnected\n")
    assert not lab.apply(owner)
    assert not lab.node.read_bytes() and lab.edid_path.read_bytes() == cached
    assert device.commands == [payload, b"reset"] and live.notices == [PORT]
    assert {p: p.read_bytes() for p in saved} == saved

    lab.status_path.write_bytes(b"connected\n")
    for data, message in ((b"", "empty"), (device.candidate, "baseline"), (device.previous, "baseline")):
        lab.edid_path.write_bytes(data)
        if mode == "consumed":
            assert not lab.apply(owner)
        else:
            with pytest.raises(ValueError, match=message):
                lab.apply(owner)
        assert not lab.node.read_bytes() and live.notices == [PORT]
    lab.edid_path.write_bytes(device.original)
    assert lab.apply(owner) is (mode != "consumed")
    if mode == "consumed":
        assert device.commands == [payload, b"reset"]
        report = lab.status(loaded_hex=device.original.hex())
        assert report["state_label"] == "oneshot_consumed" and not report["apply_verified"]
    else:
        assert device.commands == [payload, b"reset", device.candidate]
        assert live.notices == [PORT, PORT]


@pytest.mark.parametrize("status", [b"connected\n", b"unknown\n", b"disconnected", b""])
def test_udev_release_needs_unambiguous_disconnection(live, status):
    device = live.device
    live.status.write_bytes(status)
    device.node().write_bytes(device.candidate)
    assert not system._release_disconnected_override(DP, device.candidate, confirm=True, **device.options)
    assert not device.commands and not live.notices and device.node().read_bytes() == device.candidate


@pytest.mark.parametrize("change", ["reconnect", "rebind", "force", "foreign", "late-reconnect", "late-foreign"])
def test_udev_release_rechecks_status_force_and_slot(live, monkeypatch, change):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.candidate)
    read = system._read_file

    def changed(path, limit):
        data = read(path, limit)
        if path == {"late-reconnect": device.node(), "late-foreign": live.force}.get(change, live.status):
            monkeypatch.setattr(system, "_read_file", read)
            if change in {"reconnect", "late-reconnect"}:
                live.status.write_bytes(b"connected\n")
            elif change == "rebind":
                exchange(live.status, data)
            elif change == "force":
                live.force.write_bytes(b"off\n")
            else:
                device.node().write_bytes(device.previous)
        return data

    monkeypatch.setattr(system, "_read_file", changed)
    release = partial(system._release_disconnected_override, DP, device.candidate, confirm=True, **device.options)
    if change in {"reconnect", "late-reconnect", "rebind"}:
        assert not release()
    else:
        with pytest.raises(ValueError, match="forced|newer override"):
            release()
    assert not device.commands and not live.notices
    assert device.node().read_bytes() == (device.previous if change.endswith("foreign") else device.candidate)


def test_redirected_connector_does_not_authorize_writes(live):
    d = live.device
    port = d.node().parent
    original = port.rename(port.with_name("different-port"))
    port.symlink_to(original, target_is_directory=True)
    with pytest.raises(ValueError, match="Unexpected debugfs path"):
        d.apply()
    assert not d.backup.exists() and not d.commands and not d.node().read_bytes()


@pytest.mark.parametrize("event", ["hotplug", "rebound"])
def test_empty_property_requires_stable_connection_and_endpoint(live, monkeypatch, event):
    d = live.device
    live.active.write_bytes(b"")
    read = system._read_file

    def observe(path, limit):
        data = read(path, limit)
        if path == live.active:
            if event == "hotplug":
                live.status.write_bytes(b"disconnected\n")
            else:
                exchange(d.node(), d.previous)
        return data

    monkeypatch.setattr(system, "_read_file", observe)
    expected = "connection changed" if event == "hotplug" else "endpoint changed"
    with pytest.raises(ValueError, match=expected):
        system.override_status(DP, allow_empty=True, **d.options)
    assert d.node().read_bytes() == (b"" if event == "hotplug" else d.previous)
    assert not d.commands and not d.backup.exists()


@pytest.mark.parametrize("node", ["override", "status"])
def test_device_replaced_between_lookup_and_open_is_never_written(live, monkeypatch, node):
    d = live.device
    path = d.node() if node == "override" else live.status
    original = os.open
    before = path.read_bytes()
    exchanged = False

    def open_node(name, *args, **kwargs):
        nonlocal exchanged
        if name == path and not exchanged:
            exchanged = True
            exchange(path, before)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(os, "open", open_node)
    with pytest.raises(ValueError, match="endpoint changed"):
        d.apply(activate=True)
    assert exchanged and not live.notices
    assert path.read_bytes() == path.with_name("previous-node").read_bytes() == before
    assert not d.node().read_bytes() and live.active.read_bytes() == d.original
    assert d.commands == ([] if node == "override" else [d.candidate, b"reset"])


def test_override_endpoint_replaced_after_preparation_reports_exact_backup(live, monkeypatch):
    d = live.device
    read = system._read_override
    exchanged = False

    def observe(path, identity):
        nonlocal exchanged
        state = read(path, identity)
        if d.backup.exists() and not exchanged:
            exchanged = True
            exchange(path, d.previous)
        return state

    monkeypatch.setattr(system, "_read_override", observe)
    with pytest.raises(system.OverrideRollbackError, match="endpoint changed") as error:
        d.apply()
    assert "Changed override endpoint" in str(error.value.__context__)
    snapshot, = error.value.snapshots
    assert system.load_override_snapshot(snapshot.backup_path) == snapshot
    assert not d.commands and d.node().read_bytes() == d.previous


def test_staged_override_cannot_authorize_masked_replacement(live):
    d = live.device
    d.node().write_bytes(d.previous)
    with pytest.raises(ValueError, match="active override"):
        d.apply(activate=True, expected_override=d.previous, expected_baseline=_change(d.original, step=3))
    assert not d.commands and not d.backup.exists() and not live.notices
    assert d.node().read_bytes() == d.previous and live.active.read_bytes() == d.original


@pytest.mark.parametrize("phase", ["apply", "restore"])
def test_another_writer_claims_slot_after_baseline_scan(live, monkeypatch, phase):
    d = live.device
    live.active.write_bytes(d.previous)
    d.node().write_bytes(d.previous)
    request = dict(activate=True, expected_override=d.previous, expected_baseline=d.original)
    if phase == "restore":
        snapshot = d.apply(**request)
        assert live.active.read_bytes() == d.candidate
    activate = system._Endpoint.activate
    foreign = _change(d.original, step=3)

    def claim(target, desired, **kwargs):
        activate(target, desired, **kwargs)
        if kwargs["override"] is None:
            assert live.active.read_bytes() == d.original and not d.node().read_bytes()
            d.node().write_bytes(foreign)

    monkeypatch.setattr(system._Endpoint, "activate", claim)
    if phase == "apply":
        with pytest.raises(system.OverrideRollbackError, match="newer override") as error:
            d.apply(**request)
        assert "changed before applying" in str(error.value.__context__)
        snapshot, = error.value.snapshots
        assert d.commands == [b"reset"]
    else:
        with pytest.raises(ValueError, match="changed during restoration"):
            system.restore_override(snapshot, confirm=True, **d.options)
        assert d.commands == [b"reset", d.candidate, b"reset"]
    assert live.active.read_bytes() == d.original and d.node().read_bytes() == foreign
    assert system.load_override_snapshot(snapshot.backup_path) == snapshot


@pytest.mark.parametrize("event", ["oversized", "rebound"])
def test_interrupted_command_does_not_clear_an_untrusted_endpoint(live, monkeypatch, event):
    d = live.device
    read_file, read_fd = system._read_file, os.read
    broken = b"x" * (system._MAX_EDID + 1) if event == "oversized" else d.candidate[:11]

    def failed_send(fd, data):
        d.program(fd, data[:11])
        d.node().write_bytes(broken)
        raise OSError("interrupted command")

    def unavailable(path, limit):
        if d.commands and path == d.node():
            raise PermissionError("fresh read unavailable")
        return read_file(path, limit)

    def hotplug(fd, size):
        data = read_fd(fd, size)
        if event == "rebound" and d.commands and os.path.samestat(os.fstat(fd), d.node().stat()):
            exchange(d.node(), d.previous)
        return data

    monkeypatch.setattr(system, "_write_once", failed_send)
    monkeypatch.setattr(system, "_read_file", unavailable)
    monkeypatch.setattr(os, "read", hotplug)
    message = "Override exceeds" if event == "oversized" else "endpoint changed"
    with pytest.raises(system.OverrideRollbackError, match=message) as error:
        d.apply()
    snapshot, = error.value.snapshots
    assert str(snapshot.backup_path) in str(error.value)
    assert system.load_override_snapshot(snapshot.backup_path) == snapshot
    assert d.commands == [d.candidate[:11]]
    assert d.node().read_bytes() == (broken if event == "oversized" else d.previous)


def test_undo_needs_a_fresh_read_even_when_the_locked_slot_is_readable(live, monkeypatch):
    d = live.device
    saved = d.apply()
    read = system._read_file

    def unavailable(path, limit):
        if path == d.node():
            raise PermissionError("cannot establish ownership")
        return read(path, limit)

    with monkeypatch.context() as patch:
        patch.setattr(system, "_read_file", unavailable)
        with pytest.raises(PermissionError, match="ownership"):
            system.restore_override(saved, confirm=True, **d.options)
    assert d.commands == [d.candidate] and d.node().read_bytes() == d.candidate
    system.restore_override(saved, confirm=True, **d.options)
    assert d.commands == [d.candidate, b"reset"] and not d.node().read_bytes()


@pytest.mark.parametrize("compatible", [False, True])
def test_undo_reset_revalidates_same_serial_native_property(live, compatible):
    d = live.device
    d.node().write_bytes(d.previous)
    live.active.write_bytes(d.previous)
    saved = system.reset_override(DP, confirm=True, **d.options)
    native = d.original if compatible else _change(d.original, index=20, step=128)
    live.active.write_bytes(native)
    if compatible:
        system.restore_override(saved, confirm=True, **d.options)
        assert d.commands == [b"reset", d.previous] and d.node().read_bytes() == d.previous
    else:
        with pytest.raises(ValueError, match="interface"):
            system.restore_override(saved, confirm=True, **d.options)
        assert d.commands == [b"reset"] and not d.node().read_bytes()
    assert live.active.read_bytes() == native and not live.notices


def test_wrong_endpoint_type_rejected_in_backup(live):
    d = live.device
    saved = d.apply()
    metadata = saved.backup_path.with_suffix(".override.json")
    record = json.loads(metadata.read_bytes())
    record["endpoint"][1] = True
    metadata.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="Invalid endpoint"):
        system.load_override_snapshot(saved.backup_path)
    assert d.commands == [d.candidate] and d.node().read_bytes() == d.candidate


def test_mismatched_but_loadable_backup_blocks_first_write(live, monkeypatch):
    d = live.device
    write = system.atomic_write

    def exchanged(path, data, **kwargs):
        write(path, data, **kwargs)
        saved = system.load_override_snapshot(next(d.backup.glob("*.bin")))
        path.write_bytes(system._metadata(replace(saved, applied=d.previous)))

    monkeypatch.setattr(system, "atomic_write", exchanged)
    with pytest.raises(OSError, match="snapshot failed verification"):
        d.apply()
    assert not d.commands and not d.node().read_bytes() and live.active.read_bytes() == d.original


def test_direct_trial_busy_after_staging_reports_recovery_path(live):
    d = live.device
    saved = d.apply()
    with (
        system._locked(DP, **d.options),
        pytest.raises(system.OverrideRollbackError, match="Cannot start") as error,
        system.direct_trial(saved, **d.options),
    ):
        pytest.fail("trial should not acquire an occupied endpoint")
    assert error.value.rollback_failed and str(saved.backup_path) in str(error.value)
    assert d.commands == [d.candidate] and d.node().read_bytes() == d.candidate
    system.restore_override(system.load_override_snapshot(saved.backup_path), confirm=True, **d.options)
    assert d.commands == [d.candidate, b"reset"] and not d.node().read_bytes()


@pytest.mark.parametrize("line,accepted", [(b"KEEP\n", True), (b"KE\n", False)])
def test_confirmation_retries_lost_readiness_without_accepting_a_prefix(tmp_path, monkeypatch, line, accepted):
    path = tmp_path / "confirmation"
    path.write_bytes(line)
    read = os.read
    raced = False

    def consumed(other, size):
        nonlocal raced
        if other == fd and not raced:
            raced = True
            raise BlockingIOError
        return read(other, size)

    with path.open() as stream:
        fd = stream.fileno()
        monkeypatch.setattr(os, "read", consumed)
        assert system.await_confirmation(2, "KEEP", stream=stream) is accepted
        assert raced and os.get_blocking(fd)


def test_web_rollback_losing_slot_exposes_backup_and_never_claims_success(live, monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web import _trials

    d = live.device
    original = system.write_trial

    @contextmanager
    def temporary(*args, **kwargs):
        with original(*args, **kwargs, **d.options) as prepared:
            d.node().write_bytes(d.previous)
            yield prepared

    monkeypatch.setattr(system, "write_trial", temporary)
    monkeypatch.setattr(_trials, "admin_cli", lambda: "edid-wizard")
    edits = [system.DisplayEdit(DP, d.original, d.candidate)]
    trial = _trials.Trial("session", edits, 30)
    trial.cancel_unconfirmed()
    trial.run(edits)
    row, status = trial.result()
    assert status == 500 and row["state"] == row["code"] == "rollback_failed"
    assert row["rollback_failed"] and not row["apply_verified"] and not row["pending_confirmation"]
    assert "newer override" in row["error"]
    backup = Path(row["backup_path"])
    assert backup.parent == d.backup and str(backup) in row["error"]
    assert system.load_override_snapshot(backup).applied == d.candidate
    assert shlex.split(row["recovery_command"])[-3:] == ["restore-override", str(backup), "--confirm"]
    assert d.commands == [d.candidate] and d.node().read_bytes() == d.previous


def test_web_full_trial_queue_does_not_consume_review_or_discard_active_trials(monkeypatch):
    pytest.importorskip("flask")
    from werkzeug.exceptions import Conflict

    from edid_wizard.web import _trials

    trials = _trials.Trials()
    queued, consumed = [], []
    # Hold worker startup at the scheduler boundary. No worker touches a real display.
    monkeypatch.setattr(_trials.threading.Thread, "start", lambda worker: queued.append(worker))

    def submit(number):
        edit = system.DisplayEdit(f"card0-DP-{number}", FAKE_EDID_128, _change(FAKE_EDID_128))
        return trials.start("session", [edit], 30, authorize=lambda: consumed.append(number))

    active = [submit(i) for i in range(1, 33)]
    with pytest.raises(Conflict, match="busy"):
        submit(33)
    assert consumed == list(range(1, 33)) and len(queued) == 32
    assert [row["trial_id"] for row in trials.recent("session")] == [t.trial_id for t in reversed(active)]
    assert not trials.recent("other-session")
