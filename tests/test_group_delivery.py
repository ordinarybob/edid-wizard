"""HTTP display groups, with real review, rollback and recovery on temporary endpoints."""

from __future__ import annotations

import hashlib
import shlex
import threading
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from unittest.mock import Mock

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import PersistenceRollbackError, PersistError
from edid_wizard.persist import _state
from tests import test_direct_activation
from tests.test_direct_transactions import DP, HDMI, _change

pytest.importorskip("flask")

from edid_wizard.web.app import create_app  # noqa: E402
from tests.web_helpers import authenticated_client, delivery  # noqa: E402

live = test_direct_activation.live
immediate = test_direct_activation.immediate


@pytest.fixture
def client(live, monkeypatch):
    options = live.device.options
    read = partial(system.read_edid_from_drm, drm_base=options["drm_base"])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    for name in ("override_status", "review_restore_override", "restore_override", "review_bypass", "bypass_override"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **options))
    monkeypatch.setattr(system, "write_trial", partial(system.write_trial, **options))
    monkeypatch.setattr(system, "write_group_trial", partial(system.write_group_trial, **options))
    monkeypatch.setattr(_state, "read_installation", lambda connector: None)
    monkeypatch.setattr(persist, "preflight_install", lambda *_: pytest.fail("Reached persistence backend"))
    browser = authenticated_client(create_app())
    try:
        yield browser
    finally:
        for trial in browser.get("/api/trials").json["trials"]:
            if trial["pending_confirmation"]:
                _decide(browser, trial, "undo")


def _review(client, connector, candidate):
    source = client.post("/api/read/" + connector).json
    response = client.post("/api/modify", json={
        "original_hex": source["edid_hex"], "origin": source["origin"],
        "edid_hex": candidate.hex(), "modifications": [],
    })
    assert response.status_code == 200
    return {**delivery(response.json, source["edid_hex"]), "connector": connector}


@pytest.fixture
def group(client, live):
    # Reverse the endpoint lock order and give two identical models distinct edits.
    edits = [_review(client, HDMI, live.device.previous), _review(client, DP, live.device.candidate)]
    return {"displays": edits, "confirm": True}


def _decide(client, trial, decision):
    return client.post("/api/trial", json={"trial_id": trial["trial_id"], "decision": decision})


def _check_endpoints(device, *, kept=False):
    for name, requested in ((HDMI, device.previous), (DP, device.candidate)):
        assert device.node(name).read_bytes() == (requested if kept else b"")
        assert (device.drm / name / "edid").read_bytes() == (requested if kept else device.original)


def _check_recovery(trial, device):
    assert {"connector", "sha256", "backup_path", "recovery_command"}.isdisjoint(trial)
    assert [target["connector"] for target in trial["targets"]] == [HDMI, DP]
    for item, raw in zip(trial["targets"], (device.previous, device.candidate), strict=True):
        assert item["sha256"] == hashlib.sha256(raw).hexdigest()
        snapshot = system.load_override_snapshot(item["backup_path"])
        assert snapshot.connector == item["connector"] and snapshot.original == device.original
        assert snapshot.applied == raw and snapshot.activate and snapshot.previous is None
        assert shlex.split(item["recovery_command"]) == [
            "sudo", _state.admin_cli(), "restore-override", item["backup_path"], "--confirm",
        ]


@pytest.mark.parametrize(("decision", "state"), [("keep", "kept"), ("undo", "reverted")])
def test_group_shared_decision_and_ordered_recovery(client, group, live, decision, state):
    response = client.post("/api/write-group", json=group)
    assert response.status_code == 200, response.json
    trial = response.json
    assert trial["pending_confirmation"] and trial["apply_verified"] and trial["state"] == "pending"
    assert 0 < trial["seconds_remaining"] <= trial["timeout_seconds"] == 30
    _check_recovery(trial, live.device)
    _check_endpoints(live.device, kept=True)
    assert _decide(client, trial, "status").json["targets"] == trial["targets"]
    assert client.get("/api/trials").json["trials"][0]["targets"] == trial["targets"]
    other = authenticated_client(client.application)
    assert not other.get("/api/trials").json["trials"]
    assert _decide(other, trial, "keep").status_code == 404
    final = _decide(client, trial, decision)
    assert final.status_code == 200 and final.json["state"] == state
    assert not final.json["pending_confirmation"] and final.json["apply_verified"] == (decision == "keep")
    _check_endpoints(live.device, kept=decision == "keep")
    assert _decide(client, trial, "keep").status_code == 409
    for entry in group["displays"]:
        assert client.post("/api/write", json={**entry, "confirm": True}).status_code == 409


@pytest.mark.parametrize("same_session", [True, False])
def test_f8_rechecks_the_only_running_trial_for_this_session(client, live, same_session):
    device = live.device
    other = client if same_session else authenticated_client(client.application)
    first = _review(client, HDMI, device.previous)
    second = _review(other, DP, device.candidate)
    started = client.post("/api/write", json={**first, "confirm": True}).json
    assert started["pending_confirmation"]
    shortcut = {"trial_id": started["trial_id"], "decision": "undo", "shortcut": "F8"}
    # The first tab still sees just one trial while the second starts.
    later = other.post("/api/write", json={**second, "confirm": True}).json
    try:
        assert later["pending_confirmation"]
        for invalid in ({"shortcut": "F7"}, {"decision": "keep"}, {"shortcut": None}):
            assert client.post("/api/trial", json={**shortcut, **invalid}).status_code == 400
        if same_session:
            assert client.post("/api/trial", json=shortcut).status_code == 409
            _check_endpoints(device, kept=True)
            assert _decide(client, started, "undo").json["state"] == "reverted"
            assert client.post("/api/trial", json=shortcut).status_code == 409
        else:
            assert other.post("/api/trial", json=shortcut).status_code == 404
            assert client.post("/api/trial", json=shortcut).json["state"] == "reverted"
        assert not device.node(HDMI).read_bytes()
        assert _decide(other, later, "status").json["pending_confirmation"]
        assert device.node(DP).read_bytes() == device.candidate
    finally:
        _decide(other, later, "undo")
    _check_endpoints(device)


def test_trial_history_after_replacement_and_external_restore(client, group, live, monkeypatch):
    device = live.device
    monkeypatch.setattr(system, "override_status", partial(system.override_status, **device.options))
    first = client.post("/api/write-group", json=group).json
    assert _decide(client, first, "keep").json["state"] == "kept"
    original_history = _decide(client, first, "status").json
    assert all(t["recovery_preview_command"].endswith("--dry-run") for t in first["targets"])

    def observe(trial):
        writes, scans = device.commands.copy(), live.notices.copy()
        result = _decide(client, trial, "observe")
        assert result.status_code == 200 and result.json["trial_id"] == trial["trial_id"]
        assert writes == device.commands and scans == live.notices
        return result.json["observations"]

    assert [row["activation"] for row in observe(first)] == ["active", "active"]
    replacement = {**_review(client, DP, device.previous), "confirm": True}
    second = client.post("/api/write", json=replacement).json
    assert _decide(client, second, "keep").json["state"] == "kept"
    hdmi, dp = observe(first)
    assert hdmi["connector"] == HDMI and hdmi["activation"] == "active"
    assert dp["connector"] == DP and dp["activation"] == "different"
    assert dp["edid_sha256"] == dp["override_sha256"] == second["sha256"]
    assert observe(second)[0]["activation"] == "active"

    system.restore_override(system.load_override_snapshot(second["backup_path"]), confirm=True, **device.options)
    assert observe(second)[0]["activation"] == "different"
    assert observe(first)[1]["activation"] == "active"
    dp_backup = system.load_override_snapshot(first["targets"][1]["backup_path"])
    system.restore_override(dp_backup, confirm=True, **device.options)
    assert observe(first)[1]["activation"] == "absent"
    device.node(DP).unlink()
    assert [row["activation"] for row in observe(first)] == ["active", "unavailable"]
    assert client.get("/api/trials").json["trials"][1] == original_history
    assert original_history["verified_at_keep"] and original_history["activation"] == "not_checked"


def test_trial_observation_distinguishes_unknown_connection_from_disconnect(client, group, live, monkeypatch):
    device = live.device
    monkeypatch.setattr(system, "override_status", partial(system.override_status, **device.options))
    trial = client.post("/api/write-group", json=group).json
    assert _decide(client, trial, "keep").json["state"] == "kept"
    # Both cached EDIDs still match. Neither can establish a current connection.
    (device.drm / HDMI / "status").write_bytes(b"unknown\n")
    (device.drm / DP / "status").write_bytes(b"disconnected\n")
    writes, scans = device.commands.copy(), live.notices.copy()
    hdmi, dp = _decide(client, trial, "observe").json["observations"]
    assert hdmi["activation"] == "connection_unknown" and hdmi["connected"] is None
    assert dp["activation"] == "disconnected" and dp["connected"] is False
    for row in (hdmi, dp):
        assert row["edid_sha256"] is None and row["override_sha256"] == row["sha256"]
    assert device.commands == writes and live.notices == scans


def test_group_rejects_invalid_request_or_binding_without_consuming_valid_tickets(client, group, live):
    first, last = group["displays"]
    invalid = _review(client, DP, _change(live.device.original, index=12))
    for update in (
        {"confirm": 1}, {"confirm": False}, {"timeout_seconds": True}, {"timeout_seconds": 0},
        {"timeout_seconds": 121}, {"timeout_seconds": 2.5}, {"extra": True},
        {"displays": {}}, {"displays": [first]}, {"displays": [first, first]},
        {"displays": [first, {**last, "confirm": True}]}, {"displays": [first, invalid]},
    ):
        assert client.post("/api/write-group", json={**group, **update}).status_code == 400
    for change in (
        {"review_token": "other"}, {"review_token": first["review_token"]},
        {"connector": "card0-DP-2"}, {"origin": first["origin"]},
        {"edid_hex": first["edid_hex"]}, {"original_hex": last["edid_hex"]},
    ):
        forged = [first, {**last, **change}]
        assert client.post("/api/write-group", json={**group, "displays": forged}).status_code == 409
    other = authenticated_client(client.application)
    assert other.post("/api/write-group", json=group).status_code == 409
    assert not live.device.commands and not client.get("/api/trials").json["trials"]
    trial = client.post("/api/write-group", json=group)
    assert trial.status_code == 200
    assert _decide(client, trial.json, "undo").json["state"] == "reverted"


def test_privilege_refusal_does_not_consume_any_review(client, group, live, monkeypatch):
    def refuse(action):
        assert action == "write_group_trial"
        raise PermissionError

    with monkeypatch.context() as blocked:
        blocked.setattr(system, "require_root", refuse)
        result = client.post("/api/write-group", json=group)
        assert result.status_code == 403 and result.json["needs_sudo"]
    assert not live.device.commands
    trial = client.post("/api/write-group", json=group)
    assert trial.status_code == 200
    assert _decide(client, trial.json, "undo").json["state"] == "reverted"


def test_group_and_single_reservations_exclude_each_other_and_persistence(client, group, live):
    singles = [{**_review(client, name, live.device.candidate), "confirm": True} for name in (DP, HDMI)]
    first = client.post("/api/write", json=singles[0]).json
    assert first["connector"] == DP and "targets" not in first
    assert client.post("/api/write-group", json=group).status_code == 409
    assert _decide(client, first, "undo").status_code == 200
    singles[0] = {**_review(client, DP, live.device.candidate), "confirm": True}
    trial = client.post("/api/write-group", json=group).json
    assert trial["state"] == "pending"
    for payload in singles:
        assert client.post("/api/write", json=payload).status_code == 409
        preview = client.post("/api/persist", json={**payload, "confirm": False, "dry_run": True})
        assert preview.status_code == 409 and "in progress" in preview.json["error"]
    assert _decide(client, trial, "undo").status_code == 200
    for payload in singles:
        single = client.post("/api/write", json=payload)
        assert single.status_code == 200
        assert _decide(client, single.json, "undo").status_code == 200
    _check_endpoints(live.device)


def _live_payload(client, device, grouped):
    last = _review(client, DP, device.candidate)
    if grouped:
        entries = [_review(client, HDMI, device.previous), last]
        return "/api/write-group", {"displays": entries, "confirm": True}
    return "/api/write", {**last, "confirm": True}


TRIAL_RECOVERY = "/api/trial/recovery"


def _recovery_request(trial, action="restore", connector=DP):
    return {"trial_id": trial["trial_id"], "connector": connector, "action": action}


def _recovery_approval(client, request):
    preview = client.post(TRIAL_RECOVERY, json={**request, "dry_run": True})
    assert preview.status_code == 200, preview.json
    assert preview.json["dry_run"] and preview.json["connector"] == request["connector"]
    assert preview.json["action"] == request["action"] and len(preview.json["review_sha256"]) == 64
    return {**request, "review_sha256": preview.json["review_sha256"], "confirm": True}


@pytest.mark.parametrize("action", ["restore", "bypass"])
def test_recovery_binds_session_target_and_single_use_approval(client, group, live, action):
    device = live.device
    trial = client.post("/api/write-group", json=group).json
    request = _recovery_request(trial, action)
    dry = {**request, "dry_run": True}
    assert client.post(TRIAL_RECOVERY, json=dry).status_code == 409
    kept = _decide(client, trial, "keep").json
    before = {p: p.read_bytes() for p in device.backup.iterdir()}
    writes, scans = device.commands.copy(), live.notices.copy()
    other = authenticated_client(client.application)
    assert other.post(TRIAL_RECOVERY, json=dry).status_code == 404
    unknown = client.post(TRIAL_RECOVERY, json={**dry, "connector": "card0-DP-9"})
    assert unknown.status_code == 404 and "No such connector" in unknown.json["error"]
    for invalid in (
        {"backup_path": kept["targets"][0]["backup_path"]}, {"action": "reset"},
        {"confirm": True}, {"review_sha256": "a" * 64}, {"connector": "../DP-1"},
    ):
        assert client.post(TRIAL_RECOVERY, json={**dry, **invalid}).status_code == 400
    assert client.post(TRIAL_RECOVERY, json={**request, "confirm": True}).status_code == 400
    approved = _recovery_approval(client, request)
    assert other.post(TRIAL_RECOVERY, json=approved).status_code == 404
    for change in (
        {"review_sha256": "0" * 64}, {"connector": HDMI}, {"action": "bypass" if action == "restore" else "restore"},
    ):
        assert client.post(TRIAL_RECOVERY, json={**approved, **change}).status_code == 409
    assert writes == device.commands and scans == live.notices and before.keys() == set(device.backup.iterdir())
    result = client.post(TRIAL_RECOVERY, json=approved)
    assert result.status_code == 200 and result.json["recovery_verified"]
    assert not result.json["dry_run"] and result.json["action"] == action and result.json["connector"] == DP
    assert result.json["edid_sha256"] == hashlib.sha256(device.original).hexdigest()
    assert result.json["override_sha256"] is None and not device.node().read_bytes()
    assert device.node(HDMI).read_bytes() == device.previous and live.active.read_bytes() == device.original
    assert all(path.read_bytes() == contents for path, contents in before.items())
    if action == "bypass":
        capture = system.load_override_snapshot(result.json["backup_path"])
        assert capture.previous == device.candidate and capture.backup_path not in before
    current = client.get("/api/trials").json["trials"][0]
    assert current["targets"][1]["recovery"]["action"] == action and "recovery" not in current["targets"][0]
    assert client.post(TRIAL_RECOVERY, json=approved).status_code == 409
    assert client.post(TRIAL_RECOVERY, json=dry).status_code == 409


@pytest.mark.parametrize("change", [
    "property", "slot", "metadata", "newer", "forced", "status", "endpoint", "evicted",
])
def test_trial_recovery_refuses_stale_hardware_history_and_backup(client, live, change, monkeypatch):
    device = live.device
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    assert _decide(client, trial, "keep").status_code == 200
    approved = _recovery_approval(client, _recovery_request(trial, "bypass"))
    if change == "property":
        live.active.write_bytes(device.original)
    elif change == "slot":
        device.node().write_bytes(device.previous)
    elif change == "metadata":
        saved = system.load_override_snapshot(trial["backup_path"])
        altered = replace(saved, previous=device.previous)
        saved.backup_path.with_suffix(".override.json").write_bytes(system._metadata(altered))
        assert system.load_override_snapshot(saved.backup_path) == altered
    elif change == "status":
        previous = live.status.rename(live.status.with_name("old_status"))
        live.status.write_bytes(previous.read_bytes())
    elif change == "endpoint":
        previous = device.node().rename(device.node().with_name("old_override"))
        device.node().write_bytes(previous.read_bytes())
    elif change == "evicted":
        registry = client.application.extensions["edid_wizard_trials"]
        lookup = registry.lookup

        def evict_after_lookup(user, trial_id):
            retained = lookup(user, trial_id)
            del registry._trials[trial_id]
            return retained

        monkeypatch.setattr(registry, "lookup", evict_after_lookup)
    elif change == "newer":
        replacement = {**_review(client, DP, device.previous), "confirm": True}
        second = client.post("/api/write", json=replacement).json
        assert _decide(client, second, "keep").status_code == 200
    else:
        live.force.write_bytes(b"off\n")
    writes, scans = device.commands.copy(), live.notices.copy()
    result = client.post(TRIAL_RECOVERY, json=approved)
    assert result.status_code == (400 if change == "forced" else 409) and "error" in result.json
    if change == "evicted":
        assert "Trial history changed" in result.json["error"]
    if change == "endpoint":
        assert "trial connector changed" in result.json["error"]
    assert writes == device.commands and scans == live.notices


@pytest.mark.parametrize("change", ["property", "metadata"])
def test_retained_bypass_rechecks_display_and_backup_under_lock(client, live, monkeypatch, change):
    device = live.device
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    assert _decide(client, trial, "keep").json["state"] == "kept"
    approved = _recovery_approval(client, _recovery_request(trial, "bypass"))
    before = set(device.backup.iterdir())
    commit = system.bypass_override

    def changed(review, *, confirm, retained):
        if change == "property":
            live.active.write_bytes(device.previous)
        else:
            altered = replace(retained, previous=device.previous)
            retained.backup_path.with_suffix(".override.json").write_bytes(system._metadata(altered))
            assert system.load_override_snapshot(retained.backup_path) == altered
        return commit(review, confirm=confirm, retained=retained)

    monkeypatch.setattr(system, "bypass_override", changed)
    result = client.post(TRIAL_RECOVERY, json=approved)
    message = "Reviewed display or override changed" if change == "property" else "retained trial no longer matches"
    assert result.status_code == 400 and message in result.json["error"]
    assert device.node().read_bytes() == device.candidate and set(device.backup.iterdir()) == before
    assert device.commands == [device.candidate] and live.notices == [DP]
    assert "recovery" not in client.get("/api/trials").json["trials"][0]


@pytest.mark.parametrize("prior_active", [False, True])
def test_retained_bypass_distinguishes_native_edid_from_prior_active_override(client, live, prior_active):
    device = live.device
    # The mode scan returns the same display identity with different capabilities.
    live.active.write_bytes(device.previous)
    if prior_active:
        device.node().write_bytes(device.previous)
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    assert _decide(client, trial, "keep").json["state"] == "kept"
    approved = _recovery_approval(client, _recovery_request(trial, "bypass"))
    result = client.post(TRIAL_RECOVERY, json=approved)
    current = client.get("/api/trials").json["trials"][0]
    if prior_active:
        assert result.status_code == 200 and result.json["recovery_verified"]
        assert result.json["edid_sha256"] == hashlib.sha256(device.original).hexdigest()
        assert current["recovery"]["action"] == "bypass"
    else:
        assert result.status_code == 500 and result.json["code"] == "recovery_unverified"
        assert result.json["cleared"] and not result.json["recovery_verified"]
        assert "display recorded before the trial" in result.json["error"] and "recovery" not in current
    assert system.load_override_snapshot(result.json["backup_path"]).previous == device.candidate
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    assert live.notices == [DP, DP] and device.commands == [device.candidate, b"reset"]


@pytest.mark.parametrize("grouped", [False, True])
def test_recovery_unwinds_overlapping_trials_one_connector_at_a_time(client, group, live, grouped):
    device = live.device
    first = client.post("/api/write-group", json=group).json
    assert _decide(client, first, "keep").json["state"] == "kept"
    dp = _recovery_request(first)
    hdmi = _recovery_request(first, connector=HDMI)
    old_dp = _recovery_approval(client, dp)
    old_hdmi = _recovery_approval(client, hdmi)

    replacement = _review(client, DP, device.previous)
    if grouped:
        edits = [replacement, _review(client, HDMI, device.candidate)]
        second = client.post("/api/write-group", json={"displays": edits, "confirm": True}).json
    else:
        second = client.post("/api/write", json={**replacement, "confirm": True}).json
    assert _decide(client, second, "keep").json["state"] == "kept"
    assert client.post(TRIAL_RECOVERY, json={**dp, "dry_run": True}).status_code == 409
    restore = _recovery_approval(client, _recovery_request(second))
    assert client.post(TRIAL_RECOVERY, json=restore).json["recovery_verified"]
    assert live.active.read_bytes() == device.node().read_bytes() == device.candidate

    # Replaying an earlier approval must fail even though both readbacks match again.
    writes, scans = device.commands.copy(), live.notices.copy()
    assert client.post(TRIAL_RECOVERY, json=old_dp).status_code == 409
    assert writes == device.commands and scans == live.notices
    assert client.post(TRIAL_RECOVERY, json=_recovery_approval(client, dp)).json["recovery_verified"]
    if grouped:
        assert client.post(TRIAL_RECOVERY, json={**hdmi, "dry_run": True}).status_code == 409
        restore = _recovery_approval(client, _recovery_request(second, connector=HDMI))
        assert client.post(TRIAL_RECOVERY, json=restore).json["recovery_verified"]
        assert client.post(TRIAL_RECOVERY, json=old_hdmi).status_code == 409
        old_hdmi = _recovery_approval(client, hdmi)
    assert client.post(TRIAL_RECOVERY, json=old_hdmi).json["recovery_verified"]
    _check_endpoints(device)


@pytest.mark.parametrize("failure", ["cached", "forced"])
def test_failed_bypass_reports_backup_and_requires_new_explicit_restore_review(client, live, failure, monkeypatch):
    device = live.device
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    assert _decide(client, trial, "keep").status_code == 200
    approved = _recovery_approval(client, _recovery_request(trial, "bypass"))
    detect = system._Endpoint.detect

    def force_after_scan(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        live.force.write_bytes(b"on\n")

    with monkeypatch.context() as patch:
        if failure == "cached":
            live.actions.append("ignore")
        else:
            patch.setattr(system._Endpoint, "detect", force_after_scan)
        result = client.post(TRIAL_RECOVERY, json=approved)
    assert result.status_code == 500 and result.json["code"] == "recovery_unverified"
    assert result.json["cleared"] and not result.json["recovery_verified"]
    assert system.load_override_snapshot(result.json["backup_path"]).previous == device.candidate
    assert not device.node().read_bytes() and device.commands == [device.candidate, b"reset"]
    if failure == "forced":
        assert live.force.read_bytes() == b"on\n"
        live.force.write_bytes(b"unspecified\n")
    assert client.post(TRIAL_RECOVERY, json=approved).status_code != 200
    retry = _recovery_approval(client, _recovery_request(trial))
    assert client.post(TRIAL_RECOVERY, json=retry).json["recovery_verified"]
    assert device.commands == [device.candidate, b"reset"] and live.active.read_bytes() == device.original


def test_trial_recovery_retries_a_failed_rollback_without_resending_the_bad_slot(client, live):
    device = live.device
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    live.actions.append("ignore")
    assert _decide(client, trial, "undo").json["state"] == "rollback_failed"
    assert live.active.read_bytes() == device.candidate and not device.node().read_bytes()
    approved = _recovery_approval(client, _recovery_request(trial))
    result = client.post(TRIAL_RECOVERY, json=approved)
    assert result.status_code == 200 and result.json["recovery_verified"]
    assert live.active.read_bytes() == device.original and not device.node().read_bytes()
    assert device.commands == [device.candidate, b"reset"]


@pytest.mark.parametrize("grouped", [False, True])
def test_live_review_binds_prior_override_and_undo_restores_staging(client, live, grouped):
    device = live.device
    device.node().write_bytes(device.previous)
    route, payload = _live_payload(client, device, grouped)
    # A different slot can coexist with the original, unchanged DRM property.
    device.node().write_bytes(device.candidate)
    stale = client.post(route, json=payload)
    assert stale.status_code == 409 and "override changed" in stale.json["error"]
    assert not device.commands and not live.notices and not device.backup.exists()
    assert not client.get("/api/trials").json["trials"]
    device.node().write_bytes(device.previous)
    trial = client.post(route, json=payload)
    assert trial.status_code == 200 and trial.json["state"] == "pending"
    target = trial.json["targets"][-1] if grouped else trial.json
    saved = system.load_override_snapshot(target["backup_path"])
    assert saved.previous == device.previous and saved.original == device.original
    assert _decide(client, trial.json, "undo").json["state"] == "reverted"
    assert live.active.read_bytes() == device.original and device.node().read_bytes() == device.previous
    assert not device.node(HDMI).read_bytes()


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("initial", ["empty", "staged", "unreadable"])
def test_live_review_rechecks_every_slot_under_lock_before_backup(client, live, grouped, initial, monkeypatch):
    device = live.device
    if initial != "empty":
        device.node().write_bytes(device.previous)
    with monkeypatch.context() as limited:
        if initial == "unreadable":
            limited.setattr(system, "override_status", Mock(side_effect=PermissionError("restricted")))
        route, payload = _live_payload(client, device, grouped)
    name = "write_group_trial" if grouped else "write_trial"
    operation = getattr(system, name)

    def compete(*args, **kwargs):
        if initial != "unreadable":
            device.node().write_bytes(device.candidate)
        return operation(*args, **kwargs)

    monkeypatch.setattr(system, name, compete)
    result = client.post(route, json=payload)
    assert result.status_code == 400 and "override" in result.json["error"].lower()
    assert result.json["state"] == "failed" and not result.json["pending_confirmation"]
    assert not device.commands and not live.notices and not device.backup.exists()
    assert device.node().read_bytes() == (device.previous if initial == "unreadable" else device.candidate)


def test_group_refuses_unrestorable_prior_override_before_either_write(client, live):
    device = live.device
    damaged = device.previous[:-1]
    device.node().write_bytes(damaged)
    route, payload = _live_payload(client, device, True)
    result = client.post(route, json=payload)
    assert result.status_code == 400 and "Cannot safely restore" in result.json["error"]
    assert device.node().read_bytes() == damaged and not device.node(HDMI).read_bytes()
    assert not device.commands and not live.notices and not device.backup.exists()
    assert not client.get("/api/trials").json["trials"]


def test_failed_second_scan_restores_first_staged_override(client, live):
    device = live.device
    device.node(HDMI).write_bytes(device.candidate)
    route, payload = _live_payload(client, device, True)
    live.actions[:] = ["adopt", "ignore"]
    result = client.post(route, json=payload)
    assert result.status_code == 500 and result.json["state"] == "failed"
    assert not result.json["pending_confirmation"] and not result.json.get("rollback_failed")
    assert device.node(HDMI).read_bytes() == device.candidate and not device.node(DP).read_bytes()
    assert all((device.drm / name / "edid").read_bytes() == device.original for name in (HDMI, DP))


def test_stale_second_display_prevents_first_write(client, group, live):
    live.active.write_bytes(live.device.previous)
    result = client.post("/api/write-group", json=group)
    assert result.status_code == 400 and "changed" in result.json["error"]
    assert not live.device.commands and not live.notices and result.json["state"] == "failed"


@pytest.mark.parametrize("failure", ["ignore", "interrupt"])
def test_second_activation_failure_compensates_both_without_prompt(client, group, live, failure):
    live.actions[:] = ["adopt", failure]
    result = client.post("/api/write-group", json=group)
    assert result.status_code == 500 and result.json["state"] == "failed"
    assert not result.json["pending_confirmation"] and not result.json["apply_verified"]
    _check_endpoints(live.device)


def test_one_inactive_display_prevents_keep_for_both(client, group, live):
    trial = client.post("/api/write-group", json=group).json
    live.active.write_bytes(live.device.original)
    result = _decide(client, trial, "keep")
    assert result.status_code == 500 and result.json["state"] == "failed"
    _check_recovery(result.json, live.device)
    _check_endpoints(live.device)


@pytest.mark.parametrize("failed_before_prompt", [True, False])
def test_incomplete_undo_distinguishes_verified_targets(client, group, live, failed_before_prompt):
    if failed_before_prompt:
        # Second display refuses activation. The first then ignores its undo.
        live.actions[:] = ["adopt", "ignore", "ignore"]
        result = client.post("/api/write-group", json=group)
        restored = DP
    else:
        trial = client.post("/api/write-group", json=group).json
        live.actions.append("ignore")
        result = _decide(client, trial, "undo")
        restored = HDMI
    assert result.status_code == 500 and result.json["state"] == "rollback_failed"
    assert result.json["rollback_failed"] and not result.json["apply_verified"]
    _check_recovery(result.json, live.device)
    assert client.get("/api/trials").json["trials"][0]["targets"] == result.json["targets"]
    assert (live.device.drm / restored / "edid").read_bytes() == live.device.original
    assert not live.device.node(HDMI).read_bytes() and not live.device.node(DP).read_bytes()
    for target in result.json["targets"]:
        snapshot = system.load_override_snapshot(target["backup_path"])
        request = _recovery_request(result.json, connector=target["connector"])
        if target["connector"] == restored:
            assert target["recovery"] == {"action": "rollback", "backup_path": str(snapshot.backup_path)}
            assert client.post(TRIAL_RECOVERY, json={**request, "dry_run": True}).status_code == 409
        else:
            assert "recovery" not in target
            assert client.post(TRIAL_RECOVERY, json=_recovery_approval(client, request)).json["recovery_verified"]
    _check_endpoints(live.device)


@pytest.mark.parametrize("final_read_failed", [False, True])
def test_older_recovery_requires_verified_group_rollback_on_that_connector(
    client, group, live, monkeypatch, final_read_failed,
):
    device = live.device
    first = client.post("/api/write-group", json=group).json
    assert _decide(client, first, "keep").json["state"] == "kept"
    edits = [_review(client, HDMI, device.candidate), _review(client, DP, device.previous)]
    second = client.post("/api/write-group", json={"displays": edits, "confirm": True}).json
    verify = system._Endpoint.verify_restored
    reads = 0

    def recheck(target, saved):
        nonlocal reads
        verify(target, saved)
        if target.connector == HDMI:
            reads += 1
            if final_read_failed and reads == 2:
                raise OSError("Final connector readback unavailable")

    monkeypatch.setattr(system._Endpoint, "verify_restored", recheck)
    live.actions.append("ignore")  # DP fails its undo. HDMI adopts its previous EDID.
    result = _decide(client, second, "undo")
    assert result.json["state"] == "rollback_failed" and reads == 2
    hdmi, dp = result.json["targets"]
    assert "recovery" not in dp and ("recovery" in hdmi) is not final_read_failed
    assert device.node(HDMI).read_bytes() == (device.drm / HDMI / "edid").read_bytes() == device.previous
    for connector in (DP, HDMI):
        request = _recovery_request(first, connector=connector)
        response = client.post(TRIAL_RECOVERY, json={**request, "dry_run": True})
        assert response.status_code == (409 if connector == DP or final_read_failed else 200)

    if final_read_failed:
        # The earlier HDMI trial stays blocked until a fresh reviewed check
        # succeeds on the later one. The unresolved DP is independent.
        request = _recovery_request(second, connector=HDMI)
        writes, scans = device.commands.copy(), live.notices.copy()
        approved = _recovery_approval(client, request)
        old = _recovery_request(first, connector=HDMI)
        assert client.post(TRIAL_RECOVERY, json={**old, "dry_run": True}).status_code == 409
        assert live.notices == scans and device.commands == writes
        assert client.post(TRIAL_RECOVERY, json=approved).json["recovery_verified"]
        assert live.notices == scans + [HDMI] and device.commands == writes
        assert client.post(TRIAL_RECOVERY, json=approved).status_code == 409
        assert client.post(TRIAL_RECOVERY, json={**old, "dry_run": True}).status_code == 200
        dp_request = _recovery_request(first, connector=DP)
        assert client.post(TRIAL_RECOVERY, json={**dp_request, "dry_run": True}).status_code == 409


@pytest.mark.parametrize("kept", [False, True])
def test_reviewed_retry_requires_a_successful_scan_after_immediate_native_echo(client, immediate, kept, monkeypatch):
    device = immediate.device
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    request = _recovery_request(trial)
    immediate.actions.append("denied")
    if kept:
        assert _decide(client, trial, "keep").json["state"] == "kept"
        result = client.post(TRIAL_RECOVERY, json=_recovery_approval(client, request))
        assert result.json["code"] == "recovery_unverified"
    else:
        assert _decide(client, trial, "undo").json["state"] == "rollback_failed"
    assert immediate.active.read_bytes() == device.original and not device.node().read_bytes()
    writes, scans = device.commands.copy(), immediate.notices.copy()
    approved = _recovery_approval(client, request)
    assert device.commands == writes and immediate.notices == scans
    detect = system._Endpoint.detect

    def forced_during_scan(target, expected, **kwargs):
        detect(target, expected, **kwargs)
        immediate.force.write_bytes(b"off\n")

    with monkeypatch.context() as patches:
        if kept:
            immediate.actions.append("denied")
        else:
            patches.setattr(system._Endpoint, "detect", forced_during_scan)
        assert client.post(TRIAL_RECOVERY, json=approved).json["code"] == "recovery_unverified"
    immediate.force.write_bytes(b"unspecified\n")
    assert client.post(TRIAL_RECOVERY, json=approved).status_code == 409
    assert "recovery" not in client.get("/api/trials").json["trials"][0]
    assert client.post(TRIAL_RECOVERY, json=_recovery_approval(client, request)).json["recovery_verified"]
    assert device.commands == writes and immediate.notices == scans + [DP, DP]


@pytest.mark.parametrize("change", ["none", "slot", "edid", "force", "unsafe"])
def test_reverification_leaves_an_inactive_prior_slot_staged(client, live, monkeypatch, change):
    device = live.device
    device.node().write_bytes(device.previous)
    route, payload = _live_payload(client, device, False)
    trial = client.post(route, json=payload).json
    with monkeypatch.context() as patches:
        patches.setattr(system._Endpoint, "verify_restored", Mock(side_effect=OSError("unavailable")))
        assert _decide(client, trial, "undo").json["state"] == "rollback_failed"
    assert live.active.read_bytes() == device.original and device.node().read_bytes() == device.previous
    request = _recovery_request(trial)
    approved = _recovery_approval(client, request)
    writes, scans = device.commands.copy(), live.notices.copy()
    if change == "edid":
        live.active.write_bytes(device.candidate)
    elif change == "slot":
        device.node().write_bytes(device.candidate)
    elif change == "force":
        live.force.write_bytes(b"off\n")
    elif change == "unsafe":
        review = system.review_restore_override
        monkeypatch.setattr(system, "review_restore_override",
                            lambda saved: replace(review(saved), activation_issue="Replay unavailable"))
    result = client.post(TRIAL_RECOVERY, json=approved)
    if change == "unsafe":
        assert result.status_code == 409 and "previous display settings" in result.json["error"]
    if change == "none":
        assert result.json["recovery_verified"]
        assert live.active.read_bytes() == device.original and device.node().read_bytes() == device.previous
    else:
        assert result.status_code in (400, 409)
        assert "recovery" not in client.get("/api/trials").json["trials"][0]
    assert live.notices == scans and device.commands == writes


def test_swapped_recovery_records_never_reach_the_confirmation_prompt(client, group, live, monkeypatch):
    write = system.write_group_trial

    @contextmanager
    def swapped(*args, **kwargs):
        with write(*args, **kwargs) as (snapshots, keep):
            yield snapshots[::-1], keep

    monkeypatch.setattr(system, "write_group_trial", swapped)
    result = client.post("/api/write-group", json=group)
    assert result.status_code == 400 and result.json["state"] == "failed"
    assert all(not target["backup_path"] for target in result.json["targets"])
    _check_endpoints(live.device)


def test_abandoned_group_restores_both_without_client_polling(client, group, live, monkeypatch):
    closed = threading.Event()
    write = system.write_group_trial

    @contextmanager
    def observed(*args, **kwargs):
        try:
            with write(*args, **kwargs) as result:
                yield result
        finally:
            closed.set()

    monkeypatch.setattr(system, "write_group_trial", observed)
    trial = client.post("/api/write-group", json={**group, "timeout_seconds": 1})
    assert trial.status_code == 200 and closed.wait(timeout=4)
    _check_endpoints(live.device)
    assert _decide(client, trial.json, "keep").status_code == 409
    assert _decide(client, trial.json, "status").json["state"] == "reverted"


PERSIST_GROUP = "/api/persist-group"
UNPERSIST_GROUP = "/api/unpersist-group"


@pytest.fixture
def group_backend(group, monkeypatch):
    edits = [
        system.DisplayEdit(d["connector"], bytes.fromhex(d["original_hex"]), bytes.fromhex(d["edid_hex"]))
        for d in group["displays"]
    ]
    preflight = Mock(return_value="ab" * 32)
    results = []
    for index, edit in enumerate(edits, 1):
        paths = persist.planned_paths(edit.connector, "systemd", grace=True)
        results.append(persist.InstallResult(
            True, paths[0], "installed", paths=[paths[0], paths[1], paths[-2]],
            method="systemd", activation="enabled", installation_id=f"{index:032x}",
            backup_path=paths[0].with_suffix(".json"),
        ))
    install = Mock(return_value=results)
    monkeypatch.setattr(persist, "preflight_group", preflight)
    monkeypatch.setattr(persist, "install_group", install)
    return edits, preflight, install


def _preview_group(client, group, group_backend):
    edits, preflight, install = group_backend
    response = client.post(PERSIST_GROUP, json={"displays": group["displays"], "dry_run": True})
    assert response.status_code == 200, response.json
    key = response.json["review_sha256"]
    assert len(key) == 64 and bytes.fromhex(key).hex() == key and key != preflight.return_value
    assert [(row["connector"], row["paths"]) for row in response.json["displays"]] == [
        (edit.connector, list(map(str, persist.planned_paths(edit.connector, "systemd", grace=True))))
        for edit in edits
    ]
    assert all("previous_installation_id" not in row for row in response.json["displays"])
    assert list(preflight.call_args.args[0]) == edits
    install.assert_not_called()
    return {**group, "review_sha256": key}


def test_group_persist_review_order_and_single_use(client, group, group_backend, live):
    edits, preflight, install = group_backend
    assert client.post(PERSIST_GROUP, json={**group, "review_sha256": preflight.return_value}).status_code == 409
    payload = _preview_group(client, group, group_backend)
    changed = {**payload, "displays": payload["displays"][::-1]}
    assert client.post(PERSIST_GROUP, json=changed).status_code == 409
    renewed = _review(client, DP, live.device.candidate)
    changed["displays"] = [payload["displays"][0], renewed]
    assert client.post(PERSIST_GROUP, json=changed).status_code == 409
    result = client.post(PERSIST_GROUP, json=payload)
    assert result.status_code == 200, result.json
    assert [(d["connector"], d["installation_id"], d["paths"], d["backup_path"]) for d in result.json["displays"]] == [
        (edit.connector, item.installation_id, list(map(str, item.paths)), str(item.backup_path))
        for edit, item in zip(edits, install.return_value, strict=True)
    ]
    assert list(install.call_args.args[0]) == edits
    assert install.call_args.kwargs == {"confirm": True, "previous_ids": {}, "review_sha256": preflight.return_value}
    assert client.post(PERSIST_GROUP, json=payload).status_code == 409
    install.assert_called_once()
    assert not live.device.commands


def test_group_replacement_checks_ids_and_distinguishes_the_two_reviews(client, group, group_backend):
    edits, preflight, install = group_backend
    previous = {DP: "f" * 32}
    dry = {"displays": group["displays"], "dry_run": True}
    for invalid in (
        None, [], "invalid", {DP: None}, {DP: "A" * 32}, {DP: "ab"}, {"card9-DP-9": "a" * 32},
        {DP: "a" * 32, HDMI: "a" * 32},
    ):
        assert client.post(PERSIST_GROUP, json={**dry, "previous_ids": invalid}).status_code == 400
    assert client.post(UNPERSIST_GROUP, json={
        "installations": [{"connector": name, "installation_id": digit * 32}
                          for name, digit in ((DP, "a"), (HDMI, "b"))],
        "dry_run": True, "previous_ids": previous,
    }).status_code == 400
    preflight.assert_not_called()
    preview = client.post(PERSIST_GROUP, json={**dry, "previous_ids": previous})
    assert preview.status_code == 200, preview.json
    preflight.assert_called_once_with(edits, previous_ids=previous)
    fresh, replacement = preview.json["displays"]
    assert fresh["connector"] == HDMI and "previous_installation_id" not in fresh
    assert replacement["connector"] == DP and replacement["previous_installation_id"] == previous[DP]
    key = preview.json["review_sha256"]
    assert key != preflight.return_value
    request = {**group, "previous_ids": previous}
    assert client.post(PERSIST_GROUP, json={**request, "review_sha256": preflight.return_value}).status_code == 409
    install.assert_not_called()
    assert client.post(PERSIST_GROUP, json={**request, "review_sha256": key}).status_code == 200
    install.assert_called_once_with(edits, confirm=True, previous_ids=previous, review_sha256=preflight.return_value)
    assert client.post(PERSIST_GROUP, json={**request, "review_sha256": key}).status_code == 409


def test_group_replacement_restores_verified_limits_without_enabling_direct_write(tmp_path, monkeypatch):
    from edid_wizard.modifier.hdmi import set_vrr_range
    from edid_wizard.parser import parse_edid
    from edid_wizard.persist import _manage
    from tests.persist_lab import DISPLAY, Lab

    lab = Lab(tmp_path, monkeypatch)
    reduced = set_vrr_range(parse_edid(DISPLAY), 40, 100).raw
    candidate = set_vrr_range(parse_edid(reduced), 48, 120).raw
    owners = {
        name: _manage.install(name, reduced, "systemd", lab.roots, confirm=True, grace=False, expected_original=DISPLAY)
        for name in lab.connectors[:2]
    }
    previous = {name: item.installation_id for name, item in owners.items()}
    lab.active = lab.override = reduced
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", persist.read_edid_from_drm)
    monkeypatch.setattr(system, "read_edid_from_drm", persist.read_edid_from_drm)
    monkeypatch.setattr(_state, "read_installation", partial(_state.read_installation, state_dir=lab.roots.state))
    for name in ("preflight_group", "install_group"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), roots=lab.roots))
    browser = authenticated_client(create_app())
    entries = [_review(browser, name, candidate) for name in owners]
    assert browser.post("/api/write-group", json={"displays": entries, "confirm": True}).status_code == 400
    preview = browser.post(PERSIST_GROUP, json={"displays": entries, "previous_ids": previous, "dry_run": True})
    assert preview.status_code == 200, preview.json
    assert {r["connector"]: r["previous_installation_id"] for r in preview.json["displays"]} == previous
    request = {"displays": entries, "review_sha256": preview.json["review_sha256"], "confirm": True}
    assert browser.post(PERSIST_GROUP, json=request).status_code == 409
    swapped = dict(zip(previous, reversed(previous.values()), strict=True))
    assert browser.post(PERSIST_GROUP, json={**request, "previous_ids": swapped}).status_code == 409
    assert all(item.path.read_bytes() == reduced for item in owners.values())
    staged = browser.post(PERSIST_GROUP, json={**request, "previous_ids": previous})
    assert staged.status_code == 200, staged.json
    for row in staged.json["displays"]:
        prior = owners[row["connector"]]
        assert row["installation_id"] != prior.installation_id
        assert prior.backup_path.exists() and prior.path.read_bytes() == candidate
        assert lab.status(row["connector"])["pending_confirmation"]
    assert not lab.writes and not lab.restores


def test_group_persist_rechecks_preview_before_consuming_tickets(client, group, group_backend):
    _, preflight, install = group_backend
    old = _preview_group(client, group, group_backend)
    preflight.return_value = "cd" * 32
    assert client.post(PERSIST_GROUP, json=old).status_code == 409
    install.assert_not_called()
    fresh = _preview_group(client, group, group_backend)
    assert client.post(PERSIST_GROUP, json=fresh).status_code == 200
    install.assert_called_once()


@pytest.mark.parametrize(("failure", "code"), [
    (PersistError("second service failed"), "persistence_error"),
    (PersistenceRollbackError("incomplete restoration"), "rollback_failed"),
])
def test_group_persist_failure_consumes_both_reviews(client, group, group_backend, failure, code):
    _, _, install = group_backend
    payload = _preview_group(client, group, group_backend)
    install.side_effect = failure
    response = client.post(PERSIST_GROUP, json=payload)
    assert response.status_code == 500 and response.json["code"] == code
    assert response.json.get("rollback_failed", False) == (code == "rollback_failed")
    assert "needs_sudo" not in response.json
    for entry in group["displays"]:
        assert client.post("/api/write", json={**entry, "confirm": True}).status_code == 409
    install.assert_called_once()


@pytest.mark.parametrize("busy", [HDMI, DP])
def test_group_persist_overlap_preserves_reviews(client, group, group_backend, busy):
    _, preflight, install = group_backend
    payload = _preview_group(client, group, group_backend)
    preflight.reset_mock()
    trials = client.application.extensions["edid_wizard_trials"]
    with trials.reserve(busy):
        for request in ({"displays": group["displays"], "dry_run": True}, payload):
            response = client.post(PERSIST_GROUP, json=request)
            assert response.status_code == 409 and "in progress" in response.json["error"]
    preflight.assert_not_called()
    install.assert_not_called()
    assert client.post(PERSIST_GROUP, json=payload).status_code == 200
    install.assert_called_once()


def test_group_persist_no_side_effects_on_refusal(client, group, group_backend, monkeypatch):
    _, preflight, install = group_backend
    dry = {"displays": group["displays"], "dry_run": True}
    for proposal in (
        group, {**dry, "confirm": True}, {**dry, "review_sha256": "ab" * 32},
        {**dry, "displays": group["displays"][:1]}, {**dry, "method": "firmware"},
        {**dry, "grace": False}, {**dry, "timeout_seconds": 5}, {**dry, "dry_run": 1},
    ):
        assert client.post(PERSIST_GROUP, json=proposal).status_code == 400
    preflight.assert_not_called()
    payload = _preview_group(client, group, group_backend)
    monkeypatch.setattr(system, "require_root", Mock(side_effect=PermissionError()))
    denied = client.post(PERSIST_GROUP, json=payload)
    assert denied.status_code == 403 and denied.json["needs_sudo"] is True
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: b"changed")
    assert client.post(PERSIST_GROUP, json=dry).status_code == 409
    install.assert_not_called()


def test_web_group_stages_real_records_in_the_lab(tmp_path, monkeypatch):
    from tests.persist_lab import DISPLAY, Lab, display_variant

    lab = Lab(tmp_path, monkeypatch)

    def read(connector):
        return DISPLAY

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    for name in ("preflight_group", "install_group", "preflight_removal", "remove_group"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), roots=lab.roots))
    browser = authenticated_client(create_app())
    entries = [_review(browser, name, display_variant(index)) for index, name in enumerate(lab.connectors[:2], 1)]
    response = browser.post(PERSIST_GROUP, json={"displays": entries, "dry_run": True})
    assert response.status_code == 200 and not lab.services.enabled
    staged = browser.post(PERSIST_GROUP, json={
        "displays": entries, "confirm": True, "review_sha256": response.json["review_sha256"],
    })
    assert staged.status_code == 200, staged.json
    for row, entry in zip(staged.json["displays"], entries, strict=True):
        status = lab.status(entry["connector"])
        assert status["installation_id"] == row["installation_id"]
        assert status["backup_path"] == row["backup_path"]
        assert status["persisted_hex"] == entry["edid_hex"] and status["pending_confirmation"]
    assert len(lab.services.enabled) == 4 and not lab.writes

    rows = [{"connector": row["connector"], "installation_id": row["installation_id"]}
            for row in staged.json["displays"]]
    lab.connected = False
    _forbid_drm(monkeypatch)
    cleanup = _review_removal(browser, rows)
    assert len(lab.services.enabled) == 4
    response = browser.post(UNPERSIST_GROUP, json=cleanup)
    assert response.status_code == 200 and response.json == {"installations": rows, "success": True}
    assert not lab.services.enabled and not lab.writes and not lab.restores
    assert all(_state.read_installation(row["connector"], lab.roots.state) is None for row in rows)


def _forbid_drm(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Removal must use managed installation records without probing DRM")

    for module in (system, persist):
        monkeypatch.setattr(module, "read_edid_from_drm", unexpected)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", unexpected)
    monkeypatch.setattr(system, "connector_connected", unexpected)
    monkeypatch.setattr(system, "override_status", unexpected)
    monkeypatch.setattr(persist, "list_drm_connectors", unexpected)
    monkeypatch.setattr(persist, "get_persistence_status", unexpected)


@pytest.fixture
def removal_backend(monkeypatch):
    _forbid_drm(monkeypatch)
    rows = [{"connector": name, "installation_id": f"{index:032x}"} for index, name in enumerate((HDMI, DP), 1)]
    preflight = Mock(return_value="ab" * 32)
    remove = Mock(return_value=None)
    monkeypatch.setattr(persist, "preflight_removal", preflight)
    monkeypatch.setattr(persist, "remove_group", remove)
    return rows, preflight, remove


def _review_removal(client, rows):
    response = client.post(UNPERSIST_GROUP, json={"installations": rows, "dry_run": True})
    assert response.status_code == 200, response.json
    key = response.json["review_sha256"]
    assert len(key) == 64 and bytes.fromhex(key).hex() == key
    assert response.json == {"installations": rows, "review_sha256": key}
    return {"installations": rows, "confirm": True, "review_sha256": key}


def test_group_removal_pins_session_order_ids_and_plan_once(client, removal_backend):
    rows, preflight, remove = removal_backend
    expected = [(row["connector"], row["installation_id"]) for row in rows]
    payload = _review_removal(client, rows)
    preflight.assert_called_once_with(expected)
    for other in (authenticated_client(client.application), authenticated_client(create_app())):
        assert other.post(UNPERSIST_GROUP, json=payload).status_code == 409
    for proposal in (
        {"review_sha256": preflight.return_value}, {"installations": rows[::-1]},
        {"installations": [rows[0], {**rows[1], "connector": "card1-DP-2"}]},
        {"installations": [rows[0], {**rows[1], "installation_id": "aa" * 16}]},
    ):
        assert client.post(UNPERSIST_GROUP, json={**payload, **proposal}).status_code == 409
    preflight.return_value = "cd" * 32
    assert client.post(UNPERSIST_GROUP, json=payload).status_code == 409
    fresh = _review_removal(client, rows)
    remove.assert_not_called()
    result = client.post(UNPERSIST_GROUP, json=fresh)
    assert result.status_code == 200 and result.json == {"installations": rows, "success": True}
    assert client.post(UNPERSIST_GROUP, json=fresh).status_code == 409
    remove.assert_called_once_with(expected, confirm=True, review_sha256=preflight.return_value)


def test_group_removal_checks_entire_request_before_preflight(client, removal_backend):
    rows, preflight, remove = removal_backend
    first, last = rows
    many = [{"connector": f"card0-DP-{i}", "installation_id": f"{i:032x}"} for i in range(1, 18)]
    dry = {"installations": rows, "dry_run": True}
    for invalid in (
        None, {}, [], [first], many, [first, first], [first, None], [first, {"connector": DP}],
        [first, {**last, "installation_id": first["installation_id"]}],
        [first, {**last, "connector": HDMI}], [first, {**last, "connector": "HDMI"}],
        [first, {**last, "installation_id": "AB" * 16}], [first, {**last, "installation_id": None}],
        [first, {**last, "method": "firmware"}],
    ):
        assert client.post(UNPERSIST_GROUP, json={**dry, "installations": invalid}).status_code == 400
    for proposal in (
        {"installations": rows}, {"installations": rows, "confirm": True},
        {"installations": rows, "confirm": True, "review_sha256": "bad"},
        {**dry, "confirm": True}, {**dry, "review_sha256": "ab" * 32},
        {**dry, "dry_run": 1}, {**dry, "method": "systemd"},
    ):
        assert client.post(UNPERSIST_GROUP, json=proposal).status_code == 400
    assert client.application.test_client().post(UNPERSIST_GROUP, json=dry).status_code == 401
    assert authenticated_client(client.application, csrf=False).post(UNPERSIST_GROUP, json=dry).status_code == 403
    preflight.assert_not_called()
    _review_removal(client, many[:16])
    remove.assert_not_called()


def test_group_removal_reserves_every_target_and_preserves_review_on_refusal(client, removal_backend, monkeypatch):
    rows, preflight, remove = removal_backend
    payload = _review_removal(client, rows)
    preflight.reset_mock()
    trials = client.application.extensions["edid_wizard_trials"]
    for busy in (HDMI, DP):
        with trials.reserve(busy):
            for proposal in ({"installations": rows, "dry_run": True}, payload):
                response = client.post(UNPERSIST_GROUP, json=proposal)
                assert response.status_code == 409 and "in progress" in response.json["error"]
    with monkeypatch.context() as denied:
        denied.setattr(system, "require_root", Mock(side_effect=PermissionError()))
        refusal = client.post(UNPERSIST_GROUP, json=payload)
        assert refusal.status_code == 403 and refusal.json["needs_sudo"]
    preflight.assert_not_called()
    remove.assert_not_called()
    assert client.post(UNPERSIST_GROUP, json=payload).status_code == 200
    remove.assert_called_once()


def test_group_removal_failure_reports_recovery_and_consumes_review(client, removal_backend):
    rows, preflight, remove = removal_backend
    preflight.side_effect = ValueError("Only managed systemd installations can be removed together")
    response = client.post(UNPERSIST_GROUP, json={"installations": rows, "dry_run": True})
    assert response.status_code == 400
    preflight.side_effect = None
    payload = _review_removal(client, rows)
    remove.side_effect = PersistenceRollbackError("incomplete restoration")
    response = client.post(UNPERSIST_GROUP, json=payload)
    assert response.status_code == 500 and response.json["rollback_failed"] and not response.json["success"]
    assert client.post(UNPERSIST_GROUP, json=payload).status_code == 409
    remove.assert_called_once()


def test_mixed_group_binds_ordered_removals_to_signed_edits_and_plan(client, group, group_backend, live, monkeypatch):
    edits, preflight, install = group_backend
    install.return_value = install.return_value[:1]
    previous = {HDMI: "e" * 32}
    targets = [("card1-DP-2", "b" * 32), (DP, "a" * 32)]
    rows = [{"connector": name, "installation_id": token} for name, token in targets]
    proposal = {"displays": group["displays"][:1], "previous_ids": previous, "removals": rows}

    def read(name):
        assert name == HDMI  # Removed connectors need not be attached.
        return live.device.original

    monkeypatch.setattr(system, "read_edid_from_drm", read)
    preview = client.post(PERSIST_GROUP, json={**proposal, "dry_run": True})
    assert preview.status_code == 200, preview.json
    assert preview.json["removals"] == rows
    assert preview.json["displays"][0]["previous_installation_id"] == previous[HDMI]
    preflight.assert_called_once_with(edits[:1], previous_ids=previous, removals=targets)
    key = preview.json["review_sha256"]
    assert key != preflight.return_value
    request = {**proposal, "confirm": True, "review_sha256": key}
    other = authenticated_client(client.application)
    assert other.post(PERSIST_GROUP, json=request).status_code == 409
    # The mocked backend returns a fixed plan. The web review must still
    # distinguish reordering, omissions, swapped owners and changed ports.
    for change in (
        {"removals": rows[::-1]}, {"removals": rows[1:]},
        {"removals": [rows[0], {**rows[1], "installation_id": "c" * 32}]},
        {"removals": [rows[0], {**rows[1], "connector": "card2-DP-5"}]},
        {"review_sha256": preflight.return_value},
    ):
        assert client.post(PERSIST_GROUP, json={**request, **change}).status_code == 409
    preflight.return_value = "cd" * 32
    assert client.post(PERSIST_GROUP, json=request).status_code == 409
    install.assert_not_called()
    fresh = client.post(PERSIST_GROUP, json={**proposal, "dry_run": True})
    assert fresh.status_code == 200 and fresh.json["review_sha256"] != key
    request["review_sha256"] = fresh.json["review_sha256"]
    result = client.post(PERSIST_GROUP, json=request)
    assert result.status_code == 200, result.json
    assert result.json["removals"] == rows
    assert [item["connector"] for item in result.json["displays"]] == [HDMI]
    assert result.json["displays"][0]["installation_id"] == install.return_value[0].installation_id
    assert client.post(PERSIST_GROUP, json=request).status_code == 409
    install.assert_called_once_with(edits[:1], previous_ids=previous, removals=targets,
                                    confirm=True, review_sha256=preflight.return_value)
    assert not live.device.commands


def test_mixed_group_validates_all_members_before_device_access(client, group, group_backend, monkeypatch):
    _, preflight, install = group_backend
    rows = [{"connector": f"card1-DP-{i}", "installation_id": f"{i:032x}"} for i in range(1, 17)]
    first = rows[0]
    dry = {"displays": group["displays"][:1], "dry_run": True}
    with monkeypatch.context() as blocked:
        _forbid_drm(blocked)
        for invalid in (
            None, {}, [], [None], [first, first], [first, {**rows[1], "connector": first["connector"]}],
            [first, {**rows[1], "installation_id": first["installation_id"]}], rows,
            [{"connector": DP}], [{**first, "method": "firmware"}], [{**first, "connector": HDMI}],
            [{**first, "installation_id": "A" * 32}], [{**first, "installation_id": None}],
        ):
            response = client.post(PERSIST_GROUP, json={**dry, "removals": invalid})
            assert response.status_code == 400, (invalid, response.json)
        for change in (
            {"displays": []}, {"previous_ids": {HDMI: first["installation_id"]}},
            {"previous_ids": {first["connector"]: "f" * 32}},
        ):
            assert client.post(PERSIST_GROUP, json={**dry, "removals": rows[:2], **change}).status_code == 400
        assert client.post("/api/write-group", json={**group, "removals": rows[:1]}).status_code == 400
    preflight.assert_not_called()
    response = client.post(PERSIST_GROUP, json={**dry, "removals": rows[:15]})
    assert response.status_code == 200 and response.json["removals"] == rows[:15]
    install.assert_not_called()


def test_mixed_group_reserves_removed_display_and_checks_both_privileges(client, group, group_backend, monkeypatch):
    _, preflight, install = group_backend
    install.return_value = install.return_value[:1]
    rows = [{"connector": DP, "installation_id": "b" * 32}]
    proposal = {"displays": group["displays"][:1], "removals": rows}
    dry = {**proposal, "dry_run": True}
    preview = client.post(PERSIST_GROUP, json=dry)
    assert preview.status_code == 200, preview.json
    request = {**proposal, "confirm": True, "review_sha256": preview.json["review_sha256"]}
    preflight.reset_mock()
    trial = client.post("/api/write", json={**group["displays"][1], "confirm": True})
    assert trial.status_code == 200, trial.json
    for payload in (dry, request):
        response = client.post(PERSIST_GROUP, json=payload)
        assert response.status_code == 409 and "in progress" in response.json["error"]
    assert _decide(client, trial.json, "undo").status_code == 200
    checks = []

    def deny_removal(action):
        checks.append(action)
        if action == "unpersist":
            raise PermissionError

    with monkeypatch.context() as denied:
        denied.setattr(system, "require_root", deny_removal)
        refusal = client.post(PERSIST_GROUP, json=request)
        assert refusal.status_code == 403 and refusal.json["needs_sudo"]
    assert checks == ["persist", "unpersist"]
    preflight.assert_not_called()
    install.assert_not_called()
    result = client.post(PERSIST_GROUP, json=request)
    assert result.status_code == 200 and result.json["removals"] == rows
    install.assert_called_once()
