"""Discovery of owners and interrupted operations in an isolated state directory."""

from __future__ import annotations

import json
from dataclasses import asdict

import pytest

from edid_wizard import persist
from edid_wizard._errors import PersistError
from edid_wizard.persist import _state
from edid_wizard.persist._paths import Paths


def _record(root, name):
    installation = _state.Installation(name, "systemd", Paths(state=str(root)), "a" * 64, "b" * 64)
    installation.artifacts[str(installation.primary[0])] = installation.sha256
    installation.record.write_text(json.dumps(asdict(installation)), encoding="utf8")
    return installation.record


def test_known_sorted_owners_without_any_hardware(tmp_path):
    assert persist.list_installations(state_dir=str(tmp_path / "absent")) == []
    _record(tmp_path, "card3-DP-2")
    _record(tmp_path, "card0-HDMI-A-1")
    for name in ("not-a-record", "installation-root.json", "installation-card1-HDMI-A-1.json.bak",
                 "installation-card9-DP-1.json.tmp", "transaction-card1-DP-1.json.tmp", "transaction-root.json"):
        (tmp_path / name).write_bytes(b"not an installation")
    roots = Paths(state=str(tmp_path))
    detached = "card1-DP-1"
    roots.journal(detached).write_bytes(b'{"connector":')
    roots.journal("card3-DP-2").write_bytes(b"")
    assert persist.list_installations(state_dir=roots.state) == ["card0-HDMI-A-1", detached, "card3-DP-2"]
    assert persist.service_reload_id(detached, state_dir=roots.state) is None


def test_journal_iterator_excludes_group_and_rejects_nonregular_entries(tmp_path):
    roots = Paths(state=str(tmp_path))
    port = "card3-DP-2"
    _record(tmp_path, "card0-HDMI-A-1")
    roots.journal("group").write_bytes(b"")
    roots.journal(port).write_bytes(b"")
    assert list(_state.iter_journals(roots.state)) == [(port, roots.journal(port))]
    roots.journal("card1-DP-1").mkdir()
    with pytest.raises(OSError, match="regular file"):
        list(_state.iter_journals(roots.state))


@pytest.mark.parametrize("issue", ["invalid", "missing-id", "different", "too-big"])
def test_invalid_records_cannot_supply_a_recovery_target(tmp_path, issue):
    path = _record(tmp_path, "card0-DP-3")
    data = json.loads(path.read_bytes())
    if issue == "invalid":
        path.write_text("{", encoding="utf8")
    elif issue == "too-big":
        path.write_bytes(path.read_bytes() + b" " * _state._MAX_RECORD_BYTES)
    else:
        if issue == "different":
            data["connector"] = "card0-DP-1"
        else:
            del data["installation_id"]
        path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(PersistError, match="Invalid installation"):
        persist.list_installations(state_dir=str(tmp_path))


def test_bound_and_regular_files_only(tmp_path, monkeypatch):
    path = tmp_path / "installation-card0-DP-1.json"
    path.mkdir()
    with pytest.raises(OSError, match="regular file"):
        persist.list_installations(state_dir=str(tmp_path))
    monkeypatch.setattr(_state, "_MAX_STATE_ENTRIES", 0)
    with pytest.raises(PersistError, match="Too many entries"):
        persist.list_installations(state_dir=str(tmp_path))


def test_http_discovery_is_private_and_independent_of_active_status(monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import CONNECTOR, authenticated_client, local_client

    app = create_app()
    client = authenticated_client(app)
    monkeypatch.setattr(persist, "list_installations", lambda: [CONNECTOR])
    assert local_client(app).get("/api/installations").status_code == 401
    assert client.get("/api/installations").json == {"connectors": [CONNECTOR]}
    assert client.get("/api/installations?state_dir=other").status_code == 400

    def inaccessible():
        raise PermissionError("private internal path")

    monkeypatch.setattr(persist, "list_installations", inaccessible)
    monkeypatch.setattr(persist, "get_persistence_status", lambda *a, **kw: {"apply_verified": True})
    response = client.get("/api/installations")
    assert response.status_code == 403 and "private internal path" not in response.json["error"]
    current = client.get("/api/persist-status", query_string={"connector": CONNECTOR})
    assert current.status_code == 200 and current.json["apply_verified"]
