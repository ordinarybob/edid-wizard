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
from edid_wizard._cli_common import EX_DATAERR, EX_OK
from edid_wizard.cli import main
from edid_wizard.modifier import set_displayid_product_identity, set_manufacturer_id
from edid_wizard.parser import parse_edid
from tests import test_delivery_integrity, test_direct_activation
from tests.persist_lab import PORT
from tests.test_cru_interchange_parity import _cta, _edid, _nested
from tests.test_direct_transactions import DP, HDMI, _change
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
    saved_paths = (
        lab.roots.primary(PORT, "udev") if mode == "confirmed" else owner.paths
    )
    saved = {p: p.read_bytes() for p in [*saved_paths, owner.backup_path, lab.roots.record(PORT)]}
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
    status_reads = 0

    def changed(path, limit):
        nonlocal status_reads
        data = read(path, limit)
        if change == "late-foreign":
            if path == live.status:
                status_reads += 1
                if status_reads == 2:
                    monkeypatch.setattr(system, "_read_file", read)
                    device.node().write_bytes(device.previous)
        elif path == {"late-reconnect": device.node()}.get(change, live.status):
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
        assert not device.commands and not live.notices and device.node().read_bytes() == device.candidate
    elif change == "force":
        assert release()
        assert device.commands == [b"reset"] and not live.notices and device.node().read_bytes() == b""
    else:
        with pytest.raises(ValueError, match="newer override"):
            release()
        assert not device.commands and not live.notices
        assert device.node().read_bytes() == (device.previous if change.endswith("foreign") else device.candidate)


@pytest.mark.parametrize("issue", ["connected", "unknown", "truncated", "empty", "forced", "missing-force"])
def test_disconnected_review_requires_an_unforced_occupied_port(live, issue):
    device = live.device
    status = {"connected": b"connected\n", "unknown": b"unknown\n", "truncated": b"disconnected"}
    live.status.write_bytes(status.get(issue, b"disconnected\n"))
    prior = b"" if issue == "empty" else device.previous
    device.node().write_bytes(prior)
    if issue == "forced":
        live.force.write_bytes(b"off\n")
    elif issue == "missing-force":
        live.force.unlink()
    if issue in {"forced", "missing-force"}:
        review = system.review_disconnected_override(DP, **device.options)
        assert not review.snapshot_ready and review.display_id is None
        assert not review.current.connected and review.current.override == prior
    else:
        with pytest.raises(ValueError):
            system.review_disconnected_override(DP, **device.options)
    assert device.node().read_bytes() == prior
    assert not device.commands and not device.backup.exists() and not live.notices


def test_disconnected_clear_requires_confirmation_and_privilege(live, monkeypatch):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    review = system.review_disconnected_override(DP, **device.options)
    assert not review.snapshot_ready and review.display_id is None
    assert not review.current.connected and not review.current.original and review.current.override == device.previous
    with pytest.raises(ValueError, match="confirm=True"):
        system.release_disconnected_override(review, **device.options)
    with pytest.raises(PermissionError):
        system.release_disconnected_override(review, confirm=True, **device.options)
    assert device.node().read_bytes() == device.previous
    assert not device.commands and not device.backup.exists() and not live.notices


def test_disconnected_release_cannot_use_the_port_name_in_place_of_a_review(live):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    with pytest.raises(ValueError, match="disconnected override review"):
        system.release_disconnected_override(DP, confirm=True, **device.options)
    assert device.node().read_bytes() == device.previous
    assert not device.commands and not device.backup.exists() and not live.notices


@pytest.mark.parametrize("offline", [False, True], ids=["group", "disconnected"])
@pytest.mark.parametrize("change", ["cable", "cleared"])
def test_cli_clear_rejects_a_stale_confirmation_before_touching_either_port(live, monkeypatch, capsys, offline, change):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    device.node().write_bytes(device.previous)
    if offline:
        live.status.write_bytes(b"disconnected\n")
        args = ["clear-override", DP, "--disconnected"]
        functions = ("review_disconnected_override", "release_disconnected_override")
    else:
        args = ["clear-override", HDMI, DP, "--rescan"]
        functions = ("review_group_bypass", "bypass_group")
    for name in functions:
        monkeypatch.setattr(system, name, partial(getattr(system, name), **device.options))
    assert main([*args, "--dry-run", "--json"]) == EX_OK
    key = json.loads(capsys.readouterr().out)["review_sha256"]
    if change == "cable":
        live.status.write_bytes(b"connected\n" if offline else b"disconnected\n")
        reason = "must be disconnected" if offline else "not connected"
    else:
        device.node().write_bytes(b"")
        reason = "No override to clear" if offline else "No override to bypass"
    assert main([*args, "--confirm", "--review-sha256", key, "--json"]) == EX_DATAERR
    error = json.loads(capsys.readouterr().out)["error"]
    assert DP in error and reason in error
    assert device.node().read_bytes() == (b"" if change == "cleared" else device.previous)
    assert device.node(HDMI).read_bytes() == device.candidate
    assert not device.commands and not device.backup.exists() and not live.notices


def test_disconnected_review_stops_if_the_panel_returns_during_the_slot_read(live, monkeypatch):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    read = system._read_override

    def reconnect(path, identity):
        prior = read(path, identity)
        live.status.write_bytes(b"connected\n")
        return prior

    monkeypatch.setattr(system, "_read_override", reconnect)
    with pytest.raises(ValueError, match="Disconnected status changed while reviewing"):
        system.review_disconnected_override(DP, **device.options)
    assert device.node().read_bytes() == device.previous
    assert not device.commands and not live.notices and not device.backup.exists()


def test_disconnected_clear_refuses_a_new_slot_before_capture(live):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    review = system.review_disconnected_override(DP, **device.options)
    device.node().write_bytes(device.candidate)
    with pytest.raises(ValueError, match="Reviewed disconnected port or override changed"):
        system.release_disconnected_override(review, confirm=True, **device.options)
    assert device.node().read_bytes() == device.candidate
    assert not device.commands and not live.notices and not device.backup.exists()


@pytest.mark.parametrize("failure", ["denied", "capture", "reconnect"])
def test_disconnected_clear_reports_whether_reset_completed(live, monkeypatch, failure):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    review = system.review_disconnected_override(DP, **device.options)

    def reset(fd, payload):
        if failure == "denied":
            raise PermissionError("reset refused")
        device.program(fd, payload)
        if failure == "capture":
            path, = device.backup.glob("*.recovery.json")
            path.write_bytes(b"{}")
        else:
            live.status.write_bytes(b"connected\n")

    monkeypatch.setattr(system, "_write_once", reset)
    with pytest.raises(system.RecoveryUnverified) as error:
        system.release_disconnected_override(review, confirm=True, **device.options)
    cleared = failure != "denied"
    assert error.value.cleared is cleared
    assert device.commands == ([b"reset"] if cleared else [])
    assert device.node().read_bytes() == (b"" if cleared else device.previous)
    assert not live.notices and live.active.read_bytes() == device.original
    saved = json.loads(error.value.backup_path.read_bytes())
    if failure == "capture":
        assert saved == {}
    else:
        assert saved["offline_only"] and saved["override_hex"] == device.previous.hex()
    if failure == "reconnect":
        assert "status changed after clearing" in error.value.problem
    else:
        assert "Slot or offline backup could not be verified" in error.value.problem


@pytest.mark.parametrize("change", ["status", "endpoint", "reconnect", "force", "slot", "corrupt", "full"])
def test_disconnected_clear_rechecks_target_and_capture_before_reset(live, monkeypatch, change):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    review = system.review_disconnected_override(DP, **device.options)
    save = system.atomic_write
    attempted = []

    def race(path, data, **options):
        attempted.append(path)
        if change == "full":
            raise OSError("No backup space")
        save(path, data, **options)
        if change == "status":
            exchange(live.status, b"disconnected\n")
        elif change == "endpoint":
            exchange(device.node(), device.previous)
        elif change == "reconnect":
            live.status.write_bytes(b"connected\n")
        elif change == "force":
            live.force.write_bytes(b"on\n")
        elif change == "slot":
            device.node().write_bytes(device.candidate)
        else:
            # A valid capture of the same length for a different slot must also fail.
            path.write_bytes(data.replace(device.previous.hex().encode(), device.candidate.hex().encode()))

    monkeypatch.setattr(system, "atomic_write", race)
    if change == "force":
        path = system.release_disconnected_override(review, confirm=True, **device.options)
        assert json.loads(path.read_bytes())["override_hex"] == device.previous.hex()
        assert device.node().read_bytes() == b""
        assert device.commands == [b"reset"] and not live.notices and live.active.read_bytes() == device.original
        return
    with pytest.raises((OSError, ValueError)):
        system.release_disconnected_override(review, confirm=True, **device.options)
    path, = attempted
    if change == "full":
        assert not path.exists()
    else:
        preserved = device.candidate if change == "corrupt" else device.previous
        assert json.loads(path.read_bytes())["override_hex"] == preserved.hex()
    assert device.node().read_bytes() == (device.candidate if change == "slot" else device.previous)
    assert not device.commands and not live.notices and live.active.read_bytes() == device.original


@pytest.mark.parametrize("automatic", [False, True], ids=["manual", "udev"])
@pytest.mark.parametrize("change", ["reconnect", "rebind"])
def test_disconnected_clear_rechecks_status_after_final_override_read(live, monkeypatch, automatic, change):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    review = system.review_disconnected_override(DP, **device.options)
    read = system._read_file
    armed = False
    status_reads = 0

    def hotplug(path, limit):
        nonlocal armed, status_reads
        data = read(path, limit)
        # Ignore preliminary reviews. Arm on the first status check inside _disconnected_slot.
        if path == live.status:
            status_reads += 1
            if (automatic and status_reads == 2) or (not automatic and device.backup.exists()):
                armed = True
        elif armed and path == device.node() and not device.commands:
            monkeypatch.setattr(system, "_read_file", read)
            if change == "reconnect":
                live.status.write_bytes(b"connected\n")
            else:
                exchange(live.status, b"disconnected\n")
        return data

    monkeypatch.setattr(system, "_read_file", hotplug)
    if automatic:
        assert not system._release_disconnected_override(DP, device.previous, confirm=True, **device.options)
    else:
        with pytest.raises(ValueError, match="Disconnected status changed"):
            system.release_disconnected_override(review, confirm=True, **device.options)
    assert device.node().read_bytes() == device.previous
    assert not device.commands and not live.notices


def _cid_panel(pidb="e4 21 56 34 12", *, nested=False, displayid=None):
    """Keep the entire base block identical while changing only the delegated identity or name."""
    extension = _nested if nested or displayid else _cta
    panel = set_manufacturer_id(parse_edid(_edid(extension("41 10 " + pidb))), "CID")
    if displayid:
        panel = set_displayid_product_identity(panel, create=True, manufacturer=displayid, product_code=0x1234)
    return panel.raw


@pytest.mark.parametrize("nested", [False, True], ids=["cta", "embedded"])
def test_bypass_rejects_different_cid_manufacturers_before_backup(live, nested):
    device = live.device
    original = _cid_panel(nested=nested)
    staged = _cid_panel("e4 21 57 34 12", nested=nested)
    assert original[:128] == staged[:128]
    live.active.write_bytes(original)
    device.node().write_bytes(staged)
    with pytest.raises(ValueError, match="identities differ"):
        system.review_bypass(DP, **device.options)
    assert device.node().read_bytes() == staged and live.active.read_bytes() == original
    assert not device.commands and not live.notices and not device.backup.exists()


def test_empty_reprobe_checks_displayid_cid_manufacturer(live):
    device = live.device
    cached = _cid_panel("", displayid="12-34-56")
    device.original = _cid_panel("", displayid="12-34-57")
    assert cached[:128] == device.original[:128]
    live.active.write_bytes(cached)
    review = system.review_reprobe(DP, **device.options)
    with pytest.raises(ValueError, match="connected display changed during the mode scan"):
        system.reprobe_empty(DP, reviewed=review, confirm=True, **device.options)
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    assert live.notices == [DP] and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("pidb", ["e4 21 56 34 12", "e3 21 56 34"], ids=["same-company", "incomplete"])
def test_empty_reprobe_can_identify_the_native_cid_panel_from_displayid(live, pidb):
    device = live.device
    # A complete CTA identifier is little-endian. An incomplete one cannot identify the old property.
    live.active.write_bytes(_cid_panel(pidb))
    device.original = _cid_panel("", displayid="12-34-56")
    review = system.review_reprobe(DP, **device.options)
    result = system.reprobe_empty(DP, reviewed=review, confirm=True, **device.options)
    assert result.original == device.original and result.override is None
    assert live.notices == [DP] and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("after_reset", [False, True], ids=["before-reset", "before-scan"])
def test_bypass_stops_if_unplugged_during_final_slot_read(live, monkeypatch, after_reset):
    device = live.device
    device.node().write_bytes(device.previous)
    review = system.review_bypass(DP, **device.options)
    read = system._read_file
    armed = False

    def unplug(path, limit):
        nonlocal armed
        data = read(path, limit)
        # The force check precedes the final EDID and slot reads for both reset and detect.
        if path == live.force and device.backup.exists() and bool(device.commands) == after_reset:
            armed = True
        elif armed and path == device.node():
            monkeypatch.setattr(system, "_read_file", read)
            live.status.write_bytes(b"disconnected\n")
        return data

    monkeypatch.setattr(system, "_read_file", unplug)
    expected = system.RecoveryUnverified if after_reset else ValueError
    with pytest.raises(expected, match=f"Connector {DP} is not connected") as error:
        system.bypass_override(review, confirm=True, **device.options)
    path, = device.backup.glob("*.bin")
    assert system.load_override_snapshot(path).previous == device.previous
    if after_reset:
        assert error.value.cleared and error.value.backup_path == path
    assert device.commands == ([b"reset"] if after_reset else [])
    assert device.node().read_bytes() == (b"" if after_reset else device.previous)
    assert not live.notices and live.active.read_bytes() == device.original


def _publish_native_on_reset(live, monkeypatch):
    def republish(fd, payload):
        live.device.program(fd, payload)
        live.active.write_bytes(live.device.original)

    monkeypatch.setattr(system, "_write_once", republish)


@pytest.mark.parametrize("phase", ["reset", "scan"])
@pytest.mark.parametrize("reserved_bit", [False, True], ids=["cid", "cid-reserved-bit"])
def test_bypass_does_not_verify_a_replacement_cid_panel(live, monkeypatch, phase, reserved_bit):
    device = live.device
    prior = _cid_panel()
    device.original = _cid_panel("e4 21 57 34 12")
    if reserved_bit:
        prior = _change(prior, index=8, step=0x80)
        device.original = _change(device.original, index=8, step=0x80)
        assert prior[8:10] == device.original[8:10] == b"\x8d\x24"
    live.active.write_bytes(prior)
    device.node().write_bytes(prior)
    review = system.review_bypass(DP, **device.options)

    if phase == "reset":
        _publish_native_on_reset(live, monkeypatch)
    message = "changed after reset" if phase == "reset" else "changed after the mode scan"
    with pytest.raises(system.RecoveryUnverified, match=message) as failure:
        system.bypass_override(review, confirm=True, **device.options)
    assert failure.value.cleared and system.load_override_snapshot(failure.value.backup_path).previous == prior
    assert live.notices == ([] if phase == "reset" else [DP])
    assert device.commands == [b"reset"] and not device.node().read_bytes()


def test_clear_and_snapshot_restore_refuse_a_replacement_cid_panel(live, monkeypatch):
    device = live.device
    original = _cid_panel()
    device.original = _cid_panel("e4 21 57 34 12")
    live.active.write_bytes(original)
    device.node().write_bytes(original)
    _publish_native_on_reset(live, monkeypatch)
    with pytest.raises(system.OverrideRollbackError, match="connected display changed") as failure:
        system.reset_override(DP, confirm=True, **device.options)
    saved, = failure.value.snapshots
    assert system.load_override_snapshot(saved.backup_path) == saved and saved.original == saved.previous == original
    with pytest.raises(ValueError, match="connected display changed"):
        system.review_restore_override(saved, **device.options)
    with pytest.raises(ValueError, match="connected display changed"):
        system.restore_override(saved, confirm=True, **device.options)
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    assert device.commands == [b"reset"] and not live.notices


def test_cid_bypass_and_restore_allow_a_different_product_name(live):
    device = live.device
    prior = _cid_panel("e6 21 56 34 12 00 41")
    device.original = _cid_panel("e6 21 56 34 12 00 42")
    live.active.write_bytes(prior)
    device.node().write_bytes(prior)
    review = system.review_bypass(DP, **device.options)
    result, path = system.bypass_override(review, confirm=True, **device.options)
    assert result.original == device.original and result.override is None
    saved = system.load_override_snapshot(path)
    current = system.review_restore_override(saved, **device.options)
    system.restore_override(saved, reviewed=current, confirm=True, **device.options)
    assert device.node().read_bytes() == prior and live.active.read_bytes() == device.original
    assert device.commands == [b"reset", prior] and live.notices == [DP]


@pytest.mark.parametrize("unknown", ["display", "override"])
def test_incomplete_cid_bypass_preserves_offline_evidence(live, unknown):
    device = live.device
    device.original = _cid_panel()
    truncated = _cid_panel("e3 21 56 34")
    original = truncated if unknown == "display" else device.original
    prior = truncated if unknown == "override" else _change(device.original)
    live.active.write_bytes(original)
    device.node().write_bytes(prior)
    review = system.review_bypass(DP, **device.options)
    assert not review.snapshot_ready and (review.display_id is None) == (unknown == "display")
    if unknown == "display":
        with pytest.raises(system.RecoveryUnverified) as failure:
            system.bypass_override(review, confirm=True, **device.options)
        assert failure.value.cleared
        path = failure.value.backup_path
    else:
        result, path = system.bypass_override(review, confirm=True, **device.options)
        assert result.original == device.original and result.override is None
    assert path.name.endswith(".recovery.json")
    assert json.loads(path.read_bytes()) == {
        "connector": DP, "offline_only": True, "override_hex": prior.hex(), "edid_hex": original.hex(),
    }
    assert device.commands == [b"reset"] and live.notices == [DP] and not device.node().read_bytes()


def test_retained_bypass_cannot_verify_an_earlier_inactive_override(live):
    device = live.device
    device.node().write_bytes(device.previous)
    trial = device.apply(activate=True)
    review = system.review_bypass(DP, **device.options)
    # A mode scan reports the old staged bytes, not the EDID active before the trial.
    device.original = device.previous
    with pytest.raises(system.RecoveryUnverified, match="display recorded before the trial") as error:
        system.bypass_override(review, retained=trial, confirm=True, **device.options)
    assert error.value.cleared and system.load_override_snapshot(error.value.backup_path).previous == trial.applied
    assert system.load_override_snapshot(trial.backup_path) == trial
    assert device.commands == [device.candidate, b"reset"] and live.notices == [DP, DP]
    assert live.active.read_bytes() == trial.previous and not device.node().read_bytes()


@pytest.mark.parametrize("case", ["empty", "active", "staged", "changed-panel", "replaced-slot"])
def test_verify_interrupted_undo_checks_both_readbacks_without_replaying(live, case):
    device = live.device
    prior = {"active": device.original, "staged": device.previous}.get(case, b"")
    device.node().write_bytes(prior)
    saved = device.apply(activate=True)
    live.actions.append("interrupt")
    with pytest.raises(KeyboardInterrupt):
        system.restore_override(saved, confirm=True, **device.options)
    assert live.active.read_bytes() == saved.original and device.node().read_bytes() == prior
    assert live.notices == [DP, DP]
    commands = device.commands.copy()
    current = system.review_restore_override(saved, **device.options)
    verify = partial(
        system.restore_override, saved, confirm=True, reviewed=current, verify_returned=True, **device.options,
    )
    if case == "replaced-slot":
        exchange(device.node(), prior)
        with pytest.raises(ValueError, match="review of both saved readbacks"):
            verify()
    elif case == "changed-panel":
        device.original = device.previous
        with pytest.raises(ValueError, match="Display state changed while verifying recovery"):
            verify()
    else:
        verify()
    assert device.commands == commands and device.node().read_bytes() == prior
    assert live.notices == [DP] * (2 if case in ("staged", "replaced-slot") else 3)
    assert live.active.read_bytes() == device.original


def test_undo_rejects_a_string_verification_flag_before_writing_or_rescanning(live):
    device = live.device
    saved = device.apply(activate=True)
    reviewed = system.review_restore_override(saved, **device.options)
    with pytest.raises(ValueError, match="verify_returned must be boolean"):
        system.restore_override(saved, confirm=True, reviewed=reviewed, verify_returned="false", **device.options)
    assert live.active.read_bytes() == device.node().read_bytes() == saved.applied
    assert device.commands == [device.candidate] and live.notices == [DP]
    assert system.load_override_snapshot(saved.backup_path) == saved


def test_disconnected_restore_matches_preview(live):
    device = live.device
    saved = device.apply()
    assert saved.previous is None
    reviewed = system.review_restore_override(saved, **device.options)
    live.status.write_bytes(b"disconnected\n")
    with pytest.raises(ValueError, match="not connected"):
        system.review_restore_override(saved, **device.options)
    for prior in (None, reviewed):
        with pytest.raises(ValueError, match="not connected"):
            system.restore_override(saved, confirm=True, reviewed=prior, **device.options)
    assert device.commands == [device.candidate] and device.node().read_bytes() == device.candidate
    assert system.load_override_snapshot(saved.backup_path) == saved
    live.status.write_bytes(b"connected\n")
    current = system.review_restore_override(saved, **device.options)
    system.restore_override(saved, confirm=True, reviewed=current, **device.options)
    assert device.commands == [device.candidate, b"reset"] and not device.node().read_bytes()
    assert live.active.read_bytes() == device.original and not live.notices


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


def test_group_recovery_requires_an_explicit_connector_order(live):
    device = live.device
    for name in (DP, HDMI):
        device.node(name).write_bytes(device.previous)
    with pytest.raises(ValueError, match="connectors to recover in order"):
        system.review_group_bypass({DP, HDMI}, **device.options)
    assert all(device.node(name).read_bytes() == device.previous for name in (DP, HDMI))
    assert not device.commands and not device.backup.exists() and not live.notices


@pytest.mark.parametrize("bypass", [False, True], ids=["write", "bypass"])
def test_group_refuses_a_loadable_backup_replaced_while_saving_its_peer(live, monkeypatch, bypass):
    device = live.device
    names = [DP, HDMI]
    for name in names:
        device.node(name).write_bytes(device.previous)
    prepare = system._Endpoint.prepare
    saved = []

    def save(target, *args, **kwargs):
        snapshot = prepare(target, *args, **kwargs)
        saved.append(snapshot)
        if len(saved) == 2:
            first = saved[0]
            altered = replace(first, previous=device.original)
            first.backup_path.with_suffix(".override.json").write_bytes(system._metadata(altered))
            assert system.load_override_snapshot(first.backup_path) == altered
        return snapshot

    monkeypatch.setattr(system._Endpoint, "prepare", save)
    if bypass:
        reviews = system.review_group_bypass(names, **device.options)
        with pytest.raises(OSError, match="snapshot failed verification"):
            system.bypass_group(reviews, confirm=True, **device.options)
    else:
        result = system.write_edid_to_connectors(names, device.candidate, confirm=True, **device.options)
        assert all("snapshot failed verification" in (result[name] or "") for name in names)
    assert len(saved) == 2 and not device.commands and not live.notices
    assert all(device.node(name).read_bytes() == device.previous for name in names)


def test_group_bypass_stops_before_first_reset_if_last_check_spans_a_slot_change(live, monkeypatch):
    device = live.device
    for name in (DP, HDMI):
        device.node(name).write_bytes(device.previous)
    reviews = system.review_group_bypass([DP, HDMI], **device.options)
    check = system._check_bypass

    def change_first(target, review, path, expected):
        check(target, review, path, expected)
        if target.connector == HDMI:
            device.node().write_bytes(device.candidate)

    monkeypatch.setattr(system, "_check_bypass", change_first)
    with pytest.raises(ValueError, match="newer override"):
        system.bypass_group(reviews, confirm=True, **device.options)
    assert device.node().read_bytes() == device.candidate
    assert device.node(HDMI).read_bytes() == device.previous
    assert not device.commands and not live.notices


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
