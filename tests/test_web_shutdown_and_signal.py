"""Flask API tests for live signal, capabilities, clean shutdown, and Polkit delegation."""

from __future__ import annotations

import argparse
import io
import os
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("flask")

from edid_wizard import _polkit, _signal, cli, persist, system  # noqa: E402
from edid_wizard._polkit_contract import (  # noqa: E402
    PolkitCancelledError,
    PolkitHelperError,
    PolkitStatus,
)
from edid_wizard._signal import diff_signals  # noqa: E402
from edid_wizard._signal_contract import SignalReading  # noqa: E402
from edid_wizard.persist._state import digest  # noqa: E402
from edid_wizard.web import _http, _persistence, _trials  # noqa: E402
from edid_wizard.web import app as web_app  # noqa: E402
from tests.web_helpers import (  # noqa: E402
    CONNECTOR,
    INSTALLATION_ID,
    authenticated_client,
    device_delivery,
    local_client,
)


def _sample_reading(connector: str = CONNECTOR, **overrides: Any) -> SignalReading:
    fields: dict[str, Any] = {
        "connector": connector,
        "connected": True,
        "enabled": True,
        "dpms": "On",
        "driver": "amdgpu",
        "width": 3840,
        "height": 2160,
        "refresh_hz": 144.0,
        "bpc": 10,
        "pixel_format": "RGB",
        "hdr_active": True,
        "hdr_format": "HDR10",
        "vrr_capable": True,
        "vrr_active": True,
        "link_status": "Good",
        "link_rate": "12G4L",
        "dsc_active": False,
        "sources": ("sysfs", "compositor", "debugfs"),
        "debugfs_enriched": True,
        "summary": "3840×2160 @ 144.00 Hz · 10-bit RGB · VRR on · HDR10 · 12G4L · Link Good",
    }
    fields.update(overrides)
    return SignalReading(**fields)


def _patch_signal_api(monkeypatch, single_fn, all_fn=None) -> None:
    monkeypatch.setattr(_signal, "read_live_signal", single_fn)
    if all_fn is not None:
        monkeypatch.setattr(_signal, "read_all_live_signals", all_fn)
    for module in (web_app, _trials):
        if hasattr(module, "read_live_signal"):
            monkeypatch.setattr(module, "read_live_signal", single_fn)
        if all_fn is not None and hasattr(module, "read_all_live_signals"):
            monkeypatch.setattr(module, "read_all_live_signals", all_fn)


def _set_polkit(monkeypatch, available: bool) -> None:
    status = PolkitStatus(available=available, reason="ready" if available else "policy_missing")
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: available)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: status)
    for module in (web_app, _persistence, _trials, _http):
        if hasattr(module, "is_polkit_available"):
            monkeypatch.setattr(module, "is_polkit_available", lambda **kw: available)
        if hasattr(module, "polkit_status"):
            monkeypatch.setattr(module, "polkit_status", lambda **kw: status)


def _patch_polkit_helpers(monkeypatch, *, persist_fn=None, live_fn=None, trial_cls=None) -> None:
    if persist_fn is not None:
        monkeypatch.setattr(_polkit, "invoke_persist_helper", persist_fn)
        for module in (web_app, _persistence):
            if hasattr(module, "invoke_persist_helper"):
                monkeypatch.setattr(module, "invoke_persist_helper", persist_fn)
    if live_fn is not None:
        monkeypatch.setattr(_polkit, "invoke_live_recovery_helper", live_fn)
        for module in (web_app, _persistence, _trials):
            if hasattr(module, "invoke_live_recovery_helper"):
                monkeypatch.setattr(module, "invoke_live_recovery_helper", live_fn)
    if trial_cls is not None:
        monkeypatch.setattr(_polkit, "PolkitLiveTrialSession", trial_cls)
        for module in (web_app, _trials):
            if hasattr(module, "PolkitLiveTrialSession"):
                monkeypatch.setattr(module, "PolkitLiveTrialSession", trial_cls)


@pytest.fixture
def app():
    return web_app.create_app()


@pytest.fixture
def client(app):
    return authenticated_client(app)


# ---------------------------------------------------------------------------
# /api/signal and /api/signal/<connector>
# ---------------------------------------------------------------------------


def test_signal_endpoints_auth_valid_and_invalid(app, client, monkeypatch):
    anon = local_client(app)
    assert anon.get("/api/signal").status_code == 401
    assert anon.get(f"/api/signal/{CONNECTOR}").status_code == 401

    hdmi = _sample_reading(CONNECTOR)
    dp = _sample_reading("card0-DP-1", connected=False, enabled=False, summary="Disconnected")
    by_name = {hdmi.connector: hdmi, dp.connector: dp}
    _patch_signal_api(
        monkeypatch,
        lambda connector, **kw: by_name[connector],
        lambda **kw: [hdmi, dp],
    )

    all_resp = client.get("/api/signal")
    assert all_resp.status_code == 200
    entries = all_resp.get_json()["signals"]
    assert isinstance(entries, list) and len(entries) == 2
    assert {item["connector"] for item in entries} == {CONNECTOR, "card0-DP-1"}

    one_resp = client.get(f"/api/signal/{CONNECTOR}")
    assert one_resp.status_code == 200
    one = one_resp.get_json()
    assert one["connector"] == CONNECTOR
    assert one["width"] == 3840 and one["height"] == 2160 and one["refresh_hz"] == 144.0
    assert one["bpc"] == 10 and one["pixel_format"] == "RGB"
    assert one["summary"] == hdmi.summary

    assert client.get("/api/signal/invalid_connector").status_code == 400


# ---------------------------------------------------------------------------
# /api/capabilities
# ---------------------------------------------------------------------------


def test_capabilities_reports_polkit_root_and_shutdown(app, client, monkeypatch):
    assert local_client(app).get("/api/capabilities").status_code == 401

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    _set_polkit(monkeypatch, False)
    app.config.pop("EDID_WIZARD_SHUTDOWN", None)
    resp_idle = client.get("/api/capabilities")
    assert resp_idle.status_code == 200
    caps = resp_idle.get_json()
    assert caps["polkit_available"] is False
    assert caps["is_root"] is False
    assert caps["can_shutdown"] is False
    assert caps["auto_shutdown"] is False
    assert caps["heartbeat_interval_ms"] == 15_000
    assert caps["polkit_reason"] == "policy_missing"
    assert caps["polkit_detail"]
    assert caps["admin_cli"]

    _set_polkit(monkeypatch, True)
    app.config["EDID_WIZARD_SHUTDOWN"] = lambda: None
    caps_ready = client.get("/api/capabilities").get_json()
    assert caps_ready["polkit_available"] is True
    assert caps_ready["is_root"] is False
    assert caps_ready["can_shutdown"] is True
    assert caps_ready["polkit_reason"] == "ready"
    assert caps_ready["polkit_detail"]

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    _set_polkit(monkeypatch, False)
    caps_root = client.get("/api/capabilities").get_json()
    assert caps_root["is_root"] is True
    assert caps_root["polkit_available"] is False


def test_signal_hardware_endpoint_direct_polkit_merge_and_403(app, client, monkeypatch):
    assert authenticated_client(app, csrf=False).post(f"/api/signal/{CONNECTOR}/hardware").status_code == 403
    assert client.post("/api/signal/invalid_connector/hardware").status_code == 400

    # 1. Unprivileged read already debugfs-enriched -> returns directly without Polkit.
    enriched = _sample_reading(CONNECTOR, debugfs_enriched=True)
    _patch_signal_api(monkeypatch, lambda conn, **kw: enriched)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    _set_polkit(monkeypatch, True)
    monkeypatch.setattr(
        _polkit,
        "invoke_signal_helper",
        lambda conn: pytest.fail("Polkit must not run when already debugfs_enriched"),
        raising=False,
    )
    direct = client.post(f"/api/signal/{CONNECTOR}/hardware")
    assert direct.status_code == 200 and direct.get_json()["debugfs_enriched"] is True

    # 2. Non-root without debugfs and with Polkit -> invokes helper and merges local compositor reading.
    local_only = _sample_reading(
        CONNECTOR,
        bpc=None,
        pixel_format=None,
        link_rate=None,
        dsc_active=None,
        refresh_hz=120.0,
        hdr_active=True,
        sources=("sysfs", "compositor"),
        debugfs_enriched=False,
    )
    root_debugfs = _sample_reading(
        CONNECTOR,
        bpc=10,
        pixel_format="RGB",
        link_rate="12G4L",
        dsc_active=True,
        refresh_hz=None,
        hdr_active=None,
        sources=("sysfs", "debugfs"),
        debugfs_enriched=True,
    )
    _patch_signal_api(monkeypatch, lambda conn, **kw: local_only)
    helper_calls: list[str] = []
    monkeypatch.setattr(
        _polkit,
        "invoke_signal_helper",
        lambda conn: helper_calls.append(conn) or root_debugfs.to_dict(),
        raising=False,
    )
    merged_resp = client.post(f"/api/signal/{CONNECTOR}/hardware")
    assert merged_resp.status_code == 200
    merged = merged_resp.get_json()
    assert helper_calls == [CONNECTOR]
    assert merged["bpc"] == 10 and merged["link_rate"] == "12G4L" and merged["dsc_active"] is True
    assert merged["refresh_hz"] == 120.0 and merged["hdr_active"] is True
    assert merged["debugfs_enriched"] is True

    # 3. Non-root without Polkit -> 403 needs_sudo with sudo <admin_cli> status <connector>.
    _set_polkit(monkeypatch, False)
    denied = client.post(f"/api/signal/{CONNECTOR}/hardware")
    assert denied.status_code == 403
    denied_json = denied.get_json()
    assert denied_json["needs_sudo"] is True
    assert denied_json["polkit_reason"] == "policy_missing"
    assert denied_json["polkit_detail"]
    assert f"status {CONNECTOR}" in denied_json["command"]
    assert denied_json["hint"]

    # 4. Polkit cancel -> 403 polkit_cancelled without needs_sudo.
    _set_polkit(monkeypatch, True)
    monkeypatch.setattr(
        _polkit,
        "invoke_signal_helper",
        lambda conn: (_ for _ in ()).throw(PolkitCancelledError("cancelled")),
        raising=False,
    )
    cancelled = client.post(f"/api/signal/{CONNECTOR}/hardware")
    assert cancelled.status_code == 403
    assert cancelled.get_json()["code"] == "polkit_cancelled"
    assert "needs_sudo" not in cancelled.get_json()


def test_polkit_trial_merges_local_compositor_telemetry_and_skips_mocked_settle(
    app, client, monkeypatch, lg_g4_raw, tmp_path,
):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    local_before = _sample_reading(
        CONNECTOR, bpc=None, link_rate=None, refresh_hz=144.0, hdr_active=True, debugfs_enriched=False,
        sources=("sysfs", "compositor"),
    )
    local_after = _sample_reading(
        CONNECTOR, bpc=None, link_rate=None, refresh_hz=60.0, hdr_active=False, debugfs_enriched=False,
        sources=("sysfs", "compositor"),
    )
    root_before = _sample_reading(
        CONNECTOR, bpc=10, link_rate="12G4L", refresh_hz=None, hdr_active=None, debugfs_enriched=True,
        sources=("sysfs", "debugfs"),
    )
    root_after = _sample_reading(
        CONNECTOR, bpc=8, link_rate="6G4L", refresh_hz=None, hdr_active=None, debugfs_enriched=True,
        sources=("sysfs", "debugfs"),
    )
    local_iter = iter([local_before, local_after])
    _patch_signal_api(monkeypatch, lambda conn, **kw: next(local_iter))
    assert _trials._should_settle_signal([CONNECTOR]) is False

    backup_path = str(tmp_path / "merge-trial.bin")

    class _MergeSession:
        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            return {
                "snapshots": [{
                    "connector": CONNECTOR,
                    "original_sha256": digest(lg_g4_raw),
                    "applied_sha256": digest(lg_g4_raw),
                    "previous_sha256": None,
                    "backup_path": backup_path,
                    "metadata_sha256": "c" * 64,
                    "activate": True,
                }],
                "signals": {
                    CONNECTOR: {
                        "before": root_before.to_dict(),
                        "after": root_after.to_dict(),
                        "diff": diff_signals(root_before, root_after).to_dict(),
                    }
                },
            }

        def decide(self, decision: str) -> dict[str, Any]:
            return {"state": "reverted"}

        def close(self) -> None:
            pass

    _patch_polkit_helpers(monkeypatch, trial_cls=_MergeSession)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    started = client.post("/api/write", json={**proposed, "timeout_seconds": 20})
    assert started.status_code == 200
    body = started.get_json()
    try:
        assert body["signal_before"]["bpc"] == 10 and body["signal_before"]["refresh_hz"] == 144.0
        assert body["signal_after"]["bpc"] == 8 and body["signal_after"]["refresh_hz"] == 60.0
        assert body["signal_diff"]["changed"] is True
        changed_fields = {item["field"] for item in body["signal_diff"]["changes"]}
        assert {"bpc", "refresh_hz", "hdr_active"}.issubset(changed_fields)
    finally:
        client.post("/api/trial", json={"trial_id": body["trial_id"], "decision": "undo"})


# ---------------------------------------------------------------------------
# /api/shutdown
# ---------------------------------------------------------------------------


def test_shutdown_auth_csrf_idle_and_active_trial_guard(app, client, monkeypatch, lg_g4_raw, tmp_path):
    assert local_client(app).post("/api/shutdown", json={}).status_code == 401
    assert authenticated_client(app, csrf=False).post("/api/shutdown", json={}).status_code == 403

    invoked = threading.Event()
    app.config["EDID_WIZARD_SHUTDOWN"] = invoked.set

    # Idle shutdown succeeds and invokes the configured callback.
    resp = client.post("/api/shutdown", json={})
    assert resp.status_code == 200
    assert resp.get_json()["shutting_down"] is True
    assert invoked.wait(timeout=2.0)

    # Fresh app with an active trial must return 409 and must NOT invoke shutdown.
    busy_app = web_app.create_app()
    busy_client = authenticated_client(busy_app)
    busy_invoked = threading.Event()
    busy_app.config["EDID_WIZARD_SHUTDOWN"] = busy_invoked.set

    trials = busy_app.extensions["edid_wizard_trials"]
    assert trials.has_active() is False

    snapshot = system.OverrideSnapshot(
        connector=CONNECTOR,
        original=lg_g4_raw,
        previous=None,
        backup_path=tmp_path / "active-trial.bin",
        applied=lg_g4_raw,
        activate=True,
    )

    @contextmanager
    def fake_write_trial(*args: Any, **kwargs: Any):
        yield snapshot, lambda: None

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    _patch_signal_api(monkeypatch, lambda connector, **kw: _sample_reading(connector))

    trial = trials.start(
        "session-owner",
        [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, b"")],
        60,
        authorize=lambda: None,
    )
    try:
        assert trial.result(wait_start=True)[0]["pending_confirmation"] is True
        assert trials.has_active() is True
        blocked = busy_client.post("/api/shutdown", json={})
        assert blocked.status_code == 409
        assert not busy_invoked.wait(timeout=0.15)
    finally:
        trials.shutdown()
    assert trials.has_active() is False


# ---------------------------------------------------------------------------
# /api/write live signal_before / signal_after / signal_diff
# ---------------------------------------------------------------------------


def test_api_write_includes_signal_before_after_and_downgrade_diff(app, client, monkeypatch, lg_g4_raw, tmp_path):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(
        system,
        "override_status",
        lambda connector, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )
    monkeypatch.setattr(persist, "record_live_trial_witness", lambda *a, **kw: None)
    _set_polkit(monkeypatch, False)

    before_sig = _sample_reading(
        CONNECTOR,
        refresh_hz=144.0,
        bpc=10,
        pixel_format="RGB",
        hdr_active=True,
        vrr_active=True,
    )
    after_sig = _sample_reading(
        CONNECTOR,
        refresh_hz=60.0,
        bpc=8,
        pixel_format="YCbCr 4:2:0",
        hdr_active=False,
        vrr_active=False,
        summary="3840×2160 @ 60.00 Hz · 8-bit YCbCr 4:2:0 · VRR off · SDR · Link Good",
    )
    readings = iter([before_sig, after_sig])
    _patch_signal_api(monkeypatch, lambda connector, **kw: next(readings))

    snapshot = system.OverrideSnapshot(
        connector=CONNECTOR,
        original=lg_g4_raw,
        previous=None,
        backup_path=tmp_path / "write-backup.bin",
        applied=lg_g4_raw,
        activate=True,
    )

    @contextmanager
    def fake_write_trial(*args: Any, **kwargs: Any):
        yield snapshot, lambda: None

    monkeypatch.setattr(system, "write_trial", fake_write_trial)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)

    resp = client.post("/api/write", json={**proposed, "timeout_seconds": 30})
    assert resp.status_code == 200
    body = resp.get_json()
    try:
        assert body["state"] == "pending"
        assert body["signal_before"]["refresh_hz"] == 144.0
        assert body["signal_after"]["refresh_hz"] == 60.0
        assert body["signal_after"]["bpc"] == 8
        assert body["signal_diff"]["changed"] is True
        assert len(body["signal_diff"]["downgrades"]) >= 4
    finally:
        client.post("/api/trial", json={"trial_id": body["trial_id"], "decision": "undo"})


# ---------------------------------------------------------------------------
# Polkit delegation across /api/persist, /api/confirm, /api/unpersist, /api/write
# ---------------------------------------------------------------------------


def _deny_root(action: str) -> None:
    raise PermissionError("Administrator privileges required")


def _prepare_persist_mocks(monkeypatch, lg_g4_raw: bytes) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(system, "require_root", _deny_root)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: lg_g4_raw)
    monkeypatch.setattr(
        system,
        "override_status",
        lambda connector, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )
    monkeypatch.setattr(persist, "preflight_install", lambda connector, method: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *a, **kw: None)
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/etc/systemd/system/edid.service")])
    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda connector, **kw: {
            "installation_id": INSTALLATION_ID,
            "installed_method": "systemd",
            "pending_confirmation": True,
            "udev_oneshot": False,
        },
    )


@pytest.mark.parametrize("route", ["persist", "confirm", "unpersist", "write"])
def test_polkit_unavailable_preserves_needs_sudo_403(app, client, monkeypatch, lg_g4_raw, route):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, False)

    helper_calls: list[Any] = []
    _patch_polkit_helpers(
        monkeypatch,
        persist_fn=lambda *a, **kw: helper_calls.append(a),
        trial_cls=lambda *a, **kw: helper_calls.append(a),
    )

    if route in ("persist", "write"):
        payload = device_delivery(client, monkeypatch, lg_g4_raw)
    else:
        payload = {"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True}

    resp = client.post("/api/" + route, json=payload)
    assert resp.status_code == 403
    data = resp.get_json()
    assert data["needs_sudo"] is True
    assert not helper_calls


def test_polkit_delegation_persist_confirm_and_unpersist(app, client, monkeypatch, lg_g4_raw):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    calls: list[tuple[str, dict[str, Any]]] = []

    def fake_invoke(op: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        calls.append((op, payload))
        if op == "persist":
            return {
                "connector": CONNECTOR,
                "dry_run": False,
                "method": "systemd",
                "grace": True,
                "oneshot": False,
                "planned_paths": ["/etc/systemd/system/edid.service"],
                "recovery_entry": False,
                "boot_targets": [],
                "review_sha256": "b" * 64,
                "success": True,
                "path": "/etc/systemd/system/edid.service",
                "paths": ["/etc/systemd/system/edid.service"],
                "action": "configured",
                "rolled_back": False,
                "errors": [],
                "trigger_fired": False,
                "installation_id": INSTALLATION_ID,
                "activation": "enabled",
                "apply_verified": False,
                "backup_path": "/var/lib/edid-wizard/backup.bin",
                "pending_confirmation": True,
            }
        action = "confirmed" if op == "confirm" else "removed"
        return {
            "success": True,
            "connector": CONNECTOR,
            "method": "systemd",
            "installation_id": INSTALLATION_ID,
            "action": action,
        }

    _patch_polkit_helpers(monkeypatch, persist_fn=fake_invoke)

    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    p_resp = client.post("/api/persist", json=proposed)
    assert p_resp.status_code == 200
    assert p_resp.get_json()["installation_id"] == INSTALLATION_ID
    assert calls[-1][0] == "persist" and calls[-1][1]["connector"] == CONNECTOR

    c_resp = client.post(
        "/api/confirm",
        json={"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True},
    )
    assert c_resp.status_code == 200
    assert c_resp.get_json()["action"] == "confirmed"
    assert calls[-1][0] == "confirm" and calls[-1][1]["installation_id"] == INSTALLATION_ID

    u_resp = client.post(
        "/api/unpersist",
        json={"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True},
    )
    assert u_resp.status_code == 200
    assert u_resp.get_json()["action"] == "removed"
    assert calls[-1][0] == "unpersist" and calls[-1][1]["installation_id"] == INSTALLATION_ID


def test_polkit_delegation_write_trial_session(app, client, monkeypatch, lg_g4_raw, tmp_path):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    before_sig = _sample_reading(CONNECTOR, refresh_hz=144.0, bpc=10)
    after_sig = _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8)
    diff_sig = diff_signals(before_sig, after_sig)
    backup_path = str(tmp_path / "polkit-trial.bin")
    events: list[tuple[str, Any]] = []

    class _FakeTrialSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.closed = False

        def __enter__(self) -> _FakeTrialSession:
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            events.append(("start", (edits, timeout_seconds)))
            return {
                "snapshots": [
                    {
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "previous_sha256": None,
                        "backup_path": backup_path,
                        "metadata_sha256": "c" * 64,
                        "activate": True,
                    }
                ],
                "signals": {
                    CONNECTOR: {
                        "before": before_sig.to_dict(),
                        "after": after_sig.to_dict(),
                        "diff": diff_sig.to_dict(),
                    }
                },
            }

        def decide(self, decision: str) -> dict[str, Any]:
            events.append(("decide", decision))
            return {"state": "kept" if decision == "keep" else "reverted"}

        def close(self) -> None:
            self.closed = True

    _patch_polkit_helpers(monkeypatch, trial_cls=_FakeTrialSession)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)

    resp = client.post("/api/write", json={**proposed, "timeout_seconds": 25})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["state"] == "pending"
    assert body["backup_path"] == backup_path
    assert body["signal_before"]["refresh_hz"] == 144.0
    assert body["signal_after"]["refresh_hz"] == 60.0
    assert body["signal_diff"]["changed"] is True
    assert events[0][0] == "start" and events[0][1][1] == 25

    keep_resp = client.post("/api/trial", json={"trial_id": body["trial_id"], "decision": "keep"})
    assert keep_resp.status_code == 200
    assert keep_resp.get_json()["state"] == "kept"
    assert ("decide", "keep") in events


@pytest.mark.parametrize("route", ["persist", "confirm", "unpersist", "write"])
def test_polkit_cancelled_returns_403_polkit_cancelled_without_needs_sudo(app, client, monkeypatch, lg_g4_raw, route):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    def cancelled_persist(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise PolkitCancelledError("Authentication was cancelled. No changes were made.")

    class _CancelledTrialSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _CancelledTrialSession:
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            raise PolkitCancelledError("Authentication was cancelled. No changes were made.")

        def close(self) -> None:
            pass

    _patch_polkit_helpers(monkeypatch, persist_fn=cancelled_persist, trial_cls=_CancelledTrialSession)

    if route in ("persist", "write"):
        payload = device_delivery(client, monkeypatch, lg_g4_raw)
    else:
        payload = {"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True}

    resp = client.post("/api/" + route, json=payload)
    assert resp.status_code == 403
    data = resp.get_json()
    assert data["code"] == "polkit_cancelled"
    assert "needs_sudo" not in data
    assert app.extensions["edid_wizard_trials"].has_active() is False


# ---------------------------------------------------------------------------
# Step 4b adversarial regression tests (MEDIUM #5, #7, #8)
# ---------------------------------------------------------------------------


def test_privilege_or_polkit_checks_require_root_first_without_spawning_pkexec(app, client, monkeypatch, lg_g4_raw):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    root_checks: list[str] = []
    monkeypatch.setattr(system, "require_root", lambda action: root_checks.append(action))

    def forbidden_polkit(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("Polkit helper must not be invoked when system.require_root succeeds")

    _patch_polkit_helpers(monkeypatch, persist_fn=forbidden_polkit)
    confirmed_calls: list[tuple[str, bool, str | None]] = []
    monkeypatch.setattr(
        persist,
        "confirm_grace",
        lambda conn, *, confirm, expected_installation_id=None: (
            confirmed_calls.append((conn, confirm, expected_installation_id)) or True
        ),
    )

    with app.test_request_context():
        assert _http.privilege_or_polkit("confirm") is False
    assert root_checks == ["confirm"]

    resp = client.post(
        "/api/confirm",
        json={"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True},
    )
    assert resp.status_code == 200
    assert resp.get_json()["action"] == "confirmed"
    assert confirmed_calls == [(CONNECTOR, True, INSTALLATION_ID)]

    # When require_root raises PermissionError and Polkit is unavailable, needs_sudo=True is preserved.
    _set_polkit(monkeypatch, False)
    monkeypatch.setattr(system, "require_root", _deny_root)
    denied = client.post(
        "/api/confirm",
        json={"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True},
    )
    assert denied.status_code == 403
    assert denied.get_json()["needs_sudo"] is True


def test_polkit_cancelled_preserves_review_token_for_retry_and_leaves_no_phantom_trial(
    app, client, monkeypatch, lg_g4_raw, tmp_path,
):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    # 1. /api/persist cancel does NOT burn the review token; retrying the exact request succeeds.
    persist_attempts = {"count": 0}

    def persist_cancel_then_succeed(op: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        persist_attempts["count"] += 1
        if persist_attempts["count"] == 1:
            raise PolkitCancelledError("Authentication was cancelled. No changes were made.")
        return {
            "connector": CONNECTOR,
            "dry_run": False,
            "method": "systemd",
            "grace": True,
            "oneshot": False,
            "planned_paths": ["/etc/systemd/system/edid.service"],
            "recovery_entry": False,
            "boot_targets": [],
            "review_sha256": "b" * 64,
            "success": True,
            "path": "/etc/systemd/system/edid.service",
            "paths": ["/etc/systemd/system/edid.service"],
            "action": "configured",
            "rolled_back": False,
            "errors": [],
            "trigger_fired": False,
            "installation_id": INSTALLATION_ID,
            "activation": "enabled",
            "apply_verified": False,
            "backup_path": "/var/lib/edid-wizard/backup.bin",
            "pending_confirmation": True,
        }

    _patch_polkit_helpers(monkeypatch, persist_fn=persist_cancel_then_succeed)
    persist_payload = device_delivery(client, monkeypatch, lg_g4_raw)

    first_persist = client.post("/api/persist", json=persist_payload)
    assert first_persist.status_code == 403
    assert first_persist.get_json()["code"] == "polkit_cancelled"
    assert "needs_sudo" not in first_persist.get_json()

    retry_persist = client.post("/api/persist", json=persist_payload)
    assert retry_persist.status_code == 200
    assert retry_persist.get_json()["installation_id"] == INSTALLATION_ID
    assert persist_attempts["count"] == 2

    # 2. /api/write cancel leaves no phantom trial in /api/trials and does NOT burn the review token.
    write_attempts = {"count": 0}
    backup_path = str(tmp_path / "retry-trial.bin")

    class _CancelThenSucceedSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _CancelThenSucceedSession:
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            write_attempts["count"] += 1
            if write_attempts["count"] == 1:
                raise PolkitCancelledError("Authentication was cancelled. No changes were made.")
            return {
                "snapshots": [
                    {
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "previous_sha256": None,
                        "backup_path": backup_path,
                        "metadata_sha256": "d" * 64,
                        "activate": True,
                    }
                ],
                "signals": {},
            }

        def decide(self, decision: str) -> dict[str, Any]:
            return {"state": "kept" if decision == "keep" else "reverted"}

        def close(self) -> None:
            pass

    _patch_polkit_helpers(monkeypatch, trial_cls=_CancelThenSucceedSession)
    write_payload = device_delivery(client, monkeypatch, lg_g4_raw)

    first_write = client.post("/api/write", json={**write_payload, "timeout_seconds": 20})
    assert first_write.status_code == 403
    assert first_write.get_json()["code"] == "polkit_cancelled"
    assert "needs_sudo" not in first_write.get_json()
    assert client.get("/api/trials").get_json()["trials"] == []
    assert app.extensions["edid_wizard_trials"].has_active() is False

    retry_write = client.post("/api/write", json={**write_payload, "timeout_seconds": 20})
    assert retry_write.status_code == 200
    retry_body = retry_write.get_json()
    try:
        assert retry_body["state"] == "pending"
        assert retry_body["backup_path"] == backup_path
        assert write_attempts["count"] == 2
    finally:
        client.post("/api/trial", json={"trial_id": retry_body["trial_id"], "decision": "undo"})


def test_try_begin_shutdown_blocks_subsequent_writes_and_rejects_active_mutations(
    app, client, monkeypatch, lg_g4_raw, tmp_path,
):
    trials = app.extensions["edid_wizard_trials"]
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(
        system,
        "override_status",
        lambda connector, **kw: system.OverrideStatus(True, lg_g4_raw, None),
    )
    _set_polkit(monkeypatch, False)

    # Active reservation blocks try_begin_shutdown and POST /api/shutdown without setting _closing.
    invoked = threading.Event()
    app.config["EDID_WIZARD_SHUTDOWN"] = invoked.set
    with trials.reserve(CONNECTOR):
        assert trials.try_begin_shutdown() is False
        blocked = client.post("/api/shutdown", json={})
        assert blocked.status_code == 409
        assert blocked.get_json()["reason"] == "operation_busy"
        assert not invoked.wait(timeout=0.1)

    # Once idle, /api/shutdown atomically sets _closing=True so a subsequent /api/write returns 409.
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    stop_resp = client.post("/api/shutdown", json={})
    assert stop_resp.status_code == 200
    assert stop_resp.get_json()["shutting_down"] is True
    assert invoked.wait(timeout=2.0)

    after_write = client.post("/api/write", json={**proposed, "timeout_seconds": 15})
    assert after_write.status_code == 409
    assert after_write.get_json()["reason"] == "session_or_restart"
    assert "shutting down" in after_write.get_json()["error"].lower()


def test_unprivileged_dry_run_persist_group_and_recovery_delegate_to_live_helper(
    app, client, monkeypatch, lg_g4_raw, tmp_path,
):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    live_calls: list[tuple[str, dict[str, Any]]] = []
    backup_path = str(tmp_path / "polkit-kept.bin")
    group_plan_sha = "e" * 64

    def fake_live_helper(op: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        live_calls.append((op, payload))
        if op == "preflight_persist":
            return {
                "connector": CONNECTOR,
                "dry_run": True,
                "method": "systemd",
                "grace": True,
                "oneshot": False,
                "planned_paths": ["/etc/systemd/system/edid.service"],
                "recovery_entry": False,
                "boot_targets": [],
                "review_sha256": "f" * 64,
                "previous_installation_id": None,
            }
        if op == "preflight_group":
            return {
                "plan": group_plan_sha,
                "plan_sha256": group_plan_sha,
                "review_sha256": group_plan_sha,
                "displays": [
                    {"connector": CONNECTOR, "paths": ["/etc/systemd/system/a.service"]},
                    {"connector": "card0-DP-1", "paths": ["/etc/systemd/system/b.service"]},
                ],
            }
        assert op == "review_recovery"
        return {
            "plan": {
                "connector": CONNECTOR,
                "connected": True,
                "active": True,
                "edid_sha256": digest(lg_g4_raw),
                "override_sha256": digest(lg_g4_raw),
                "activation_issue": None,
                "action": "restore",
                "backup_path": backup_path,
                "metadata_sha256": "c" * 64,
                "restore_edid_sha256": digest(lg_g4_raw),
                "restore_override_sha256": None,
                "snapshot_ready": True,
                "verify_returned": False,
            },
            "status_endpoint": None,
        }

    _patch_polkit_helpers(monkeypatch, live_fn=fake_live_helper)

    # 1. /api/persist dry_run=True delegates to preflight_persist on PermissionError.
    def deny_candidate(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("root-only backup directory")

    monkeypatch.setattr(persist, "preflight_candidate", deny_candidate)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    p_dry = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert p_dry.status_code == 200
    assert p_dry.get_json()["review_sha256"] == "f" * 64
    assert live_calls[-1][0] == "preflight_persist" and live_calls[-1][1]["connector"] == CONNECTOR

    # 2. /api/persist-group dry_run=True delegates to preflight_group on PermissionError.
    def deny_group(*args: Any, **kwargs: Any) -> Any:
        raise PermissionError("root-only state directory")

    monkeypatch.setattr(persist, "preflight_group", deny_group)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda connector: lg_g4_raw)
    first_read = client.post("/api/read/" + CONNECTOR).get_json()
    second_read = client.post("/api/read/card0-DP-1").get_json()
    displays = [
        {
            "connector": CONNECTOR,
            "edid_hex": first_read["edid_hex"],
            "original_hex": first_read["edid_hex"],
            "origin": first_read["origin"],
            "review_token": first_read["review_token"],
        },
        {
            "connector": "card0-DP-1",
            "edid_hex": second_read["edid_hex"],
            "original_hex": second_read["edid_hex"],
            "origin": second_read["origin"],
            "review_token": second_read["review_token"],
        },
    ]
    g_dry = client.post("/api/persist-group", json={"displays": displays, "dry_run": True})
    assert g_dry.status_code == 200
    g_body = g_dry.get_json()
    assert len(g_body["review_sha256"]) == 64 and len(g_body["displays"]) == 2
    assert live_calls[-1][0] == "preflight_group"

    # 3. /api/trial/recovery dry_run=True delegates to review_recovery for an unprivileged Polkit trial.
    class _KeptPolkitTrialSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _KeptPolkitTrialSession:
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            return {
                "snapshots": [
                    {
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "previous_sha256": None,
                        "backup_path": backup_path,
                        "metadata_sha256": "c" * 64,
                        "activate": True,
                    }
                ],
                "signals": {},
            }

        def decide(self, decision: str) -> dict[str, Any]:
            return {"state": "kept" if decision == "keep" else "reverted"}

        def close(self) -> None:
            pass

    _patch_polkit_helpers(monkeypatch, live_fn=fake_live_helper, trial_cls=_KeptPolkitTrialSession)
    write_payload = device_delivery(client, monkeypatch, lg_g4_raw)
    started = client.post("/api/write", json={**write_payload, "timeout_seconds": 20})
    assert started.status_code == 200
    trial_id = started.get_json()["trial_id"]
    kept = client.post("/api/trial", json={"trial_id": trial_id, "decision": "keep"})
    assert kept.status_code == 200 and kept.get_json()["state"] == "kept"

    rec_dry = client.post(
        "/api/trial/recovery",
        json={"trial_id": trial_id, "connector": CONNECTOR, "action": "restore", "dry_run": True},
    )
    assert rec_dry.status_code == 200
    rec_body = rec_dry.get_json()
    assert rec_body["dry_run"] is True and len(rec_body["review_sha256"]) == 64
    assert live_calls[-1][0] == "review_recovery"
    assert live_calls[-1][1]["backup_path"] == backup_path


def test_cmd_gui_request_shutdown_callback_is_idempotent(monkeypatch):
    monkeypatch.delenv("EDID_WIZARD_NO_AUTH", raising=False)
    terminal = io.StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stderr", terminal)

    shutdown_calls: list[bool] = []
    shutdown_done = threading.Event()
    closed: list[bool] = []
    bound_app: list[Any] = []

    def fake_make_server(host: str, port: int, target_app: Any, *, threaded: bool, request_handler: Any) -> Any:
        bound_app.append(target_app)

        def shutdown() -> None:
            shutdown_calls.append(True)
            shutdown_done.set()

        def serve_forever() -> None:
            cb = target_app.config["EDID_WIZARD_SHUTDOWN"]
            cb()
            cb()
            assert shutdown_done.wait(timeout=2.0)

        return SimpleNamespace(
            server_port=5055,
            serve_forever=serve_forever,
            shutdown=shutdown,
            server_close=lambda: closed.append(True),
        )

    monkeypatch.setattr("werkzeug.serving.make_server", fake_make_server)
    rc = cli.cmd_gui(
        argparse.Namespace(port=0, no_browser=True, auth_token="a" * 32, insecure_no_auth=False),
    )
    assert rc == 0
    assert len(bound_app) == 1
    assert shutdown_done.is_set()
    assert shutdown_calls == [True]
    assert closed == [True]


@pytest.mark.parametrize("decision", ["keep", "undo"])
def test_trial_run_polkit_and_api_write_undo_paths(app, client, monkeypatch, lg_g4_raw, tmp_path, decision):
    _prepare_persist_mocks(monkeypatch, lg_g4_raw)
    _set_polkit(monkeypatch, True)

    before_sig = _sample_reading(CONNECTOR, refresh_hz=144.0, bpc=10)
    after_sig = _sample_reading(CONNECTOR, refresh_hz=60.0, bpc=8)
    diff_sig = diff_signals(before_sig, after_sig)
    backup_path = str(tmp_path / f"run-polkit-{decision}.bin")
    session_events: list[tuple[str, Any]] = []

    class _DirectPolkitSession:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.closed = False

        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            session_events.append(("start", (edits, timeout_seconds)))
            return {
                "snapshots": [
                    {
                        "connector": CONNECTOR,
                        "original_sha256": digest(lg_g4_raw),
                        "applied_sha256": digest(lg_g4_raw),
                        "previous_sha256": None,
                        "backup_path": backup_path,
                        "metadata_sha256": "e" * 64,
                        "activate": True,
                    }
                ],
                "signals": {
                    CONNECTOR: {
                        "before": before_sig.to_dict(),
                        "after": after_sig.to_dict(),
                        "diff": diff_sig.to_dict(),
                    }
                },
            }

        def decide(self, choice: str) -> dict[str, Any]:
            session_events.append(("decide", choice))
            return {"state": "kept" if choice == "keep" else "reverted"}

        def close(self) -> None:
            self.closed = True
            session_events.append(("close", None))

    _patch_polkit_helpers(monkeypatch, trial_cls=_DirectPolkitSession)

    # 1. Exercise Trial.run -> Trial._run_polkit directly for both keep and undo.
    edits = [system.DisplayEdit(CONNECTOR, lg_g4_raw, lg_g4_raw, b"")]
    trial = _trials.Trial("direct-owner", edits, 30, via_polkit=True)
    worker = threading.Thread(target=trial.run, args=(edits,), daemon=True)
    worker.start()
    pending, pending_code = trial.result(wait_start=True)
    assert pending_code == 200 and pending["state"] == "pending"
    assert pending["signal_before"]["refresh_hz"] == 144.0
    assert pending["signal_after"]["refresh_hz"] == 60.0
    assert pending["signal_diff"]["changed"] is True

    final, final_code = trial.result(decision)
    worker.join(timeout=5.0)
    assert not worker.is_alive()
    expected_state = "kept" if decision == "keep" else "reverted"
    assert final_code == 200 and final["state"] == expected_state
    assert ("decide", decision) in session_events
    assert ("close", None) in session_events

    # 2. Exercise Trial._run_polkit error cleanup branch when start() raises PolkitHelperError.
    closed_on_error: list[bool] = []

    class _FailingPolkitSession:
        def start(self, edits: list[dict[str, Any]], timeout_seconds: int) -> dict[str, Any]:
            raise PolkitHelperError("Lockdown active", status_code=403, code="kernel_lockdown")

        def close(self) -> None:
            closed_on_error.append(True)

    _patch_polkit_helpers(monkeypatch, trial_cls=_FailingPolkitSession)
    err_trial = _trials.Trial("direct-owner", edits, 30, via_polkit=True)
    err_trial.run(edits)
    err_res, err_code = err_trial.result()
    assert err_code == 403 and err_res["state"] == "failed" and err_res["code"] == "kernel_lockdown"
    assert closed_on_error == [True]

    # 3. Also verify end-to-end /api/write + /api/trial decision through Flask.
    _patch_polkit_helpers(monkeypatch, trial_cls=_DirectPolkitSession)
    proposed = device_delivery(client, monkeypatch, lg_g4_raw)
    started = client.post("/api/write", json={**proposed, "timeout_seconds": 20})
    assert started.status_code == 200 and started.get_json()["state"] == "pending"
    decided = client.post("/api/trial", json={"trial_id": started.get_json()["trial_id"], "decision": decision})
    assert decided.status_code == 200 and decided.get_json()["state"] == expected_state


# ---------------------------------------------------------------------------
# ClientLifecycle & /api/session/{heartbeat,leave} auto-shutdown
# ---------------------------------------------------------------------------


def _wait_event(event: threading.Event, timeout: float = 2.0) -> bool:
    return event.wait(timeout=timeout)


def test_session_heartbeat_and_leave_auth_csrf_and_validation(app, client):
    from edid_wizard.web._lifecycle import ClientLifecycle

    lc = ClientLifecycle(grace_seconds=5.0, heartbeat_interval_ms=500)
    app.config["EDID_WIZARD_AUTO_SHUTDOWN"] = lc

    caps = client.get("/api/capabilities").get_json()
    assert caps["auto_shutdown"] is True
    assert caps["heartbeat_interval_ms"] == 500

    # Unauthenticated requests rejected.
    unauth = local_client(app)
    assert unauth.post("/api/session/heartbeat", json={"client_id": "tab-123456"}).status_code == 401
    assert unauth.post("/api/session/leave", json={"client_id": "tab-123456"}).status_code == 401

    # Missing CSRF rejected.
    no_csrf = authenticated_client(app, csrf=False)
    assert no_csrf.post("/api/session/heartbeat", json={"client_id": "tab-123456"}).status_code == 403
    assert no_csrf.post("/api/session/leave", json={"client_id": "tab-123456"}).status_code == 403

    # Invalid client_id rejected.
    assert client.post("/api/session/heartbeat", json={"client_id": "bad"}).status_code == 400
    assert client.post("/api/session/leave", json={"client_id": "bad!id!123"}).status_code == 400

    # Valid JSON heartbeat registers tab.
    hb = client.post("/api/session/heartbeat", json={"client_id": "tab-alpha-01"})
    assert hb.status_code == 200 and hb.get_json() == {"active": True}
    assert lc.active_count() == 1

    # Multipart beacon with bad/missing CSRF rejected, extra field rejected, valid beacon accepted.
    csrf = no_csrf.get("/api/csrf-token").get_json()["csrf_token"]
    assert no_csrf.post(
        "/api/session/leave",
        data={"csrf_token": "wrong", "client_id": "tab-alpha-01"},
        content_type="multipart/form-data",
    ).status_code == 403
    assert no_csrf.post(
        "/api/session/leave",
        data={"csrf_token": csrf, "client_id": "tab-alpha-01", "extra": "nope"},
        content_type="multipart/form-data",
    ).status_code == 400
    beacon = no_csrf.post(
        "/api/session/leave",
        data={"csrf_token": csrf, "client_id": "tab-alpha-01"},
        content_type="multipart/form-data",
    )
    assert beacon.status_code == 200 and beacon.get_json() == {"left": True}
    assert lc.active_count() == 0

    # JSON leave fallback also works.
    assert client.post("/api/session/heartbeat", json={"client_id": "tab-beta-002"}).status_code == 200
    assert lc.active_count() == 1
    leave_json = client.post("/api/session/leave", json={"client_id": "tab-beta-002"})
    assert leave_json.status_code == 200 and leave_json.get_json() == {"left": True}
    assert lc.active_count() == 0


def test_lifecycle_single_tab_reload_and_multi_tab():
    from edid_wizard.web._lifecycle import ClientLifecycle
    from edid_wizard.web._trials import Trials

    # 1. Single tab leaves -> shuts down after grace_seconds.
    trials1 = Trials()
    stopped1 = threading.Event()
    lc1 = ClientLifecycle(grace_seconds=0.15, heartbeat_timeout=1.0, startup_timeout=2.0)
    lc1.start(trials1, stopped1.set)
    try:
        lc1.heartbeat("tab-single-01")
        lc1.leave("tab-single-01")
        assert not stopped1.is_set()
        assert _wait_event(stopped1, timeout=1.5)
    finally:
        lc1.stop()

    # 2. Reload flow: leave + touch_activity/heartbeat before grace prevents shutdown.
    now = [100.0]
    lc2 = ClientLifecycle(
        grace_seconds=0.5, heartbeat_timeout=2.0, startup_timeout=5.0, clock=lambda: now[0],
    )
    lc2.heartbeat("tab-reload-01")
    lc2.leave("tab-reload-01")
    now[0] = 100.4
    assert lc2.should_shutdown_at()[0] is False
    lc2.touch_activity()
    now[0] = 100.8
    assert lc2.should_shutdown_at()[0] is False
    lc2.heartbeat("tab-reload-02")
    now[0] = 101.5
    assert lc2.should_shutdown_at()[0] is False

    # 3. Multi-tab: closing one of two tabs stays alive; closing second shuts down.
    lc2.heartbeat("tab-reload-03")
    lc2.leave("tab-reload-02")
    now[0] = 102.5
    assert lc2.active_count() == 1
    assert lc2.should_shutdown_at()[0] is False
    lc2.leave("tab-reload-03")
    now[0] = 102.8
    assert lc2.should_shutdown_at()[0] is False
    now[0] = 103.1
    assert lc2.should_shutdown_at()[0] is True


def test_lifecycle_heartbeat_expiry_startup_timeout_and_active_trial_guard():
    from edid_wizard.web._lifecycle import ClientLifecycle
    from edid_wizard.web._trials import Trials

    # 1. Crashed/silent browser evicted after heartbeat_timeout.
    trials_exp = Trials()
    stopped_exp = threading.Event()
    lc_exp = ClientLifecycle(grace_seconds=0.05, heartbeat_timeout=0.25, startup_timeout=2.0)
    lc_exp.start(trials_exp, stopped_exp.set)
    try:
        lc_exp.heartbeat("tab-crash-01")
        assert _wait_event(stopped_exp, timeout=1.5)
    finally:
        lc_exp.stop()

    # 2. Never-connected server exits after startup_timeout.
    trials_start = Trials()
    stopped_start = threading.Event()
    lc_start = ClientLifecycle(grace_seconds=0.05, heartbeat_timeout=1.0, startup_timeout=0.15)
    lc_start.start(trials_start, stopped_start.set)
    try:
        assert _wait_event(stopped_start, timeout=1.5)
    finally:
        lc_start.stop()

    # 3. Active trial/mutation blocks auto-shutdown until released.
    trials_busy = Trials()
    stopped_busy = threading.Event()
    lc_busy = ClientLifecycle(
        grace_seconds=0.05, heartbeat_timeout=1.0, startup_timeout=2.0, busy_retry_seconds=0.05,
    )
    lc_busy.start(trials_busy, stopped_busy.set)
    try:
        with trials_busy.reserve(CONNECTOR):
            lc_busy.heartbeat("tab-busy-01")
            lc_busy.leave("tab-busy-01")
            time.sleep(0.25)
            assert not stopped_busy.is_set()
        assert _wait_event(stopped_busy, timeout=1.5)
    finally:
        lc_busy.stop()


@pytest.mark.parametrize("no_browser", [False, True])
def test_cmd_gui_wires_auto_shutdown_only_for_browser_launches(monkeypatch, no_browser):
    import webbrowser

    from edid_wizard.web._lifecycle import ClientLifecycle

    monkeypatch.delenv("EDID_WIZARD_NO_AUTH", raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(webbrowser, "open", lambda _url: True)
    terminal = io.StringIO()
    monkeypatch.setattr(terminal, "isatty", lambda: True)
    monkeypatch.setattr(sys, "stderr", terminal)

    observed: list[Any] = []

    def fake_make_server(host: str, port: int, target_app: Any, *, threaded: bool, request_handler: Any) -> Any:
        def serve_forever() -> None:
            observed.append(target_app.config.get("EDID_WIZARD_AUTO_SHUTDOWN"))

        return SimpleNamespace(
            server_port=5056,
            serve_forever=serve_forever,
            shutdown=lambda: None,
            server_close=lambda: None,
        )

    monkeypatch.setattr("werkzeug.serving.make_server", fake_make_server)
    rc = cli.cmd_gui(
        argparse.Namespace(port=0, no_browser=no_browser, auth_token="b" * 32, insecure_no_auth=False),
    )
    assert rc == 0
    assert len(observed) == 1
    if no_browser:
        assert observed[0] is None
    else:
        assert isinstance(observed[0], ClientLifecycle)
        assert observed[0]._stopped is True
