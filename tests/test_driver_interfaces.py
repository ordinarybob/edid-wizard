"""Driver capability checks apply to a named display and never to offline interchange."""

from __future__ import annotations

import hashlib
import json
from functools import partial

import pytest

from edid_wizard import persist, system
from edid_wizard.cli import main
from edid_wizard.editor import edit_document
from tests.persist_lab import DISPLAY, PORT, display_variant

SECOND = "card1-DP-1"
MESSAGE = "This graphics driver accepts at most 2048 bytes."


@pytest.fixture(scope="module")
def large():
    result = edit_document(DISPLAY, [{"type": "add_extension", "params": {"kind": "cta"}}] * 13)
    assert len(result.raw) == 2176
    return result.raw


@pytest.fixture
def guard(monkeypatch):
    def check(connector, data, **kwargs):
        if connector == PORT and len(data) > 2048:
            raise ValueError(MESSAGE)

    def unexpected(*args, **kwargs):
        pytest.fail("An ineligible edit reached the system backend")

    monkeypatch.setattr(system, "validate_driver_capacity", check)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(system, "require_root", unexpected)
    monkeypatch.setattr(system, "write_trial", unexpected)
    monkeypatch.setattr(system, "write_group_trial", unexpected)
    monkeypatch.setattr(persist, "preflight_install", unexpected)


def test_file_validation_and_named_connector_can_disagree(tmp_path, large, guard, capsys):
    path = tmp_path / "source.bin"
    path.write_bytes(large)
    assert main(["validate", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert main(["validate", str(path), "--connector", SECOND, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert main(["validate", str(path), "--connector", PORT, "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"] == [MESSAGE]


def test_cli_previews_refuse_unsupported_requests(tmp_path, large, guard, caplog):
    original, candidate = tmp_path / "original.bin", tmp_path / "proposed.bin"
    original.write_bytes(DISPLAY)
    candidate.write_bytes(large)
    for args in (
        ["write", PORT, str(candidate)],
        ["write", PORT, str(candidate), "--stage"],
        ["write-group", "--display", SECOND, str(original), str(candidate),
         "--display", PORT, str(original), str(candidate)],
        ["persist", PORT, str(candidate), "--method", "firmware"],
    ):
        caplog.clear()
        assert main([*args, "--dry-run"]) == 65
        assert MESSAGE in caplog.text
    assert original.read_bytes() == DISPLAY and candidate.read_bytes() == large


@pytest.fixture
def client(monkeypatch, guard):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda connector: DISPLAY)
    return authenticated_client(create_app())


def _review(client, connector, raw):
    from tests.web_helpers import delivery

    source = client.post(f"/api/read/{connector}").get_json()
    response = client.post("/api/modify", json={
        "original_hex": source["edid_hex"], "origin": source["origin"],
        "edid_hex": raw.hex(), "modifications": [],
    })
    assert response.status_code == 200
    checked = response.get_json()
    return checked["review"], delivery(checked, source["edid_hex"])


def test_bound_review_allows_export_but_denies_delivery(client, large):
    review, candidate = _review(client, PORT, large)
    assert review["valid_export"] and not review["can_activate"]
    assert review["activation_errors"] == [MESSAGE]
    assert "replacement_id" not in review
    assert client.post("/api/export", json=candidate).data == large
    allowed, small = _review(client, SECOND, display_variant())
    assert allowed["can_activate"]
    refused = dict(candidate, connector=PORT)
    for route, args in (
        ("write", {**refused, "confirm": True}),
        ("write-group", {"displays": [dict(small, connector=SECOND), refused], "confirm": True}),
        ("persist", {**refused, "method": "firmware", "dry_run": True}),
    ):
        response = client.post("/api/" + route, json=args)
        assert response.status_code == 400
        assert response.get_json()["error"] == MESSAGE
    assert client.get("/api/trials").get_json()["trials"] == []


def test_driver_access_failure_cannot_block_diagnostic_access(client, monkeypatch, large):
    def denied(connector, data, **kwargs):
        if len(data) > 2048:
            raise PermissionError("confidential path")

    monkeypatch.setattr(system, "validate_driver_capacity", denied)
    review, candidate = _review(client, PORT, large)
    assert review["valid_export"] and not review["can_activate"]
    assert "driver" in review["activation_errors"][0]
    assert "confidential" not in str(review)
    assert client.post("/api/export", json=candidate).data == large


def test_driver_state_is_rechecked_after_review(client, large, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(system, "validate_driver_capacity", lambda *args, **kwargs: None)
        review, candidate = _review(client, PORT, large)
        assert review["can_activate"]
    response = client.post("/api/write", json=dict(candidate, connector=PORT, confirm=True))
    assert response.status_code == 400
    assert response.get_json()["error"] == MESSAGE


@pytest.mark.parametrize("override", [None, DISPLAY], ids=["cleared", "stored"])
def test_status_distinguishes_override_slot_from_empty_drm_property(tmp_path, monkeypatch, capsys, override):
    drm, debug = tmp_path / "drm", tmp_path / "debug"
    port = drm / PORT
    port.mkdir(parents=True)
    (port / "status").write_bytes(b"connected\n")
    (port / "edid").write_bytes(b"")
    slot = debug / system.extract_card_number(PORT) / system.extract_connector_suffix(PORT) / "edid_override"
    slot.parent.mkdir(parents=True)
    slot.write_bytes(override or b"")
    status = partial(system.override_status, drm_base=str(drm), debug_base=str(debug))
    monkeypatch.setattr(system, "override_status", status)

    expected = hashlib.sha256(override).hexdigest() if override else None
    assert main(["override-status", PORT, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["connected"] is True and data["active"] is False
    assert data["edid_sha256"] is None and data["override_sha256"] == expected
    assert "empty EDID" in data["activation_issue"]
    assert main(["override-status", PORT]) == 0
    text = capsys.readouterr().out
    assert "connected=True" in text and "override active=False" in text
    assert data["activation_issue"] in text and "DRM property SHA-256: unavailable" in text
    assert f"Override SHA-256: {expected or 'none'}" in text
    assert slot.read_bytes() == (override or b"") and (port / "edid").read_bytes() == b""


def test_equal_bytes_do_not_mask_driver_refusal(monkeypatch, large, capsys):
    status = system.OverrideStatus(True, large, large, activation_issue=MESSAGE)
    monkeypatch.setattr(system, "override_status", lambda connector, *, allow_empty: status)
    assert main(["override-status", PORT, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["edid_sha256"] == data["override_sha256"]
    assert data["active"] is False and data["activation_issue"] == MESSAGE
    assert main(["override-status", PORT]) == 0
    assert MESSAGE in capsys.readouterr().out


def test_clear_requires_readable_edid_before_restoring_prior_override(tmp_path, guard, monkeypatch, capsys):
    snapshot = system.OverrideSnapshot(PORT, DISPLAY, DISPLAY, tmp_path / "saved.bin", b"")
    monkeypatch.setattr(system, "override_status", lambda connector: system.OverrideStatus(True, DISPLAY, DISPLAY))
    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "reset_override", lambda *args, **kwargs: snapshot)
    assert main(["clear-override", PORT, "--confirm"]) == 0
    text = capsys.readouterr().out
    assert text.index("readable EDID") < text.index(f"override-status {PORT}") < text.index("restore-override")


def test_clear_does_not_recommend_an_unavailable_restore(tmp_path, large, guard, monkeypatch, capsys):
    saved = tmp_path / "saved.bin"
    snapshot = system.OverrideSnapshot(PORT, DISPLAY, large, saved, b"")
    current = system.OverrideStatus(True, DISPLAY, large, MESSAGE)
    monkeypatch.setattr(system, "override_status", lambda connector: current)
    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "reset_override", lambda *args, **kwargs: snapshot)
    assert main(["clear-override", PORT, "--confirm"]) == 0
    text = capsys.readouterr().out
    assert str(saved) in text and MESSAGE in text and "restore-override" not in text


def test_unconfirmed_recovery_does_not_offer_an_unknown_flag(guard, caplog, capsys):
    assert main(["clear-override", PORT]) == 64
    assert "--dry-run to preview" in caplog.text and "--confirm" in caplog.text

    caplog.clear()
    args = ["restore-override", "saved.bin"]
    assert main(args) == 64
    assert "--dry-run to preview" in caplog.text and "--confirm" in caplog.text
    assert main([*args, "--json"]) == 64
    error = json.loads(capsys.readouterr().out)["error"]
    assert "--dry-run to preview" in error and "--confirm to apply" in error
