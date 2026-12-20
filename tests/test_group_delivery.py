"""HTTP display groups, with real review, rollback and recovery on temporary endpoints."""

from __future__ import annotations

import hashlib
import shlex
import threading
from contextlib import contextmanager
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


@pytest.fixture
def client(live, monkeypatch):
    options = live.device.options
    read = partial(system.read_edid_from_drm, drm_base=options["drm_base"])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    monkeypatch.setattr(system, "read_edid_from_drm", read)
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
def test_incomplete_undo_exposes_recovery_for_each_target(client, group, live, failed_before_prompt):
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
        system.restore_override(snapshot, confirm=True, **live.device.options)
    _check_endpoints(live.device)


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
