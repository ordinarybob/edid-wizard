"""Delivery regressions using private connector trees, inert services and simulated boots."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from dataclasses import asdict, replace
from functools import partial

import pytest

from edid_wizard import backup, persist, system
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.cli import main
from edid_wizard.modifier.goals import cap_refresh
from edid_wizard.modifier.hdmi import set_vrr_range
from edid_wizard.parser import parse_edid
from edid_wizard.persist import _io, _kernel, _manage, _state, grace, oneshot
from edid_wizard.persist._paths import Paths
from edid_wizard.persist.apply import apply_installed
from tests import test_direct_activation
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant
from tests.test_direct_transactions import DP

live = test_direct_activation.live


def test_regular_backup_swapped_before_open_is_not_replayed(tmp_path, monkeypatch):
    saved = backup.create_backup(DISPLAY, PORT, str(tmp_path))
    other = backup.create_backup(display_variant(), PORT, str(tmp_path))

    def swap(path, *args, **kwargs):
        other.replace(path)
        return open(path, *args, **kwargs)

    monkeypatch.setattr(backup, "open", swap, raising=False)
    with pytest.raises(ValueError, match="changed while opening"):
        backup.restore_backup(saved)


def test_new_override_during_failed_readback_is_not_undone(live, monkeypatch):
    device = live.device

    def replaced(fd, data):
        device.program(fd, data)
        device.node().write_bytes(device.previous)

    monkeypatch.setattr(system, "_write_once", replaced)
    with pytest.raises(system.OverrideRollbackError, match="newer override"):
        device.apply(activate=True)
    assert device.commands == [device.candidate]
    assert device.node().read_bytes() == device.previous and not live.notices


def test_expected_empty_slot_is_checked_under_the_writer_lock(live):
    device = live.device
    device.node().write_bytes(device.previous)
    with pytest.raises(ValueError, match="override changed"):
        device.apply(activate=True, expected_override=b"")
    assert not device.backup.exists() and not device.commands and not live.notices


def test_previously_staged_candidate_adopted_during_unconfirmed_prompt(live):
    device = live.device
    device.node().write_bytes(device.candidate)
    with system.write_trial(DP, device.candidate, confirm=True, **device.options):
        assert not device.commands
        live.active.write_bytes(device.candidate)
    assert device.commands == [b"reset", device.candidate]
    assert live.active.read_bytes() == device.original and device.node().read_bytes() == device.candidate


def test_reprobe_cannot_reset_a_noop_override(live):
    device = live.device
    device.node().write_bytes(device.candidate)
    live.active.write_bytes(device.candidate)
    with pytest.raises(ValueError, match="replacement"):
        device.apply(activate=True, expected_override=device.candidate, expected_baseline=device.original)
    assert not device.commands and not live.notices
    assert device.node().read_bytes() == live.active.read_bytes() == device.candidate


@pytest.mark.parametrize("same_as_original", [True, False])
def test_restore_rechecks_masked_identity_even_if_the_override_equals_the_original(live, same_as_original):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    baseline = device.original
    if same_as_original:
        device.candidate = baseline
    snapshot = device.apply(activate=True, expected_override=device.previous, expected_baseline=baseline)
    device.original = display_variant(3)
    with pytest.raises(ValueError, match="changed"):
        system.restore_override(snapshot, confirm=True, **device.options)
    assert device.commands == [b"reset", device.candidate, b"reset"]
    assert not device.node().read_bytes() and live.active.read_bytes() == device.original


def test_interrupted_restore_preserves_the_active_override_for_retry(live):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    snapshot = device.apply(activate=True, expected_override=device.previous, expected_baseline=device.original)
    live.actions.append("denied")
    with pytest.raises(PermissionError):
        system.restore_override(snapshot, confirm=True, **device.options)
    assert device.node().read_bytes() == live.active.read_bytes() == device.candidate
    system.restore_override(snapshot, confirm=True, **device.options)
    assert device.node().read_bytes() == live.active.read_bytes() == device.previous


@pytest.fixture
def delivery(tmp_path, monkeypatch, live):
    """Bind the real service apply and undo paths to the same instrumented endpoint as direct trials."""
    device = live.device
    direct = partial(system.write_edid_to_drm, **device.options)
    undo = partial(system.restore_override, **device.options)
    connected = partial(system.connector_connected, drm_base=str(device.drm))
    status = partial(system.override_status, **device.options)
    lab = Lab(tmp_path, monkeypatch)
    if os.name != "posix":
        # Only Linux has flock and boot command paths. The file transaction,
        # simulated service manager and both DRM properties stay independent.
        @contextmanager
        def temporary_lock(path, *, wait=False):
            assert path.parent == tmp_path / "state"
            assert not wait or path.name == ".firmware-lock"
            path.parent.mkdir(exist_ok=True)
            yield

        monkeypatch.setattr(_io, "advisory_lock", temporary_lock)
        monkeypatch.setattr(_manage, "advisory_lock", temporary_lock)
        monkeypatch.setattr(_manage, "render_service", lambda record, python: record.installation_id)
        monkeypatch.setattr(_manage, "render_udev_apply_script", lambda *a, **kw: kw["installation_id"])
        monkeypatch.setattr(_manage, "render_udev_apply_service_unit", lambda **kw: kw["connector"])
        monkeypatch.setattr(grace, "render_grace_unit", lambda *a, **kw: kw["installation_id"])
    monkeypatch.setattr(system, "write_edid_to_drm", direct)
    monkeypatch.setattr(system, "write_trial", partial(system.write_trial, **device.options))
    monkeypatch.setattr(system, "restore_override", undo)
    monkeypatch.setattr(
        system, "_release_disconnected_override", partial(system._release_disconnected_override, **device.options),
    )
    monkeypatch.setattr(system, "connector_connected", connected)
    monkeypatch.setattr(system, "override_status", status)
    read = partial(system.read_edid_from_drm, drm_base=str(device.drm))
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    monkeypatch.setattr(persist, "read_edid_from_drm", read)
    monkeypatch.setattr(_state, "read_installation", partial(_state.read_installation, state_dir=lab.roots.state))
    service_paths = Paths(
        state=lab.roots.state, overrides=lab.roots.overrides, services=lab.roots.services,
    )
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=service_paths))
    monkeypatch.setattr(persist, "install_systemd_override", partial(
        persist.install_systemd_override, **lab.options("systemd"),
    ))
    lab.device = device
    lab.edid_path = device.drm / PORT / "edid"
    lab.status_path = device.drm / PORT / "status"
    lab.node = device.node(PORT)
    lab.apply = lambda result: apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    return lab


@pytest.fixture
def old_override(delivery):
    """An earlier release accepted a 1.2 static range moved into a 2.0 continuation."""
    from edid_wizard.layout import displayid_records
    from tests.test_displayid_records import _record, _section, _timing
    from tests.test_range_limits import _change, _document, _static

    span = displayid_records(_static(0x60))[0].wire.ljust(121, b"\0")
    params = _record(0x21, bytes.fromhex("0000 0000 8007 3804") + bytes(13) + b"\0\x80" * 3 + bytes(2))
    panel = _section((params + _record(0x22, _timing(148500))).ljust(121, b"\0"))
    original = _document(support=None, continuous=False, extensions=(_section(span, version=0x12), panel))
    delivery.device.original = original.raw
    delivery.device.candidate = _change(original, 23, b"\x77").raw
    delivery.edid_path.write_bytes(original.raw)
    return _document(support=None, continuous=False, extensions=(panel, _section(span, product=0))).raw


def test_undo_old_v1_trial_can_reset_to_absence(delivery, old_override):
    lab = delivery
    lab.edid_path.write_bytes(old_override)
    lab.node.write_bytes(old_override)
    path = backup.create_backup(lab.device.original, PORT, str(lab.device.backup))
    trial = system.OverrideSnapshot(
        PORT, lab.device.original, None, path, old_override, system._identity(lab.node.stat()), activate=True,
    )
    metadata = system._metadata(trial)
    assert json.loads(metadata)["version"] == 1
    path.with_suffix(".override.json").write_bytes(metadata)
    system.restore_override(system.load_override_snapshot(path), confirm=True)
    assert lab.device.commands == [b"reset"] and not lab.node.read_bytes()
    assert lab.edid_path.read_bytes() == lab.device.original


@pytest.mark.parametrize("active", [False, True])
def test_clear_old_override_preserves_evidence_but_cannot_replay_it(delivery, old_override, active):
    lab = delivery
    lab.node.write_bytes(old_override)
    if active:
        lab.edid_path.write_bytes(old_override)
    before = system.override_status(PORT)
    assert before.override == old_override
    cleared = system.reset_override(PORT, confirm=True, expected_original=before.original, **lab.device.options)
    assert cleared.previous == old_override and cleared.backup_path.read_bytes() == before.original
    with pytest.raises(ValueError, match="DisplayID"):
        system.restore_override(cleared, confirm=True)
    with pytest.raises(ValueError, match="DisplayID"):
        system.restore_override(system.load_override_snapshot(cleared.backup_path), confirm=True)
    assert lab.device.commands == [b"reset"] and not lab.node.read_bytes()


def _old_owner(lab, old_override):
    """Keep the genuine generation ID, original, recovery archive and unit digests."""
    owner = _state.read_installation(PORT, state_dir=lab.roots.state)
    owner.sha256 = owner.artifacts[str(owner.primary[0])] = _state.digest(old_override)
    return owner


def _stage_old_installation(lab, old_override):
    owner = _old_owner(lab, old_override)
    owner.primary[0].write_bytes(old_override)
    owner.record.write_bytes(_io.encode_json(asdict(owner)))
    if owner.method == "firmware":
        lab.image.images[str(owner.primary[0])] = old_override
    if owner.grace:
        owner.roots.grace_files(PORT)[0].write_bytes(grace._marker(owner))
    if owner.oneshot:
        for marker in owner.roots.trial_files(PORT)[1:3]:
            marker.write_bytes(oneshot.witness(owner, lab.boot))
    owner.check_files()
    assert owner.baseline() == lab.device.original


@pytest.mark.parametrize("method", ["systemd", "firmware", "udev"])
def test_old_trial_with_matching_evidence_can_be_removed_but_not_confirmed(delivery, old_override, method):
    lab = delivery
    options = {"oneshot": True} if method == "udev" else {"install_grace": True}
    item = lab.install(method, lab.device.candidate, **options)
    if method != "udev":
        assert lab.reboot(item) == "record-test-boot"
    _stage_old_installation(lab, old_override)
    lab.edid_path.write_bytes(old_override)
    if method != "firmware":
        lab.node.write_bytes(old_override)
    status = lab.status()
    assert status["persisted_hex"] == status["effective_hex"] == old_override.hex()
    assert status["pending_confirmation"] and not status["apply_verified"]
    confirm = persist.confirm_oneshot if method == "udev" else persist.confirm_grace
    with pytest.raises((ValueError, PersistError), match="DisplayID"):
        confirm(PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=item.installation_id)
    assert lab.status()["pending_confirmation"]
    assert lab.remove(method, expected_installation_id=item.installation_id)
    assert item.backup_path.exists() and not lab.roots.record(PORT).exists()


def test_grace_cannot_promise_an_unusable_prior_firmware_image(delivery, old_override):
    lab = delivery
    first = lab.install("firmware", lab.device.original)
    _stage_old_installation(lab, old_override)
    with pytest.raises((ValueError, PersistError), match="DisplayID"):
        lab.install("firmware", lab.device.candidate, install_grace=True)
    assert lab.image.regenerate_calls == 1 and first.path.read_bytes() == old_override
    assert lab.remove("firmware", expected_installation_id=first.installation_id)


@pytest.mark.parametrize("pinned", [False, True])
def test_already_armed_grace_cannot_republish_old_firmware(delivery, old_override, pinned):
    lab = delivery
    first = lab.install("firmware", lab.device.original)
    prior = _old_owner(lab, old_override)
    trial = lab.install("firmware", lab.device.candidate, install_grace=True)
    owner = _state.read_installation(PORT, state_dir=lab.roots.state)
    archive = owner.recovery_data()
    archive["files"][str(first.path)]["data"] = old_override.hex()
    archive["files"][str(prior.record)]["data"] = _io.encode_json(asdict(prior)).hex()
    owner.backup.write_bytes(_io.encode_json(archive))
    if pinned:
        owner.artifacts[str(owner.backup)] = _state.digest(owner.backup.read_bytes())
    else:
        del owner.artifacts[str(owner.backup)]
    owner.record.write_bytes(_io.encode_json(asdict(owner)))
    assert owner.baseline() == lab.device.original and lab.reboot(trial) == "record-test-boot"
    with pytest.raises((ValueError, PersistError), match="DisplayID"):
        lab.reboot(trial)
    assert lab.image.regenerate_calls == 2 and lab.image.images[str(trial.path)] == lab.device.candidate
    assert trial.path.read_bytes() == lab.device.candidate and lab.status()["pending_confirmation"]
    assert lab.remove("firmware", expected_installation_id=trial.installation_id)


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
def test_disconnected_cached_edid_is_not_an_installation_baseline(delivery, method):
    lab = delivery
    lab.status_path.write_bytes(b"disconnected\n")
    with pytest.raises(ConfirmGateError, match="not connected"):
        lab.install(method)
    assert not lab.roots.record(PORT).exists() and not lab.device.commands


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("active", [False, True])
def test_temporary_to_persistent_transition_preserves_the_original(delivery, method, active):
    lab = delivery
    candidate = display_variant()
    saved = system.write_edid_to_drm(PORT, candidate, confirm=True, activate=active)
    with pytest.raises(ConfirmGateError, match="restore-override"):
        lab.install(method, candidate)
    assert not lab.roots.record(PORT).exists() and lab.node.read_bytes() == candidate
    system.restore_override(system.load_override_snapshot(saved.backup_path), confirm=True)
    assert lab.edid_path.read_bytes() == DISPLAY
    result = lab.install(method, candidate)
    assert bytes.fromhex(json.loads(result.backup_path.read_bytes())["original"]) == DISPLAY
    assert lab.apply(result)
    assert lab.status()["apply_verified"] and lab.node.read_bytes() == candidate


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_equal_factory_bytes_require_an_actual_override_then_apply_is_idempotent(delivery, method):
    lab = delivery
    result = lab.install(method, DISPLAY)
    assert not lab.status()["apply_verified"] and not lab.node.read_bytes()
    assert lab.apply(result) and lab.apply(result)
    assert lab.status()["apply_verified"]
    assert lab.device.commands == [DISPLAY]


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_exact_replaced_generation_can_be_applied_without_a_reboot(delivery, method):
    lab = delivery
    first = lab.install(method, display_variant())
    assert lab.apply(first)
    replacement = lab.install(method, display_variant(2), expected_original=display_variant())
    with pytest.raises(ConfirmGateError, match="changed"):
        lab.apply(first)
    assert lab.apply(replacement)
    assert lab.device.commands == [display_variant(), b"reset", display_variant(2)]
    assert lab.node.read_bytes() == lab.edid_path.read_bytes() == display_variant(2)
    assert lab.status()["apply_verified"]


def test_replacing_a_reduced_generation_respects_full_original_limits(delivery):
    lab = delivery
    reduced = cap_refresh(parse_edid(DISPLAY), 100).raw
    assert reduced != DISPLAY
    assert lab.apply(lab.install("systemd", reduced))
    result = lab.install("systemd", DISPLAY, expected_original=reduced)
    assert lab.apply(result)
    assert lab.node.read_bytes() == lab.edid_path.read_bytes() == DISPLAY
    saved = next(
        snapshot for _, path in backup.list_backups(str(result.backup_path.parent))
        if (snapshot := system.load_override_snapshot(path)).baseline == DISPLAY
    )
    system.restore_override(saved, confirm=True)
    assert lab.node.read_bytes() == lab.edid_path.read_bytes() == reduced


def test_cli_reviews_replacement_against_the_owned_original_without_resetting(delivery, tmp_path, capsys):
    lab = delivery
    reduced = cap_refresh(parse_edid(DISPLAY), 100).raw
    first = lab.install("systemd", reduced)
    assert lab.apply(first)
    candidate = tmp_path / "candidate.bin"
    candidate.write_bytes(DISPLAY)
    request = ["persist", PORT, str(candidate), "--method", "systemd"]
    assert main([*request, "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert f"--previous-installation-id {first.installation_id}" in output and "verify the original" in output
    assert main([*request, "--confirm"]) == 64
    assert main([*request, "--previous-installation-id", "1" * 32, "--confirm"]) == 64
    assert lab.device.commands == [reduced] and first.path.read_bytes() == reduced
    assert main([*request, "--previous-installation-id", first.installation_id, "--confirm"]) == 0
    assert first.path.read_bytes() == DISPLAY and lab.device.commands == [reduced]
    lab.boot = str(uuid.uuid4())
    assert persist.run_grace_revert(
        PORT, state_dir=lab.roots.state, installation_id=lab.status()["installation_id"],
    ) == "record-test-boot"
    assert apply_installed(PORT, lab.status()["installation_id"], state_dir=lab.roots.state)
    assert lab.node.read_bytes() == DISPLAY


def _review_browser_vrr_replacement(lab, monkeypatch, reduced):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client
    from tests.web_helpers import delivery as reviewed

    first = lab.install("systemd", reduced)
    assert lab.apply(first)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    source = client.post("/api/read/" + PORT).json
    review = client.post("/api/modify", json={
        "edid_hex": reduced.hex(), "original_hex": reduced.hex(), "origin": source["origin"],
        "modifications": [{"type": "set_vrr_range", "extension": 2, "params": {"min_hz": 48, "max_hz": 120}}],
    }).json
    assert not review["review"]["can_activate"]
    packet = {**reviewed(review, reduced.hex()), "connector": PORT}
    assert client.post("/api/write", json={**packet, "confirm": True}).status_code == 400
    return client, first, review, {**packet, "method": "systemd"}


def test_browser_replacement_cannot_turn_into_a_direct_write_or_use_a_different_owner(delivery, monkeypatch):
    lab = delivery
    # Only narrow HDMI VRR. The retained 120 Hz timing supports the replacement.
    reduced = set_vrr_range(parse_edid(DISPLAY), 40, 100).raw
    client, first, review, request = _review_browser_vrr_replacement(lab, monkeypatch, reduced)
    assert review["review"]["replacement_id"] == first.installation_id
    plan = client.post("/api/persist", json={**request, "dry_run": True})
    assert plan.status_code == 200 and plan.json["previous_installation_id"] == first.installation_id
    for stale in (None, "b" * 32):
        denied = client.post("/api/persist", json={**request, "confirm": True, "previous_installation_id": stale})
        assert denied.status_code == 409
    assert first.path.read_bytes() == reduced and lab.device.commands == [reduced]
    result = client.post("/api/persist", json={
        **request, "confirm": True, "previous_installation_id": first.installation_id,
    })
    assert result.status_code == 200 and result.json["installation_id"] != first.installation_id
    assert lab.device.commands == [reduced] and first.path.read_bytes().hex() == review["edid_hex"]


def test_browser_replacement_requires_a_timing_supporting_the_new_vrr_maximum(delivery, monkeypatch):
    lab = delivery
    # The saved display can run at 120 Hz, but this document no longer lists it.
    reduced = cap_refresh(parse_edid(DISPLAY), 100).raw
    client, first, review, request = _review_browser_vrr_replacement(lab, monkeypatch, reduced)
    assert "replacement_id" not in review["review"]
    for options in ({"dry_run": True}, {"confirm": True, "previous_installation_id": first.installation_id}):
        denied = client.post("/api/persist", json={**request, **options})
        assert denied.status_code == 400 and "HDMI VRR maximum of 120 Hz" in denied.json["error"]
    assert lab.status()["installation_id"] == first.installation_id
    assert first.path.read_bytes() == lab.node.read_bytes() == reduced and lab.device.commands == [reduced]


@pytest.mark.parametrize("failure", ["ignored", "interrupt", "refused", "candidate_not_adopted"])
def test_failed_replacement_restores_prior_active_override(delivery, live, failure):
    lab = delivery
    assert lab.apply(lab.install("systemd", display_variant()))
    result = lab.install("systemd", display_variant(2))
    actions = {
        "ignored": ["ignore"], "interrupt": ["interrupt"], "refused": ["denied"],
        "candidate_not_adopted": ["adopt", "ignore"],
    }
    live.actions.extend(actions[failure])
    with pytest.raises(KeyboardInterrupt if failure == "interrupt" else OSError):
        lab.apply(result)
    assert not lab.roots.journal(PORT).exists()
    assert lab.node.read_bytes() == lab.edid_path.read_bytes() == display_variant()
    assert not lab.status()["apply_verified"]


def test_unmasking_reveals_swapped_monitor_never_sends_either_installation(delivery):
    lab = delivery
    assert lab.apply(lab.install("systemd", display_variant()))
    result = lab.install("systemd", display_variant(2))
    lab.device.original = display_variant(3)
    with pytest.raises(PersistError, match="Rollback incomplete"):
        lab.apply(result)
    assert lab.device.commands == [display_variant(), b"reset"]
    assert not lab.node.read_bytes() and lab.edid_path.read_bytes() == display_variant(3)
    assert lab.roots.journal(PORT).exists()


@pytest.mark.parametrize("tamper", ["owner", "bytes", "different_override"])
def test_replacement_cannot_authorize_foreign_or_damaged_prior_generation(delivery, tamper):
    lab = delivery
    assert lab.apply(lab.install("systemd", display_variant()))
    result = lab.install("systemd", display_variant(2))
    saved = json.loads(result.backup_path.read_bytes())
    if tamper == "owner":
        record = saved["files"][str(lab.roots.record(PORT))]
        owner = json.loads(bytes.fromhex(record["data"]))
        owner["connector"] = DP
        record["data"] = json.dumps(owner).encode().hex()
    elif tamper == "bytes":
        saved["files"][str(result.path)]["data"] = display_variant(3).hex()
    else:
        lab.node.write_bytes(display_variant(3))
    if tamper != "different_override":
        result.backup_path.write_text(json.dumps(saved))
    before = lab.node.read_bytes()
    with pytest.raises(PersistError, match="unrelated" if tamper == "different_override" else "backup changed"):
        lab.apply(result)
    assert lab.node.read_bytes() == before and lab.device.commands == [display_variant()]


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.parametrize("legacy", [False, True])
def test_grace_recovery_rejects_a_swapped_archive_even_if_the_original_edid_matches(delivery, method, legacy):
    lab = delivery
    first = lab.install(method, display_variant())
    result = lab.install(method, display_variant(2), install_grace=True)
    if legacy:
        path = lab.roots.record(PORT)
        record = json.loads(path.read_bytes())
        del record["artifacts"][str(result.backup_path)]
        path.write_text(json.dumps(record))
    assert lab.reboot(result) == "record-test-boot"
    backup_data = result.backup_path.read_bytes()
    result.backup_path.write_bytes(first.backup_path.read_bytes())
    with pytest.raises(PersistError, match="backup changed"):
        lab.reboot(result)
    assert result.path.read_bytes() == display_variant(2)
    assert lab.status()["pending_confirmation"]
    result.backup_path.write_bytes(backup_data)
    assert lab.reboot(result) == "reverted"
    assert first.path.read_bytes() == display_variant() and lab.status()["installation_id"] == first.installation_id


def test_copying_a_one_shot_witness_cannot_promote_a_trial(delivery):
    lab = delivery
    result = lab.install("udev", display_variant(), oneshot=True)
    _, _, applied, permanent, _ = lab.roots.trial_files(PORT)
    permanent.write_bytes(applied.read_bytes())
    args = dict(state_dir=lab.roots.state, expected_installation_id=result.installation_id, confirm=True)
    with pytest.raises(ConfirmGateError, match="Permanent one-shot"):
        persist.confirm_oneshot(PORT, **args)
    with pytest.raises(ConfirmGateError, match="Permanent one-shot"):
        lab.apply(result)
    assert lab.status()["pending_confirmation"] and not lab.status()["apply_verified"]
    assert lab.device.commands == [display_variant()]
    permanent.unlink()
    assert persist.confirm_oneshot(PORT, **args)
    lab.node.write_bytes(display_variant(2))
    with pytest.raises(ConfirmGateError, match="exact installed"):
        persist.confirm_oneshot(PORT, **args)


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("drift", ["disconnected", "reset", "newer", "changed_display"])
def test_matching_cached_bytes_do_not_short_circuit_live_apply(delivery, method, drift):
    lab = delivery
    result = lab.install(method, display_variant())
    assert lab.apply(result)
    if drift == "disconnected":
        lab.status_path.write_bytes(b"disconnected\n")
    elif drift == "reset":
        lab.node.write_bytes(b"")
    elif drift == "newer":
        lab.node.write_bytes(display_variant(3))
    else:
        lab.edid_path.write_bytes(display_variant(3))
    before = lab.node.read_bytes()
    status = lab.status()
    assert not status["apply_verified"]
    if drift == "disconnected":
        assert status["effective_hex"] is None
        if method == "udev":
            # Only the hotplug writer can release its own slot without a mode scan.
            assert lab.apply(result) is False
            assert lab.device.commands == [display_variant(), b"reset"] and not lab.node.read_bytes()
            assert lab.edid_path.read_bytes() == before
            return
    with pytest.raises(ConfirmGateError):
        lab.apply(result)
    assert lab.device.commands == [display_variant()] and lab.node.read_bytes() == before


@pytest.mark.parametrize("error", [FileNotFoundError, PermissionError])
def test_udev_release_refuses_lost_status_after_disconnect(delivery, monkeypatch, error):
    lab = delivery
    candidate = display_variant()
    result = lab.install("udev", candidate)
    assert lab.apply(result)
    lab.status_path.write_bytes(b"disconnected\n")
    observe = system.override_status
    read = system._read_file

    def denied(path, limit):
        if path == lab.status_path:
            raise PermissionError(path)
        return read(path, limit)

    def interrupted(connector):
        observed = observe(connector)
        assert not observed.connected and observed.override == candidate
        if error is FileNotFoundError:
            lab.status_path.unlink()
        else:
            monkeypatch.setattr(system, "_read_file", denied)
        return observed

    monkeypatch.setattr(system, "override_status", interrupted)
    with pytest.raises(error):
        lab.apply(result)
    assert lab.device.commands == [candidate] and lab.node.read_bytes() == candidate


def _trial(lab, method, oneshot):
    candidate = display_variant()
    if oneshot:
        result = lab.install(method, candidate, oneshot=True)
    else:
        result = lab.install(method, candidate, install_grace=True)
        with pytest.raises(ConfirmGateError, match="trial boot"):
            lab.apply(result)
        assert lab.reboot(result) == "record-test-boot"
        assert lab.apply(result)
    assert lab.status()["apply_verified"]
    keep = persist.confirm_oneshot if oneshot else persist.confirm_grace
    return partial(keep, PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=result.installation_id)


@pytest.mark.parametrize("method,oneshot", [("systemd", False), ("udev", False), ("udev", True)])
@pytest.mark.parametrize("drift", ["reset", "replaced", "disconnect", "late_disconnect"])
def test_confirm_requires_both_properties_through_commit(delivery, monkeypatch, method, oneshot, drift):
    lab = delivery
    keep = _trial(lab, method, oneshot)
    record = lab.roots.record(PORT)
    before = record.read_bytes()
    if drift == "late_disconnect":
        publish = _io.Transaction.publish

        def disconnect(self, path, data, **kwargs):
            publish(self, path, data, **kwargs)
            if path == record:
                lab.status_path.write_bytes(b"disconnected\n")

        monkeypatch.setattr(_io.Transaction, "publish", disconnect)
    elif drift == "disconnect":
        lab.status_path.write_bytes(b"disconnected\n")
    else:
        lab.node.write_bytes(display_variant(2) if drift == "replaced" else b"")
    with pytest.raises(ConfirmGateError, match="exact installed"):
        keep()
    assert record.read_bytes() == before and not lab.roots.journal(PORT).exists()
    status = lab.status()
    assert status["pending_confirmation"] and not status["apply_verified"]
    if oneshot:
        assert not lab.roots.trial_files(PORT)[3].exists()
    else:
        files = lab.roots.grace_files(PORT)
        assert all(path.exists() for path in files) and files[-1].name in lab.services.enabled
    assert lab.device.commands == [display_variant()]


def test_unprivileged_observation_can_preview_but_never_claim_activation(delivery, monkeypatch):
    lab = delivery

    def denied(connector):
        raise PermissionError("debugfs")

    with monkeypatch.context() as user:
        user.setattr(os, "geteuid", lambda: 1000)
        user.setattr(system, "override_status", denied)
        assert persist.preflight_candidate(
            PORT, display_variant(), "systemd", expected_original=DISPLAY, roots=lab.roots,
        ) is None
        assert not lab.roots.record(PORT).exists()
    keep = _trial(lab, "systemd", False)
    monkeypatch.setattr(system, "override_status", denied)
    status = lab.status()
    assert not status["apply_verified"] and status["effective_hex"] == display_variant().hex()
    assert any("administrator" in message for message in status["access_notes"])
    assert not status["issues"] and status["verification_access_limited"]
    assert status["state_label"] == "access_limited"
    with pytest.raises(PermissionError):
        keep()
    assert lab.status()["pending_confirmation"]


def test_firmware_rejects_stale_disconnected_bytes_without_debugfs(delivery):
    lab = delivery
    lab.node.unlink()
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    assert lab.status()["apply_verified"]
    lab.status_path.write_bytes(b"disconnected\n")
    assert not lab.status()["apply_verified"]
    args = dict(state_dir=lab.roots.state, expected_installation_id=result.installation_id, confirm=True)
    with pytest.raises(ConfirmGateError, match="exact installed"):
        persist.confirm_grace(PORT, **args)
    lab.status_path.write_bytes(b"connected\n")
    assert persist.confirm_grace(PORT, **args)
    assert not lab.device.commands and not lab.node.exists()


@pytest.mark.parametrize("overlay", [DISPLAY, display_variant()])
def test_firmware_refuses_a_staged_or_matching_live_override(delivery, overlay):
    lab = delivery
    lab.node.write_bytes(overlay)
    with pytest.raises(ConfirmGateError, match="takes precedence"):
        lab.install("firmware", display_variant())
    assert not lab.loader.args and not lab.image.images
    lab.node.write_bytes(b"")
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    lab.node.write_bytes(overlay)
    status = lab.status()
    assert not status["apply_verified"] and any("takes precedence" in x for x in status["issues"])
    with pytest.raises(ConfirmGateError, match="takes precedence"):
        persist.confirm_grace(PORT, confirm=True, state_dir=lab.roots.state,
                              expected_installation_id=result.installation_id)
    assert lab.status()["pending_confirmation"]
    assert lab.reboot(result) == "reverted"
    assert lab.node.read_bytes() == overlay and not lab.device.commands


def test_unprivileged_firmware_preview_defers_only_debugfs_access(delivery, monkeypatch):
    lab = delivery

    def denied(connector):
        raise PermissionError("debugfs")

    with monkeypatch.context() as limited:
        limited.setattr(system, "override_status", denied)
        limited.setattr(os, "geteuid", lambda: 1000)
        assert persist.preflight_candidate(
            PORT, display_variant(), "firmware", roots=lab.roots, expected_original=DISPLAY,
            bootloader=lab.loader, initramfs=lab.image,
        ) is None
        assert not lab.roots.record(PORT).exists() and not lab.loader.args and not lab.image.registered
        limited.setattr(os, "geteuid", lambda: 0)
        with pytest.raises(PermissionError):
            lab.install("firmware", display_variant())
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    monkeypatch.setattr(system, "override_status", denied)
    with monkeypatch.context() as user:
        user.setattr(os, "geteuid", lambda: 1000)
        status = lab.status()
        assert not status["apply_verified"] and any("administrator" in note for note in status["access_notes"])
        assert not status["issues"] and status["verification_access_limited"]
        assert status["state_label"] == "access_limited"
    with pytest.raises(PermissionError):
        persist.confirm_grace(PORT, confirm=True, state_dir=lab.roots.state,
                              expected_installation_id=result.installation_id)
    assert lab.status()["pending_confirmation"] and not lab.device.commands


def test_firmware_disambiguates_lockdown_and_unexpected_permission_loss(delivery, monkeypatch):
    lab = delivery

    def denied(connector):
        raise PermissionError("debugfs")

    monkeypatch.setattr(system, "override_status", denied)
    with pytest.raises(PermissionError):
        lab.install("firmware", display_variant())
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "integrity")
    lab.install("firmware", display_variant())
    lab.edid_path.write_bytes(display_variant())
    assert lab.status()["apply_verified"]
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "unknown")
    assert not lab.status()["apply_verified"]
    assert lab.remove("firmware")


def _parameter(lab, module, name, data):
    path = lab.kernel_root / "sys/module" / module / "parameters" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("runtime", [b"", b"HDMI-A-1:foreign", b"HDMI-A:foreign,{owned}", b"{owned} extra"])
def test_runtime_mapping_must_select_the_exact_owned_edid(delivery, runtime):
    lab = delivery
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    owned = persist.get_firmware_kernel_param(PORT).partition("=")[2].encode()
    param = _parameter(lab, "drm", "edid_firmware", runtime.replace(b"{owned}", owned) + b"\n")
    status = lab.status()
    assert status["firmware_kernel_arg_current_boot"] and status["firmware_image_verified"]
    assert status["firmware_runtime_mapping"] is False and not status["apply_verified"]
    assert any("differs from the boot" in x for x in status["issues"])
    args = dict(state_dir=lab.roots.state, expected_installation_id=result.installation_id, confirm=True)
    with pytest.raises(ConfirmGateError, match="running DRM"):
        persist.confirm_grace(PORT, **args)
    assert lab.status()["pending_confirmation"]
    param.write_bytes(b"DP-1:a," + owned + b"\n\n")
    assert lab.status()["firmware_runtime_mapping"] is True
    assert persist.confirm_grace(PORT, **args)


def test_firmware_replacement_refuses_runtime_drift_or_unreadable_selection(delivery):
    lab = delivery
    original = lab.install("firmware", display_variant())
    lab.edid_path.write_bytes(display_variant())
    param = _parameter(lab, "drm", "edid_firmware", b"HDMI-A-1:foreign\n")
    with pytest.raises(ConfirmGateError, match="running DRM"):
        lab.install("firmware", display_variant(2))
    param.unlink()
    param.mkdir()
    status = lab.status()
    assert not status["apply_verified"] and status["installation_id"] == original.installation_id
    assert any("Cannot verify the running DRM" in x for x in status["issues"])
    assert lab.remove("firmware")


@pytest.mark.parametrize("change,reason", [
    ("mapping", "running DRM"),
    ("missing", "parameter disappeared"),
    ("alias", "Ambiguous firmware selector"),
    ("shadow", "takes precedence"),
])
def test_firmware_confirmation_restores_recovery_if_runtime_changes_during_commit(
    delivery, monkeypatch, tmp_path, change, reason,
):
    lab = delivery
    root = tmp_path / "firmware"
    lab.roots = replace(lab.roots, firmware=str(root / "edid"))
    conflict = root / "updates" / lab.image.releases[0] / "edid" / f"{PORT}.bin"
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    owned = persist.get_firmware_kernel_param(PORT).partition("=")[2].encode()
    parameter = _parameter(lab, "drm", "edid_firmware", owned + b"\n")
    assert lab.status()["apply_verified"]
    record = lab.roots.record(PORT)
    before = record.read_bytes()
    publish = _io.Transaction.publish

    def change_selection(self, path, data, **kwargs):
        publish(self, path, data, **kwargs)
        if path != record:
            return
        if change == "mapping":
            parameter.write_bytes(b"\n")
        elif change == "missing":
            parameter.unlink()
        elif change == "alias":
            lab.connectors.append("card1-HDMI-A-1")
        else:
            conflict.parent.mkdir(parents=True)
            conflict.write_bytes(DISPLAY)

    monkeypatch.setattr(_io.Transaction, "publish", change_selection)
    with pytest.raises(ConfirmGateError, match=reason):
        persist.confirm_grace(PORT, confirm=True, state_dir=lab.roots.state,
                              expected_installation_id=result.installation_id)
    assert record.read_bytes() == before and not lab.roots.journal(PORT).exists()
    files = lab.roots.grace_files(PORT)
    assert all(path.exists() for path in files) and files[-1].name in lab.services.enabled
    assert lab.status()["pending_confirmation"] and not lab.status()["apply_verified"]
    assert lab.image.regenerate_calls == 1 and not lab.device.commands
    if change == "shadow":
        assert conflict.read_bytes() == DISPLAY


@pytest.mark.parametrize("custom", [False, True])
def test_later_firmware_conflict_blocks_confirmation_but_allows_removal(delivery, tmp_path, custom):
    lab = delivery
    root = tmp_path / "firmware"
    lab.roots = replace(lab.roots, firmware=str(root / "edid"))
    # A custom search directory equal to the selected root resolves to the managed file.
    param = _parameter(lab, "firmware_class", "path", os.fsencode(root) + b"\n")
    result = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(result) == "record-test-boot"
    lab.edid_path.write_bytes(display_variant())
    assert lab.status()["apply_verified"]
    if custom:
        prefix = tmp_path / "custom"
        param.write_bytes(os.fsencode(prefix) + b"\n\n")
    else:
        prefix = root / "updates" / lab.image.releases[0]
    conflict = prefix / "edid" / f"{PORT}.bin"
    conflict.parent.mkdir(parents=True)
    conflict.write_bytes(DISPLAY)
    status = lab.status()
    assert status["firmware_image_verified"] and not status["firmware_install_effective"]
    assert any("takes precedence" in x for x in status["issues"])
    with pytest.raises(ConfirmGateError):
        persist.confirm_grace(PORT, confirm=True, state_dir=lab.roots.state,
                              expected_installation_id=result.installation_id)
    assert lab.status()["pending_confirmation"] and lab.reboot(result) == "reverted"
    assert conflict.read_bytes() == DISPLAY and not lab.loader.args


def test_firmware_race_while_regenerating_rolls_back_managed_files(delivery, tmp_path, monkeypatch):
    lab = delivery
    root = tmp_path / "firmware"
    lab.roots = replace(lab.roots, firmware=str(root / "edid"))
    conflict = root / "updates" / "edid" / f"{PORT}.bin"
    regenerate = lab.image.regenerate

    def shadow():
        regenerate()
        conflict.parent.mkdir(parents=True)
        conflict.write_bytes(DISPLAY)

    monkeypatch.setattr(lab.image, "regenerate", shadow)
    with pytest.raises(PersistError, match="takes precedence"):
        lab.install("firmware", display_variant())
    assert conflict.read_bytes() == DISPLAY and not lab.loader.args and not lab.image.images
    assert not lab.roots.record(PORT).exists() and not lab.roots.primary(PORT, "firmware")[0].exists()


def test_browser_installation_refusal_includes_recovery_action(delivery, monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client
    from tests.web_helpers import delivery as reviewed

    lab = delivery
    system.write_edid_to_drm(PORT, display_variant(), confirm=True, activate=True)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    report = client.post("/api/read/" + PORT)
    assert report.status_code == 200
    request = {**reviewed(report.json), "connector": PORT, "method": "systemd", "dry_run": True}
    response = client.post("/api/persist", json=request)
    assert response.status_code == 409 and response.json["code"] == "confirmation_refused"
    assert "restore-override" in response.json["error"] and "Save your candidate" in response.json["error"]
    assert not lab.roots.record(PORT).exists() and lab.device.commands == [display_variant()]


@pytest.mark.parametrize("missing,after_override", [
    ("edid_path", False), ("status_path", False), ("edid_path", True), ("status_path", True), ("node", True),
])
def test_interrupted_probe_cannot_hide_a_matching_debugfs_override(delivery, monkeypatch, missing, after_override):
    lab = delivery
    lab.node.write_bytes(DISPLAY)
    assert system.override_status(PORT).active
    target = getattr(lab, missing)
    read = system._read_file

    def interrupt_once(path, limit):
        nonlocal attempted, interrupted
        if path == lab.node:
            attempted = True  # The endpoint has already been identified.
        if path == target and attempted == after_override and not interrupted:
            interrupted = True
            detached = path.rename(path.with_name(path.name + ".detached"))
            try:
                return read(path, limit)
            finally:
                detached.rename(path)
        return read(path, limit)

    monkeypatch.setattr(system, "_read_file", interrupt_once)
    for check in (system.override_status, partial(_state._check_firmware_display, reported=DISPLAY)):
        attempted = interrupted = False
        with pytest.raises(ValueError, match="changed"):
            check(PORT)
        assert interrupted
    with pytest.raises(ConfirmGateError, match="takes precedence"):
        _state._check_firmware_display(PORT, DISPLAY)
    assert lab.edid_path.read_bytes() == lab.node.read_bytes() == DISPLAY and not lab.device.commands


@pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
def test_removed_firmware_cannot_become_a_new_original(delivery, method):
    lab = delivery
    edited = display_variant()
    first = lab.install("firmware", edited)
    owned = persist.get_firmware_kernel_param(PORT).partition("=")[2].encode()
    param = _parameter(lab, "drm", "edid_firmware", b"DP-2:other," + owned + b"\n")
    lab.edid_path.write_bytes(edited)
    assert lab.remove("firmware")
    assert not first.path.exists() and not lab.roots.record(PORT).exists()

    # The boot configuration is clean, but the running kernel still selects the old file.
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        persist.preflight_candidate(
            PORT, edited, method, roots=lab.roots, expected_original=edited,
            bootloader=lab.loader, initramfs=lab.image,
        )
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.install(method, edited)
    assert not lab.roots.record(PORT).exists() and not lab.loader.args and not lab.image.registered
    assert lab.edid_path.read_bytes() == edited and not lab.device.commands

    # A fresh boot can still have a mapping for a different connector.
    param.write_bytes(b"DP-2:other\n")
    lab.edid_path.write_bytes(DISPLAY)
    assert lab.install(method, edited).path.read_bytes() == edited


@pytest.mark.parametrize("mapping", [
    b"HDMI-A:manual,HDMI-A-1:other",
    b"DP-2:other,default.bin,,",
    b"HDMI-A-1:edid/card1-HDMI-A-1.bin",
])
def test_first_install_refuses_a_manual_or_shared_firmware_mapping(delivery, mapping):
    lab = delivery
    _parameter(lab, "drm", "edid_firmware", mapping + b"\n")
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.install("systemd", display_variant())
    assert not lab.roots.record(PORT).exists() and not lab.device.commands
    assert not any(path.exists() for path in lab.roots.primary(PORT, "systemd"))


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_local_writer_rejects_foreign_firmware_but_allows_cleanup(delivery, method):
    lab = delivery
    candidate = display_variant()
    result = lab.install(method, candidate)
    param = _parameter(lab, "drm", "edid_firmware", b"HDMI-A-1:foreign\n")
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.apply(result)
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.install(method, display_variant(2))
    assert not lab.device.commands and result.path.read_bytes() == candidate

    param.write_bytes(b"DP-2:other\n")
    assert lab.apply(result) and lab.status()["apply_verified"]
    param.write_bytes(b"HDMI-A-1:foreign\n")
    status = lab.status()
    assert not status["apply_verified"] and status["pre_install_sha256"] is None
    assert any("Reboot without this mapping" in issue for issue in status["issues"])
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.apply(result)  # A matching active slot must not bypass the check.
    assert lab.device.commands == [candidate]
    if method == "udev":
        lab.status_path.write_bytes(b"disconnected\n")
        assert lab.apply(result) is False and not lab.node.read_bytes()
    assert lab.remove(method, expected_installation_id=result.installation_id)
    assert param.read_bytes() == b"HDMI-A-1:foreign\n" and result.backup_path.exists()


@pytest.mark.parametrize("oneshot", [False, True])
def test_firmware_appearing_during_apply_rolls_back_the_live_write(delivery, monkeypatch, oneshot):
    lab = delivery
    write = system.write_edid_to_drm
    param = _parameter(lab, "drm", "edid_firmware", b"\n")
    candidate = display_variant()

    def interfere(*args, **kwargs):
        snapshot = write(*args, **kwargs)
        param.write_bytes(b"shared.bin\n")
        return snapshot

    monkeypatch.setattr(system, "write_edid_to_drm", interfere)
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        if oneshot:
            lab.install("udev", candidate, oneshot=True)
        else:
            lab.apply(lab.install("systemd", candidate))
    assert lab.device.commands == [candidate, b"reset"]
    assert not lab.node.read_bytes() and lab.edid_path.read_bytes() == DISPLAY
    if oneshot:
        assert not lab.roots.record(PORT).exists()
        assert not any(path.exists() for path in lab.roots.primary(PORT, "udev", oneshot=True))
    else:
        assert lab.roots.record(PORT).exists() and not lab.status()["apply_verified"]
    assert not any(path.exists() for path in lab.roots.trial_files(PORT))
    assert not lab.roots.journal(PORT).exists() and param.read_bytes() == b"shared.bin\n"


@pytest.mark.parametrize("method,oneshot", [("systemd", False), ("udev", True)])
def test_local_confirmation_rechecks_firmware_after_publishing(delivery, monkeypatch, method, oneshot):
    lab = delivery
    keep = _trial(lab, method, oneshot)
    record = lab.roots.record(PORT)
    before = record.read_bytes()
    publish = _io.Transaction.publish

    def interfere(self, path, data, **kwargs):
        publish(self, path, data, **kwargs)
        if path == record:
            _parameter(lab, "drm", "edid_firmware", b"HDMI-A-1:foreign\n")

    monkeypatch.setattr(_io.Transaction, "publish", interfere)
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        keep()
    assert record.read_bytes() == before and not lab.roots.journal(PORT).exists()
    status = lab.status()
    assert status["pending_confirmation"] and not status["apply_verified"]
    assert lab.device.commands == [display_variant()]


def test_grace_can_retry_local_recovery_after_a_foreign_mapping_is_removed(delivery):
    lab = delivery
    prior = lab.install("systemd", display_variant())
    trial = lab.install("systemd", display_variant(2), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    param = _parameter(lab, "drm", "edid_firmware", b"HDMI-A-1:foreign\n")
    with pytest.raises(PersistError, match="Reboot without this mapping"):
        lab.reboot(trial)
    assert lab.status()["installation_id"] == trial.installation_id
    assert trial.path.read_bytes() == display_variant(2) and not lab.roots.journal(PORT).exists()
    assert param.read_bytes() == b"HDMI-A-1:foreign\n" and not lab.device.commands

    param.write_bytes(b"\n")
    assert lab.reboot(trial) == "reverted"
    assert lab.status()["installation_id"] == prior.installation_id
    assert prior.path.read_bytes() == display_variant() and prior.backup_path.exists()


@pytest.mark.parametrize("group", [False, True])
def test_last_display_read_rechecks_firmware_for_every_local_install(delivery, monkeypatch, group):
    lab, roots = delivery, delivery.roots
    read = system.override_status
    ports = [PORT, DP] if group else [PORT]
    param = _parameter(lab, "drm", "edid_firmware", b"\n")

    def interfere(connector):
        observed = read(connector)
        if connector == ports[-1] and roots.record(connector).exists():
            param.write_bytes(b"HDMI-A-1:foreign\n")
        return observed

    monkeypatch.setattr(system, "override_status", interfere)
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        if group:
            edits = [system.DisplayEdit(port, DISPLAY, display_variant()) for port in ports]
            persist.install_group(edits, roots=roots, confirm=True)
        else:
            lab.install("systemd", display_variant())
    for port in ports:
        files = [roots.record(port), roots.journal(port), *roots.primary(port, "systemd"), *roots.grace_files(port)]
        assert not any(path.exists() for path in files)
    assert not roots.journal("group").exists() and not lab.services.enabled
    assert not lab.device.commands and param.read_bytes() == b"HDMI-A-1:foreign\n"


def test_prefix_and_fallback_can_mask_a_port_without_proving_ownership(delivery):
    port = "card0-DP-10"
    arg = persist.get_firmware_kernel_param(port)
    owned = arg.partition("=")[2].encode()
    path = owned.partition(b":")[2]
    param = _parameter(delivery, "drm", "edid_firmware", b"DP-1:" + path + b"," + owned + b"\n")
    assert _kernel.running_firmware_override(port)
    assert _kernel.running_firmware_mapping(arg) is False
    param.write_bytes(owned + b"\n,DP-1:other\n")
    assert _kernel.running_firmware_mapping(arg) is True
    param.write_bytes(path + b",,\n")
    assert _kernel.running_firmware_override(port)
    assert _kernel.running_firmware_mapping(arg) is False
    # A newline-only fallback beats the earlier filename, then loses its one newline.
    param.write_bytes(path + b",\n\n")
    assert not _kernel.running_firmware_override(port)


def test_full_sysfs_value_cannot_prove_a_filename_with_an_ambiguous_newline(delivery):
    from mmap import PAGESIZE

    arg = persist.get_firmware_kernel_param(PORT)
    tail = b"," + arg.partition("=")[2].encode() + b"\n\n"
    param = _parameter(delivery, "drm", "edid_firmware", tail.rjust(PAGESIZE - 1, b"x"))
    with pytest.raises(OSError, match="stored newline"):
        _kernel.running_firmware_mapping(arg)
    param.write_bytes(tail.rjust(PAGESIZE - 2, b"x"))
    assert _kernel.running_firmware_mapping(arg) is True


def test_status_does_not_recommend_a_refused_first_installation(delivery, monkeypatch, capsys):
    lab = delivery
    roots = lab.roots
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=roots.state, firmware_dir=roots.firmware,
        edid_dir=roots.overrides, service_dir=roots.services, rules_dir=roots.rules,
    ))
    monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "test")
    monkeypatch.setattr(persist, "auto_select_method", lambda connector: ("udev", None, None, False))
    arg = persist.get_firmware_kernel_param(PORT)
    lab.loader.args.add(arg)
    param = _parameter(lab, "drm", "edid_firmware", arg.partition("=")[2].encode() + b"\n")
    assert main(["persist-status", PORT, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    item, = result["connectors"]
    assert result["recommended_method"] is item["recommended_method"] is None
    assert item["recommendation_error"] and item["installation_id"] is None
    issue, = item["issues"]
    assert "Reboot without this mapping" in issue
    param.write_bytes(b"DP-2:other\n")
    # The status reader still sees the boot mapping even when the live selection changed.
    assert any("The running kernel has a mapping" in issue for issue in lab.status()["issues"])
    lab.loader.args.clear()
    param.write_bytes(b"DP-2:other,shared.bin\n")
    assert main(["persist-status", PORT, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_method"] is None
    param.write_bytes(b"DP-2:other\n")
    assert main(["persist-status", PORT, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_method"] == "udev"


@pytest.mark.parametrize("denied", [False, True])
def test_browser_explains_an_unreadable_firmware_setting_before_install(delivery, monkeypatch, denied):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client
    from tests.web_helpers import delivery as reviewed

    lab = delivery
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    report = client.post("/api/read/" + PORT)
    assert report.status_code == 200
    payload = {**reviewed(report.json), "connector": PORT, "method": "systemd"}
    if denied:
        def inaccessible(selector):
            raise PermissionError("Cannot read this parameter")

        monkeypatch.setattr(_kernel, "_running_selection", inaccessible)
    else:
        param = lab.kernel_root / "sys/module/drm/parameters/edid_firmware"
        param.mkdir(parents=True)
    for flags in ({"dry_run": True}, {"confirm": True, "previous_installation_id": None}):
        response = client.post("/api/persist", json={**payload, **flags})
        assert response.status_code == 409 and response.json["code"] == "confirmation_refused"
        assert "edid_firmware" in response.json["error"]
        assert response.json["error"] in lab.status()["issues"]
        assert not lab.roots.record(PORT).exists() and not lab.device.commands


@pytest.mark.parametrize("pin", [{}, {"previous_installation_id": None}])
def test_web_first_install_cannot_overwrite_an_installation_staged_after_preview(delivery, monkeypatch, pin):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client
    from tests.web_helpers import delivery as reviewed

    lab = delivery
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", system.read_edid_from_drm)
    client = authenticated_client(create_app())
    read = client.post("/api/read/" + PORT)
    assert read.status_code == 200
    payload = {**reviewed(read.json), "connector": PORT, "method": "systemd"}
    preview = client.post("/api/persist", json={**payload, "dry_run": True})
    assert preview.status_code == 200 and preview.json["previous_installation_id"] is None

    # The connector still reports the original display. The saved installation changed.
    staged = lab.install("systemd", display_variant())
    record = lab.roots.record(PORT).read_bytes()
    saved = staged.path.read_bytes()
    assert lab.edid_path.read_bytes() == DISPLAY
    response = client.post("/api/persist", json={**payload, **pin, "confirm": True})
    assert response.status_code == 409 and response.json["code"] == "confirmation_refused"
    assert lab.roots.record(PORT).read_bytes() == record and staged.path.read_bytes() == saved


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
def test_cli_confirmation_requires_the_exact_staged_installation(delivery, method, monkeypatch, tmp_path, capsys):
    lab = delivery
    if method != "systemd":
        name = "install_udev_override" if method == "udev" else "install_firmware_edid"
        options = {**lab.options(method), "grace_service_dir": lab.roots.services}
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), **options))
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
    source = tmp_path / "candidate.bin"
    source.write_bytes(display_variant(2))
    request = ["persist", PORT, str(source), "--method", method]
    assert main([*request, "--dry-run"]) == 0
    assert "--previous-installation-id" not in capsys.readouterr().out
    assert main([*request, "--confirm", "--previous-installation-id", "a" * 32]) == 64
    assert not lab.roots.record(PORT).exists()

    staged = lab.install(method, display_variant())
    record = lab.roots.record(PORT).read_bytes()
    assert lab.edid_path.read_bytes() == DISPLAY
    pin = ["--previous-installation-id", staged.installation_id]
    assert main([*request, "--dry-run", *pin]) == 64
    assert main([*request, "--confirm", "--previous-installation-id", "invalid"]) == 64
    assert main([*request, "--confirm"]) == 64
    assert main([*request, "--confirm", "--previous-installation-id", "f" * 32]) == 64
    assert lab.roots.record(PORT).read_bytes() == record and staged.path.read_bytes() == display_variant()
    assert main([*request, "--confirm", *pin]) == 0
    assert staged.path.read_bytes() == source.read_bytes()
    assert lab.status()["installation_id"] != staged.installation_id and not lab.device.commands


@pytest.mark.parametrize("artifact", ["script", "unit", "mapping", "registration"])
def test_missing_owner_is_reported_for_remaining_installation_artifacts(delivery, monkeypatch, capsys, artifact):
    lab = delivery
    roots = lab.roots
    monkeypatch.setattr("edid_wizard.persist.status.Paths", partial(Paths, scripts=roots.scripts))
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=roots.state, firmware_dir=roots.firmware,
        edid_dir=roots.overrides, service_dir=roots.services, rules_dir=roots.rules,
    ))
    monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "test")
    if artifact == "mapping":
        # The new mapping applies only to the next boot.
        future = type(lab.loader)()
        future.args.add(persist.get_firmware_kernel_param(PORT))
        monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: future)
    elif artifact == "registration":
        monkeypatch.setattr(persist, "_resolve_status_initramfs_backend", lambda: lab.image)
        lab.image.register_firmware_file(str(roots.primary(PORT, "firmware")[0]))
    else:
        orphan = roots.primary(PORT, "udev")[2 if artifact == "script" else 3]
        orphan.parent.mkdir(parents=True, exist_ok=True)
        orphan.write_bytes(b"saved helper")
    assert main(["persist-status", PORT, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    item, = report["connectors"]
    assert item["installation_id"] is None and item["state_label"] == "mismatch_needs_investigation"
    assert any("record" in issue for issue in item["issues"])
    assert item["recommended_method"] is report["recommended_method"] is None


def test_permission_to_check_an_override_is_distinct_from_a_missing_endpoint(tmp_path, monkeypatch):
    import os

    from edid_wizard import _lockdown

    endpoint = str(tmp_path / "edid_override")
    monkeypatch.setattr(_lockdown, "detect_lockdown_mode", lambda: None)
    assert not _lockdown.probe_debugfs_writable(endpoint)
    real_stat = os.stat

    def restricted(path, *args, **kwargs):
        if path == endpoint:
            raise PermissionError("Cannot inspect debugfs")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", restricted)
    with pytest.raises(PermissionError, match="administrator"):
        _lockdown.probe_debugfs_writable(endpoint)
    monkeypatch.setattr(_lockdown, "detect_lockdown_mode", lambda: "integrity")
    assert not _lockdown.probe_debugfs_writable(endpoint)


@pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
def test_missing_or_incomplete_boot_options_cannot_prove_a_clean_baseline(delivery, method):
    lab = delivery
    _parameter(lab, "drm", "edid_firmware", b"\n")
    command = lab.kernel_root / "proc/cmdline"
    edited = display_variant()

    def review():
        return persist.preflight_candidate(
            PORT, edited, method, roots=lab.roots, expected_original=DISPLAY,
            bootloader=lab.loader, initramfs=lab.image,
        )

    assert review() is None
    command.unlink()
    for data in (None, b"", b"quiet"):
        if data is not None:
            command.write_bytes(data)
        with pytest.raises(ConfirmGateError, match="/proc/cmdline"):
            review()
        with pytest.raises(ConfirmGateError, match="/proc/cmdline"):
            lab.install(method, edited)
        assert any("/proc/cmdline" in issue for issue in lab.status()["issues"])
        assert not lab.roots.record(PORT).exists() and not lab.loader.args and not lab.image.registered
        assert not any(path.exists() for path in lab.roots.primary(PORT, method))
        assert lab.edid_path.read_bytes() == DISPLAY and not lab.device.commands
    command.write_bytes(b"\n")
    assert review() is None
    assert lab.install(method, edited).path.read_bytes() == edited


@pytest.mark.parametrize("setting", [
    'drm.edid_firmware="HDMI-A-1:edid/manual.bin"',
    'drm.edid_firmware=DP-1:other.bin,fallback.bin',
    'drm.edid-firmware=HDMI-A:monitor.bin',
])
def test_clearing_parameter_after_boot_does_not_establish_a_clean_baseline(delivery, setting):
    lab = delivery
    _parameter(lab, "drm", "edid_firmware", b"\n")
    command = lab.kernel_root / "proc/cmdline"
    command.write_text(f"quiet {setting} -- drm.edid_firmware=\n", encoding="ascii")
    with pytest.raises(ConfirmGateError, match="Reboot without this mapping"):
        lab.install("systemd", display_variant())
    assert not lab.roots.record(PORT).exists() and not lab.device.commands
    assert any("Reboot without this mapping" in issue for issue in lab.status()["issues"])

    # Built-in DRM would ignore the final option. A loadable module can still use it.
    command.write_text(f"{setting} drm.edid_firmware=DP-1:other.bin -- {setting}\n", encoding="ascii")
    assert _kernel.running_firmware_override(PORT)
    command.write_text(f"{setting} drm.edid_firmware=DP-1:other.bin -- quiet\n", encoding="ascii")
    assert not _kernel.running_firmware_override(PORT)
    assert lab.install("systemd", display_variant()).path.is_file()
