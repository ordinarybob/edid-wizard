"""HTTP fixtures that authenticate through the production handshake."""

from __future__ import annotations

from typing import Any

from flask import Flask
from flask.testing import FlaskClient
from pytest import MonkeyPatch

CONNECTOR = "card0-HDMI-A-1"
INSTALLATION_ID = "789abcde" * 4


def local_client(app: Flask) -> FlaskClient:
    app.config["SERVER_NAME"] = f"127.0.0.1:{app.config['EDID_WIZARD_PORT']}"
    return app.test_client()


def authenticated_client(app: Flask, *, csrf: bool = True) -> FlaskClient:
    client = local_client(app)
    nonce = client.get("/api/csrf-token").get_json()["csrf_token"]
    response = client.post("/api/login", json={"token": app.config["EDID_WIZARD_AUTH_TOKEN"]},
                           headers={"X-CSRF-Token": nonce})
    assert response.status_code == 200
    if csrf:
        client.environ_base["HTTP_X_CSRF_TOKEN"] = response.get_json()["csrf_token"]
    return client


def delivery(review: dict[str, Any], original: str | None = None) -> dict[str, Any]:
    return {
        "edid_hex": review["edid_hex"], "original_hex": original or review["edid_hex"],
        "origin": review["origin"], "review_token": review["review_token"],
    }


def device_delivery(client: FlaskClient, monkeypatch: MonkeyPatch, raw: bytes) -> dict[str, Any]:
    """Reproduce an authenticated read without any OS device access."""
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda connector: raw)
    monkeypatch.setattr("edid_wizard.system.read_edid_from_drm", lambda connector: raw)
    data = client.post("/api/read/" + CONNECTOR)
    assert data.status_code == 200
    return {**delivery(data.get_json()), "connector": CONNECTOR, "confirm": True}


def installation(monkeypatch: MonkeyPatch, method: str = "systemd", *, once: bool = False) -> dict[str, Any]:
    monkeypatch.setattr("edid_wizard.system.require_root", lambda action: None)
    monkeypatch.setattr("edid_wizard.persist.get_persistence_status", lambda connector, **kw: {
        "installation_id": INSTALLATION_ID, "installed_method": method,
        "pending_confirmation": True, "udev_oneshot": once,
    })
    return {"connector": CONNECTOR, "installation_id": INSTALLATION_ID, "confirm": True}
