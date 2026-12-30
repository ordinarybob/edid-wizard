"""Backend contract tests for Stage 4A APIs, 409 reasons, batching, and backup discovery."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("flask")

from flask import g, session  # noqa: E402
from werkzeug.exceptions import HTTPException  # noqa: E402

from edid_wizard import _extra_bootloaders, _immutable, _polkit, backup, persist, system  # noqa: E402
from edid_wizard._polkit_contract import PolkitHelperError, PolkitStatus  # noqa: E402
from edid_wizard.persist import status as persist_status  # noqa: E402
from edid_wizard.persist._state import digest  # noqa: E402
from edid_wizard.web import _http, _persistence, _trials  # noqa: E402
from edid_wizard.web.app import create_app  # noqa: E402
from tests.web_helpers import (  # noqa: E402
    CONNECTOR,
    authenticated_client,
    delivery,
    device_delivery,
)


def _enable_polkit(monkeypatch: pytest.MonkeyPatch, *, available: bool = True, reason: str = "ready") -> None:
    polkit_status = PolkitStatus(available=available, reason=reason)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: available)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: polkit_status)
    monkeypatch.setattr(
        system,
        "require_root",
        lambda action: (_ for _ in ()).throw(PermissionError("root required")),
    )


def _write_backup_pair(
    directory: Path,
    connector: str,
    stem: str,
    original: bytes,
    applied: bytes,
    mtime: float,
    *,
    file_field: str | None = None,
    record_connector: str | None = None,
) -> tuple[Path, Path]:
    bin_path = directory / f"{stem}.bin"
    sidecar_path = directory / f"{stem}.override.json"
    bin_path.write_bytes(original)
    record = {
        "version": 1,
        "file": f"{stem}.bin" if file_field is None else file_field,
        "connector": connector if record_connector is None else record_connector,
        "original_sha256": digest(original),
        "previous": None,
        "applied": applied.hex(),
        "endpoint": [1, 2],
        "activate": True,
    }
    sidecar_path.write_text(json.dumps(record), encoding="utf-8")
    os.utime(bin_path, (mtime, mtime))
    os.utime(sidecar_path, (mtime, mtime))
    return bin_path, sidecar_path


def test_shutdown_returns_501_without_closing_and_409_operation_busy(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes,
) -> None:
    app = create_app()
    client = authenticated_client(app)
    trials = app.extensions["edid_wizard_trials"]
    app.config.pop("EDID_WIZARD_SHUTDOWN", None)

    resp = client.post("/api/shutdown", json={})
    assert resp.status_code == 501
    data = resp.get_json()
    assert data["code"] == "shutdown_unsupported"
    assert data["status"] == 501
    assert data["success"] is False
    assert data["request_id"]
    assert trials._closing is False

    # Subsequent reservation still works because 501 did not set _closing.
    invoked = threading.Event()
    app.config["EDID_WIZARD_SHUTDOWN"] = invoked.set
    with trials.reserve(CONNECTOR):
        busy = client.post("/api/shutdown", json={})
        assert busy.status_code == 409
        assert busy.get_json()["reason"] == "operation_busy"
        assert not invoked.wait(timeout=0.05)

    assert trials._closing is False
    ok = client.post("/api/shutdown", json={})
    assert ok.status_code == 200
    assert ok.get_json() == {"shutting_down": True}
    assert invoked.wait(timeout=2.0)

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda connector: lg_g4_raw)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: lg_g4_raw)
    monkeypatch.setattr(
        system, "override_status", lambda connector, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )
    after = client.post("/api/read/" + CONNECTOR)
    assert after.status_code == 200


def test_status_reports_read_error_kinds_and_connected_flags(monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes) -> None:
    app = create_app()
    client = authenticated_client(app)
    connectors = [
        "card0-HDMI-A-1",
        "card0-DP-1",
        "card0-DP-2",
        "card0-DP-3",
        "card0-DP-4",
        "card0-DP-5",
    ]
    monkeypatch.setattr("edid_wizard.web.app.list_drm_connectors", lambda: connectors)

    def fake_read(conn: str) -> bytes:
        if conn == "card0-HDMI-A-1":
            return lg_g4_raw
        if conn == "card0-DP-1":
            raise system._EmptyEdid("empty")
        if conn == "card0-DP-2":
            raise system._EmptyEdid("empty")
        if conn == "card0-DP-3":
            raise PermissionError("denied")
        if conn == "card0-DP-4":
            raise ValueError("bad checksum")
        raise OSError("i/o error")

    def fake_connected(conn: str) -> bool:
        if conn == "card0-DP-3":
            raise PermissionError("denied")
        if conn == "card0-DP-5":
            raise OSError("sysfs unavailable")
        return conn in ("card0-HDMI-A-1", "card0-DP-2", "card0-DP-4")

    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", fake_read)
    monkeypatch.setattr("edid_wizard.web.app.system.connector_connected", fake_connected)

    data = client.get("/api/status").get_json()
    assert data["connector_count"] == 6
    assert data["read_error_kinds"] == {
        "card0-DP-1": "disconnected",
        "card0-DP-2": "empty",
        "card0-DP-3": "permission_denied",
        "card0-DP-4": "parse_error",
        "card0-DP-5": "unreadable",
    }
    assert len(data["connected_displays"]) == 1
    assert data["connected_displays"][0]["connected"] is True

    by_conn = {entry["connector"]: entry for entry in data["connectors"]}
    assert by_conn["card0-HDMI-A-1"]["connected"] is True
    assert by_conn["card0-HDMI-A-1"]["error_kind"] is None
    assert by_conn["card0-DP-1"]["connected"] is False
    assert by_conn["card0-DP-1"]["error_kind"] == "disconnected"
    assert by_conn["card0-DP-2"]["connected"] is True
    assert by_conn["card0-DP-2"]["error_kind"] == "empty"
    assert by_conn["card0-DP-3"]["connected"] is None
    assert by_conn["card0-DP-3"]["error_kind"] == "permission_denied"
    assert by_conn["card0-DP-4"]["connected"] is True
    assert by_conn["card0-DP-4"]["error_kind"] == "parse_error"
    assert by_conn["card0-DP-5"]["connected"] is None
    assert by_conn["card0-DP-5"]["error_kind"] == "unreadable"


def test_installations_status_batches_probes_isolates_errors_and_handles_403_list(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes, tmp_path: Path,
) -> None:
    app = create_app()
    client = authenticated_client(app)

    counts = {"host": 0, "sb": 0, "desktop": 0}

    def fake_host() -> Any:
        counts["host"] += 1
        return SimpleNamespace(kind="generic", to_dict=lambda: {"immutable": False, "distro": "test"})

    def fake_sb() -> Any:
        counts["sb"] += 1
        return SimpleNamespace(to_dict=lambda: {"secure_boot": False})

    def fake_desktop() -> str:
        counts["desktop"] += 1
        return "kde"

    monkeypatch.setattr(_immutable, "detect_host_environment", fake_host)
    monkeypatch.setattr(_extra_bootloaders, "assess_uki_safety", fake_sb)
    monkeypatch.setattr(persist, "detect_desktop_environment", fake_desktop)
    monkeypatch.setattr(persist, "list_installations", lambda: ["card0-DP-1", "card0-DP-2"])

    seen: dict[str, dict[str, Any]] = {}

    def fake_status(connector: str, **kwargs: Any) -> dict[str, Any]:
        seen[connector] = kwargs
        if connector == "card0-DP-2":
            raise PermissionError("0600 record")
        host_copy = kwargs["host_environment"]
        sb_copy = kwargs["secure_boot"]
        assert host_copy == {"immutable": False, "distro": "test"}
        assert sb_copy == {"secure_boot": False}
        assert kwargs["desktop_environment"] == "kde"
        return {
            "connector": connector,
            "host_environment": host_copy,
            "secure_boot": sb_copy,
            "loaded_hex": kwargs.get("loaded_hex"),
        }

    monkeypatch.setattr(persist, "get_persistence_status", fake_status)

    # loaded_hex without connector is rejected.
    bad = client.post("/api/installations/status", json={"loaded_hex": lg_g4_raw.hex()})
    assert bad.status_code == 400

    resp = client.post(
        "/api/installations/status",
        json={"connector": CONNECTOR, "loaded_hex": lg_g4_raw.hex()},
    )
    assert resp.status_code == 200
    body = resp.get_json()
    assert counts == {"host": 1, "sb": 1, "desktop": 1}
    assert body["connectors"] == ["card0-DP-1", "card0-DP-2"]
    assert body["list_error"] is None
    assert body["list_status"] == 0
    assert seen[CONNECTOR]["loaded_hex"] == lg_g4_raw.hex()
    assert "loaded_hex" not in seen["card0-DP-1"]
    assert body["statuses"][CONNECTOR]["loaded_hex"] == lg_g4_raw.hex()
    assert body["statuses"]["card0-DP-2"]["needs_sudo"] is True
    assert "error" in body["statuses"]["card0-DP-2"]

    # Returned dicts must be independent copies.
    body["statuses"][CONNECTOR]["host_environment"]["distro"] = "mutated"
    assert body["statuses"]["card0-DP-1"]["host_environment"]["distro"] == "test"
    assert body["host_environment"]["distro"] == "test"

    # list_installations 403 still preserves bound connector status.
    monkeypatch.setattr(
        persist,
        "list_installations",
        lambda: (_ for _ in ()).throw(PermissionError("state dir 0700")),
    )
    limited = client.post("/api/installations/status", json={"connector": CONNECTOR})
    assert limited.status_code == 200
    limited_body = limited.get_json()
    assert limited_body["list_status"] == 403
    assert "persist-status" in limited_body["list_error"]
    assert limited_body["connectors"] == []
    assert CONNECTOR in limited_body["statuses"]

    # Verify get_persistence_status itself respects injected None values without re-probing.
    probe_calls = {"host": 0, "sb": 0, "desktop": 0}
    monkeypatch.setattr(
        persist_status,
        "detect_host_environment",
        lambda: probe_calls.__setitem__("host", probe_calls["host"] + 1),
    )
    monkeypatch.setattr(
        persist_status,
        "assess_uki_safety",
        lambda: probe_calls.__setitem__("sb", probe_calls["sb"] + 1),
    )
    monkeypatch.setattr(
        persist,
        "detect_desktop_environment",
        lambda: probe_calls.__setitem__("desktop", probe_calls["desktop"] + 1),
    )
    monkeypatch.setattr(system, "connector_connected", lambda c: False)
    monkeypatch.setattr(system, "override_status", lambda c, **kw: system.OverrideStatus(False, b"", None))
    cached = {"k": "v"}
    direct = persist_status.get_persistence_status(
        CONNECTOR,
        firmware_dir=str(tmp_path / "fw"),
        edid_dir=str(tmp_path / "ov"),
        service_dir=str(tmp_path / "svc"),
        rules_dir=str(tmp_path / "rules"),
        state_dir=str(tmp_path / "state"),
        host_environment=cached,
        secure_boot=None,
        desktop_environment="gnome",
    )
    assert probe_calls == {"host": 0, "sb": 0, "desktop": 0}
    assert direct["host_environment"] == {"k": "v"}
    assert direct["host_environment"] is not cached
    assert direct["secure_boot"] is None
    assert direct["desktop_environment"] == "gnome"


def test_override_status_discovers_retained_backups_and_handles_permission_errors(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes, tmp_path: Path,
) -> None:
    app = create_app()
    client = authenticated_client(app)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    outside = tmp_path / "outside.bin"
    outside.write_bytes(lg_g4_raw)

    # Create 6 valid pairs with increasing mtimes; newest 5 must be returned descending.
    for idx in range(6):
        applied = bytearray(lg_g4_raw)
        applied[12] = idx
        applied[127] = (-sum(applied[:127])) & 0xFF
        _write_backup_pair(
            backup_dir,
            CONNECTOR,
            f"{CONNECTOR}_20260101_00000{idx}",
            lg_g4_raw,
            bytes(applied),
            1700000000 + idx,
        )

    # Create invalid/unsafe entries that must be skipped.
    (backup_dir / f"{CONNECTOR}_corrupt.override.json").write_text("{not-json", encoding="utf-8")
    _write_backup_pair(
        backup_dir,
        CONNECTOR,
        f"{CONNECTOR}_escape",
        lg_g4_raw,
        lg_g4_raw,
        1700000100,
        file_field="../outside.bin",
    )
    _write_backup_pair(
        backup_dir,
        CONNECTOR,
        f"{CONNECTOR}_wrongconn",
        lg_g4_raw,
        lg_g4_raw,
        1700000101,
        record_connector="card0-DP-9",
    )
    if os.name == "posix":
        link_path = backup_dir / f"{CONNECTOR}_link.override.json"
        link_path.symlink_to(outside)

    newest_applied = bytearray(lg_g4_raw)
    newest_applied[12] = 5
    newest_applied[127] = (-sum(newest_applied[:127])) & 0xFF
    newest_sha = hashlib.sha256(newest_applied).hexdigest()

    monkeypatch.setattr(backup, "_directory", lambda name, *, create=False: backup_dir)
    monkeypatch.setattr(
        system,
        "override_status",
        lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, bytes(newest_applied)),
    )

    resp = client.post("/api/override-status", json={"connector": CONNECTOR})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["retained_backups_access_limited"] is False
    retained = data["retained_backups"]
    assert len(retained) == 5
    assert retained[0]["applied_sha256"] == newest_sha
    assert retained[0]["matches_current_override"] is True
    assert retained[1]["matches_current_override"] is False
    expected_cmd = shlex.quote(retained[0]["backup_path"])
    assert expected_cmd in retained[0]["recovery_preview_command"]
    assert retained[0]["recovery_preview_command"].endswith("--dry-run")
    assert retained[0]["recovery_command"].endswith("--confirm")
    assert all("escape" not in row["backup_path"] and "wrongconn" not in row["backup_path"] for row in retained)

    # PermissionError on sidecar read marks access_limited=True without failing the request.
    real_read = backup._read_file

    def deny_one(path: Path, limit: int) -> bytes:
        if path.name.endswith("_000005.override.json"):
            raise PermissionError("0600 backup")
        return real_read(path, limit)

    monkeypatch.setattr(backup, "_read_file", deny_one)
    partial = client.post("/api/override-status", json={"connector": CONNECTOR})
    assert partial.status_code == 200
    assert partial.get_json()["retained_backups_access_limited"] is True
    partial_retained = partial.get_json()["retained_backups"]
    assert len(partial_retained) == 5
    assert all("_000005" not in row["backup_path"] for row in partial_retained)

    # PermissionError listing directory returns empty list with access_limited=True.
    monkeypatch.setattr(
        backup,
        "_directory",
        lambda name, *, create=False: (_ for _ in ()).throw(PermissionError("0700 dir")),
    )
    denied = client.post("/api/override-status", json={"connector": CONNECTOR})
    assert denied.status_code == 200
    assert denied.get_json()["retained_backups"] == []
    assert denied.get_json()["retained_backups_access_limited"] is True


def test_409_reason_codes_csrf_message_and_plain_http_errors(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes,
) -> None:
    app = create_app()
    client = authenticated_client(app)
    no_csrf = authenticated_client(app, csrf=False)

    csrf_resp = no_csrf.post("/api/diff", json={"original_hex": lg_g4_raw.hex(), "modified_hex": lg_g4_raw.hex()})
    assert csrf_resp.status_code == 403
    assert "reloading clears unsaved edits and drafts" in csrf_resp.get_json()["error"]

    # Stale origin across a different session.
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    other_client = authenticated_client(app)
    stale_origin = other_client.post("/api/export", json=delivery(proposed))
    assert stale_origin.status_code == 409
    assert stale_origin.get_json()["reason"] == "session_or_restart"
    assert "source display or session" in stale_origin.get_json()["error"]

    # Stale ticket (wrong edited bytes).
    alt = bytearray(lg_g4_raw)
    alt[12] ^= 1
    alt[127] = (-sum(alt[:127])) & 0xFF
    stale_ticket = client.post("/api/export", json={**delivery(proposed), "edid_hex": bytes(alt).hex()})
    assert stale_ticket.status_code == 409
    assert stale_ticket.get_json()["reason"] == "ticket_stale_or_used"
    assert "edited copy" in stale_ticket.get_json()["error"]

    # Connector mismatch on offline review.
    offline = client.post("/api/parse", json={"edid_hex": lg_g4_raw.hex()}).get_json()
    mismatch = client.post("/api/persist", json={**delivery(offline), "connector": CONNECTOR, "confirm": True})
    assert mismatch.status_code == 409
    assert mismatch.get_json()["reason"] == "connector_mismatch"

    # Override changed.
    monkeypatch.setattr(system, "override_status", lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None))
    ov_changed = client.post("/api/override-status", json={"connector": CONNECTOR, "sha256": "a" * 64})
    assert ov_changed.status_code == 409
    assert ov_changed.get_json()["reason"] == "override_changed"

    # Display changed during persist.
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(_persistence, "validate_delivery", lambda *a, **kw: None)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda conn: bytes(alt))
    disp_changed = client.post("/api/persist", json=proposed)
    assert disp_changed.status_code == 409
    assert disp_changed.get_json()["reason"] == "display_changed"

    # Trial not pending.
    trial = _trials.Trial("owner", [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, b"")], 15)
    with app.test_request_context("/api/trial"):
        with pytest.raises(HTTPException) as exc_info:
            trial.request_decision("keep")
        assert exc_info.value.code == 409
        assert g.error_extra["reason"] == "trial_not_pending"


def test_pre_write_polkit_preserves_tickets_and_review_id_rejects_other_sessions(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes,
) -> None:
    app = create_app()
    client = authenticated_client(app)
    other_client = authenticated_client(app)
    _enable_polkit(monkeypatch)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda conn: lg_g4_raw)
    monkeypatch.setattr(_persistence, "validate_delivery", lambda *a, **kw: None)

    assert not _http.is_pre_write_polkit_error(PolkitHelperError("bad", status_code=400, code="invalid", payload={}))
    assert not _http.is_pre_write_polkit_error(PolkitHelperError("busy", status_code=409, code="conflict", payload={}))
    assert _http.is_pre_write_polkit_error(
        PolkitHelperError("not run", status_code=409, code="conflict", payload={"launched": False}),
    )
    assert _http.is_pre_write_polkit_error(
        PolkitHelperError("clean", status_code=400, code="invalid", payload={"mutated": False}),
    )
    assert _http.is_pre_write_polkit_error(
        PolkitHelperError("pre", status_code=403, code="refused", payload={"pre_write": True}),
    )
    assert not _http.is_pre_write_polkit_error(
        PolkitHelperError("ran", status_code=409, code="conflict", payload={"launched": True}),
    )
    assert not _http.is_pre_write_polkit_error(
        PolkitHelperError("wrote", status_code=400, code="fail", payload={"mutated": True, "pre_write": True}),
    )
    assert not _http.is_pre_write_polkit_error(
        PolkitHelperError("bak", status_code=409, code="fail", payload={"launched": False, "backup_path": "/x"}),
    )

    attempts = {"n": 0}

    def fake_persist(op: str, payload: dict[str, Any], **kw: Any) -> dict[str, Any]:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PolkitHelperError(
                "Pre-write conflict", status_code=409, code="conflict", payload={"pre_write": True},
            )
        if attempts["n"] == 2:
            raise PolkitHelperError("Ambiguous conflict", status_code=409, code="conflict", payload={})
        raise AssertionError("Should not reach third attempt")

    monkeypatch.setattr(_polkit, "invoke_persist_helper", fake_persist)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    first = client.post("/api/persist", json=proposed)
    assert first.status_code == 409
    second = client.post("/api/persist", json=proposed)
    assert second.status_code == 409
    third = client.post("/api/persist", json=proposed)
    assert third.status_code == 409
    assert third.get_json()["reason"] == "ticket_stale_or_used"
    assert attempts["n"] == 2

    # review_id resolves in the owning session and rejects a different session.
    reviews = _http.Reviews()
    with client.session_transaction() as sess:
        owner_a = sess["owner"]
    with other_client.session_transaction() as sess:
        owner_b = sess["owner"]
    with app.test_request_context("/api/parse"):
        session["owner"] = owner_a
        origin_a = reviews.origin(lg_g4_raw, CONNECTOR)
        token = reviews.issue(origin_a, lg_g4_raw, original=lg_g4_raw, connector=CONNECTOR)
        resolved = reviews.resolve_delivery({"review_id": token, "connector": CONNECTOR}, device=True)
        assert resolved.original == lg_g4_raw and resolved.connector == CONNECTOR
    with app.test_request_context("/api/parse"):
        session["owner"] = owner_b
        with pytest.raises(HTTPException) as exc_info:
            reviews.resolve_delivery({"review_id": token, "connector": CONNECTOR}, device=True)
        assert exc_info.value.code == 409
        assert g.error_extra["reason"] == "session_or_restart"


def test_reverted_trial_includes_restored_edid_sha256_and_sanitizes_trial_error(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes, tmp_path: Path,
) -> None:
    app = create_app()
    client = authenticated_client(app)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(
        system, "override_status", lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )

    @contextmanager
    def fake_write(connector: str, raw: bytes, **kwargs: Any) -> Any:
        snap = system.OverrideSnapshot(connector, lg_g4_raw, None, tmp_path / "r.bin", raw, activate=True)
        yield snap, lambda: None

    monkeypatch.setattr(system, "write_trial", fake_write)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    started = client.post("/api/write", json={**proposed, "timeout_seconds": 15}).get_json()
    undone = client.post("/api/trial", json={"trial_id": started["trial_id"], "decision": "undo"}).get_json()
    assert undone["state"] == "reverted"
    assert undone["restored_edid_sha256"] == digest(lg_g4_raw)

    # Multi-target group trial includes restored_edid_sha256 on each target entry.
    edits = [
        system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, b""),
        system.DisplayEdit("card0-DP-1", lg_g4_raw, lg_g4_raw, b""),
    ]
    group_trial = _trials.Trial("owner", edits, 15)
    group_trial._state = "reverted"
    group_res, group_code = group_trial.result()
    assert group_code == 200
    assert [row["restored_edid_sha256"] for row in group_res["targets"]] == [digest(lg_g4_raw), digest(lg_g4_raw)]

    # trial.error redacts secrets on rollback errors, keeps backup paths, and redacts non-rollback paths.
    secret_trial = _trials.Trial("owner", edits[:1], 15)
    secret_trial._record_failure(edits[:1], system.OverrideRollbackError("Rollback failed password=abc"))
    secret_res, secret_code = secret_trial.result()
    assert secret_code == 500
    assert secret_res["state"] == "rollback_failed"
    assert secret_res["error"] == "Rollback did not finish cleanly. Check the current display state and backup."
    assert "password" not in secret_res["error"].lower()
    assert "abc" not in secret_res["error"]

    path_trial = _trials.Trial("owner", edits[:1], 15)
    path_trial._record_failure(edits[:1], system.OverrideRollbackError("Rollback failed; keep /tmp/backup-r.bin"))
    path_res, path_code = path_trial.result()
    assert path_code == 500
    assert path_res["state"] == "rollback_failed"
    assert "/tmp/backup-r.bin" in path_res["error"]

    err_trial = _trials.Trial("owner", edits[:1], 15)
    err_trial._record_failure(edits[:1], ValueError("Invalid EDID at /home/alice/file.bin"))
    err_res, err_code = err_trial.result()
    assert err_code == 400
    assert err_res["state"] == "failed"
    assert "/home/alice" not in err_res["error"]
    assert "<path>" in err_res["error"]


def test_step4b_challenger_regressions(
    monkeypatch: pytest.MonkeyPatch, lg_g4_raw: bytes, tmp_path: Path,
) -> None:
    from edid_wizard import editor
    from edid_wizard.persist import _state

    # 1. Missing pkexec carries launched=False, emits needs_sudo=True, and leaves no phantom trial.
    app = create_app()
    client = authenticated_client(app)
    _enable_polkit(monkeypatch)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda conn: lg_g4_raw)
    monkeypatch.setattr(
        system, "override_status", lambda conn, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )
    monkeypatch.setattr("edid_wizard._polkit.shutil.which", lambda name: None)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    no_pkexec = client.post("/api/write", json={**proposed, "timeout_seconds": 15})
    assert no_pkexec.status_code == 503
    assert no_pkexec.get_json()["needs_sudo"] is True
    assert client.get("/api/trials").get_json()["trials"] == []

    # 2. emergency_baseline_replayed=True omits restored_edid_sha256 on reverted trials (direct + polkit).
    @contextmanager
    def replay_write(connector: str, raw: bytes, **kwargs: Any) -> Any:
        snap = system.OverrideSnapshot(
            connector, lg_g4_raw, None, tmp_path / "replay.bin", raw,
            activate=True, emergency_baseline_replayed=True,
        )
        yield snap, lambda: None

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(system, "write_trial", replay_write)
    replayed_direct = client.post("/api/write", json={**proposed, "timeout_seconds": 15}).get_json()
    undone_direct = client.post("/api/trial", json={"trial_id": replayed_direct["trial_id"], "decision": "undo"})
    undone_body = undone_direct.get_json()
    assert undone_body["state"] == "reverted"
    assert undone_body["emergency_baseline_replayed"] is True
    assert "restored_edid_sha256" not in undone_body

    class _ReplaySession:
        def decide(self, decision: str) -> dict[str, Any]:
            return {"state": "reverted", "emergency_baseline_replayed": [CONNECTOR]}

        def close(self) -> None:
            pass

    polkit_trial = _trials.Trial("owner", [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, b"")], 15)
    polkit_trial._state = "reverting"
    polkit_trial._finish_polkit_session(_ReplaySession())  # type: ignore[arg-type]
    pk_res, pk_code = polkit_trial.result()
    assert pk_code == 200 and pk_res["state"] == "reverted"
    assert pk_res["emergency_baseline_replayed"] is True
    assert "restored_edid_sha256" not in pk_res

    # 3. admin_cli() falls back to _DEFAULT_CLI when detect_host_environment raises PermissionError.
    monkeypatch.setattr("edid_wizard.persist._state.sys.argv", ["pytest"])
    monkeypatch.setattr(_state, "_absolute_cli_path", lambda: "/nonexistent/edid-wizard")
    monkeypatch.setattr(
        _immutable,
        "detect_host_environment",
        lambda: (_ for _ in ()).throw(PermissionError("denied")),
    )
    assert _state.admin_cli() == _state._DEFAULT_CLI

    # 4. shutdown_fn() raising resets trials._closing = False.
    trials = app.extensions["edid_wizard_trials"]

    def failing_shutdown() -> None:
        raise RuntimeError("boom")

    app.config["EDID_WIZARD_SHUTDOWN"] = failing_shutdown
    failed_stop = client.post("/api/shutdown", json={})
    assert failed_stop.status_code == 500
    assert trials._closing is False

    # 5. passphrase is redacted in _http.failure() and Polkit rollback preserves /var/lib/edid-wizard/.
    _, pass_data = _http.failure(system.OverrideRollbackError("Rollback failed passphrase=topsecret"))
    assert "passphrase" not in pass_data["error"].lower()
    assert "topsecret" not in pass_data["error"]
    _, pk_rb = _http.failure(
        PolkitHelperError(
            "Keep /var/lib/edid-wizard/backups/a.bin not /home/alice/x",
            status_code=500,
            code="rollback_failed",
            payload={"rollback_failed": True},
        ),
    )
    assert "/var/lib/edid-wizard/backups/a.bin" in pk_rb["error"]
    assert "/home/alice" not in pk_rb["error"]
    assert "<path>" in pk_rb["error"]

    # 6. Reviews eviction prunes companion maps atomically under the same lock.
    reviews = _http.Reviews()
    cap = editor.MAX_PLAN_BYTES // (4 * 128)
    with app.test_request_context("/api/parse"):
        session["owner"] = "owner-evict"
        origin = reviews.origin(lg_g4_raw, CONNECTOR)
        first_token = reviews.issue(origin, lg_g4_raw, original=lg_g4_raw, connector=CONNECTOR)
        reviews._removal_plans[first_token] = "a" * 64
        reviews._recovery_approvals[first_token] = {"k": "v"}
        for _ in range(cap):
            reviews.issue(origin, lg_g4_raw, original=lg_g4_raw, connector=CONNECTOR)
    assert first_token not in reviews._tickets
    assert first_token not in reviews._deliveries
    assert first_token not in reviews._removal_plans
    assert first_token not in reviews._recovery_approvals
