"""Read-only display snapshots, stale selections and offline recovery, using simulated Linux state."""

from __future__ import annotations

import json
from functools import partial
from hashlib import sha256
from unittest.mock import Mock

import pytest

from edid_wizard import cli, persist, system
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant

SLOT = "/api/override-status"
BEFORE = "/api/installation-original"


@pytest.fixture
def client():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    return authenticated_client(create_app())


def test_identification_distinguishes_readable_and_unavailable_connectors(client, monkeypatch):
    other = "card1-DP-1"
    monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", lambda: [other, PORT])
    read = Mock(side_effect=[PermissionError(), DISPLAY])
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", read)
    assert client.get("/api/connectors").json["connectors"] == [other, PORT]
    read.assert_not_called()
    result = client.get("/api/status").json
    assert list(result["read_errors"]) == [other]
    display, = result["connected_displays"]
    model = int.from_bytes(DISPLAY[10:12], "little")
    assert display["connector"] == PORT and display["display_id"] == f"{display['manufacturer']}{model:04X}"
    assert display["edid_sha256"] == sha256(DISPLAY).hexdigest()
    assert DISPLAY.hex() not in json.dumps(result)


def test_unknown_connection_is_preserved_in_cli_and_web_status(client, monkeypatch, capsys):
    current = system.OverrideStatus(False, b"", DISPLAY, connection_unknown=True)
    read = Mock(return_value=current)
    monkeypatch.setattr(system, "override_status", read)
    assert cli.main(["override-status", PORT, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["connected"] is None and result["active"] is None and result["edid_sha256"] is None
    assert result["override_sha256"] == sha256(DISPLAY).hexdigest()
    assert cli.main(["override-status", PORT]) == 0
    assert "connected=unknown  override active=unknown" in capsys.readouterr().out
    slot_resp = client.post(SLOT, json={"connector": PORT}).json
    for k, v in result.items():
        assert slot_resp[k] == v
    assert isinstance(slot_resp["retained_backups"], list)
    assert isinstance(slot_resp["retained_backups_access_limited"], bool)
    read.assert_called_with(PORT, allow_empty=True)
    read.return_value = system.OverrideStatus(False, b"", None)
    unplugged = client.post(SLOT, json={"connector": PORT}).json
    assert unplugged["connected"] is False and unplugged["active"] is False and unplugged["override_sha256"] is None


def test_temporary_copy_requires_the_selected_digest_and_a_fresh_read(client, monkeypatch):
    staged = display_variant()
    read = Mock(return_value=system.OverrideStatus(True, DISPLAY, staged))
    monkeypatch.setattr(system, "override_status", read)
    metadata = client.post(SLOT, json={"connector": PORT}).json
    assert metadata["active"] is False and "override_hex" not in metadata
    assert metadata["edid_sha256"] == sha256(DISPLAY).hexdigest()
    payload = {"connector": PORT, "sha256": sha256(staged).hexdigest()}
    assert client.post(SLOT, json=payload).json == {**metadata, "override_hex": staged.hex()}
    for changed in (DISPLAY, None):
        read.return_value = system.OverrideStatus(True, DISPLAY, changed)
        assert client.post(SLOT, json=payload).status_code == 409
    read.side_effect = PermissionError()
    denied = client.post(SLOT, json={"connector": PORT})
    assert denied.status_code == 403 and "override_sha256" not in denied.json


def test_pre_install_copy_verifies_unplugged_owner_and_backup(client, tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    installed = lab.install("systemd", display_variant())
    lab.connected = False
    status = lab.status()
    assert "pre_install_hex" not in status and status["effective_hex"] is None
    assert status["pre_install_sha256"] == sha256(DISPLAY).hexdigest()
    assert status["pre_install_sha256"] != status["installation_sha256"]
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=lab.roots.state, edid_dir=lab.roots.overrides,
        firmware_dir=lab.roots.firmware, service_dir=lab.roots.services, rules_dir=lab.roots.rules,
    ))
    payload = {"connector": PORT, "installation_id": installed.installation_id, "sha256": status["pre_install_sha256"]}
    assert client.post(BEFORE, json=payload).json == {**payload, "edid_hex": DISPLAY.hex()}
    for mismatch in ({"installation_id": "11" * 16}, {"sha256": status["installation_sha256"]}):
        assert client.post(BEFORE, json=payload | mismatch).status_code == 409
    installed.backup_path.write_bytes(installed.backup_path.read_bytes() + b" ")
    assert client.post(BEFORE, json=payload).status_code == 409
    assert lab.status()["pre_install_sha256"] is None
    assert not lab.writes and not lab.restores


def test_pre_install_bytes_stay_private_during_a_boot_trial(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.install("systemd", display_variant(), install_grace=True, grace_script_dir=lab.roots.scripts)
    status = lab.status(include_pre_install=True)
    assert status["pending_confirmation"] and status["pre_install_sha256"] is None and "pre_install_hex" not in status


@pytest.mark.parametrize("path", [SLOT, BEFORE])
def test_copy_requests_validate_connector_and_fields_before_reading(path, client, monkeypatch):
    read = Mock(side_effect=AssertionError("unexpected read"))
    monkeypatch.setattr(system, "override_status", read)
    monkeypatch.setattr(persist, "get_persistence_status", read)
    payload = {"connector": PORT, "sha256": "12" * 32}
    if path == BEFORE:
        payload["installation_id"] = "34" * 16
    for changes in ({"connector": None}, {"connector": PORT + "\n"}, {"source": "other"}, {"sha256": None},
                    {"sha256": "ab" * 31}, {"sha256": "AB" * 32}):
        assert client.post(path, json=payload | changes).status_code == 400
    read.assert_not_called()
