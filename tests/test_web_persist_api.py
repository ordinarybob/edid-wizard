"""Exercise persistent install, preview and recovery through authenticated HTTP.

All system and device functions are replaced. No privileged path is touched.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("flask")

from edid_wizard import persist, system  # noqa: E402
from edid_wizard._errors import LockdownActiveError, NoSupportedBootloaderError  # noqa: E402
from edid_wizard.persist import cascade  # noqa: E402
from edid_wizard.web.app import create_app  # noqa: E402
from tests.web_helpers import (  # noqa: E402
    CONNECTOR,
    INSTALLATION_ID,
    authenticated_client,
    delivery,
    device_delivery,
    installation,
)


@pytest.fixture
def app():
    return create_app()


@pytest.fixture
def client(app):
    return authenticated_client(app)


@pytest.fixture
def proposed(client, monkeypatch, lg_g4_raw):
    return device_delivery(client, monkeypatch, lg_g4_raw)


@pytest.fixture(autouse=True)
def simulated(monkeypatch):
    calls = []

    def blocked(*args, **kw):
        pytest.fail("Unexpected system call")

    for name in (
        "auto_select_method", "install_firmware_edid", "install_systemd_override", "install_udev_override",
        "confirm_grace", "confirm_oneshot", "remove_firmware_edid", "remove_udev_override",
        "remove_systemd_override", "get_persistence_status", "preflight_install", "preflight_candidate",
        "preflight_group", "install_group",
    ):
        monkeypatch.setattr(persist, name, blocked)
    monkeypatch.setattr(system, "require_root", lambda action: calls.append(action))
    monkeypatch.setattr(system, "read_edid_from_drm", blocked)
    monkeypatch.setattr(system, "write_group_trial", blocked)
    monkeypatch.setattr(persist, "planned_paths", lambda connector, method, **kw: [Path(method)])
    return calls


@pytest.mark.parametrize("route", ["persist", "persist-status", "unpersist", "confirm"])
def test_csrf_schema_and_invalid_connector(app, client, route):
    url = "/api/" + route
    assert authenticated_client(app, csrf=False).post(url, json={}).status_code == 403
    for body in ([{"connector": CONNECTOR}], "unexpected", {}, {"connector": "../invalid"}):
        assert client.post(url, json=body).status_code == 400


@pytest.mark.parametrize("route", ["persist", "unpersist", "confirm"])
def test_explicit_consent_and_non_root_refusal(client, proposed, monkeypatch, route):
    url = "/api/" + route
    payload = proposed if route == "persist" else installation(monkeypatch)
    for flag in (False, "true", 1, None):
        assert client.post(url, json={**payload, "confirm": flag}).status_code == 400

    def denied(action):
        raise PermissionError("permission required")

    monkeypatch.setattr(system, "require_root", denied)
    response = client.post(url, json=payload)
    assert response.status_code == 403 and response.json["needs_sudo"] is True
    assert "Nothing was applied" in response.json["error"]


@pytest.mark.parametrize("overrides", [
    {"method": "shell"}, {"method": []}, {"connector": "../tmp"}, {"edid_hex": "zz"},
    {"oneshot": True, "grace": True}, {"method": "systemd", "oneshot": True},
    {"method": "firmware", "oneshot": True}, {"oneshot": "yes"}, {"grace": 1}, {"dry_run": "false"},
    {"dry_run": True, "confirm": True}, {"firmware_dir": "/tmp"}, {"apply_script_dir": "/tmp"},
    {"grace_state_dir": "/tmp"}, {"service_dir": "/tmp"}, {"connector": "card0-DP-2\n"},
    {"review_sha256": None}, {"review_sha256": "a" * 63}, {"review_sha256": "B" * 64},
    {"review_sha256": "a" * 64, "dry_run": True, "confirm": False},
    {"previous_installation_id": "invalid"}, {"previous_installation_id": []},
    {"previous_installation_id": None, "dry_run": True, "confirm": False},
])
def test_validate_before_privilege(client, proposed, simulated, overrides):
    response = client.post("/api/persist", json={**proposed, **overrides})
    assert response.status_code == 400 and not simulated


def test_group_requires_a_connector_read_for_every_review(client, proposed, simulated):
    # Identical EDID bytes from a file cannot stand in for a read of a second display.
    parsed = client.post("/api/parse", json={"edid_hex": proposed["original_hex"]})
    assert parsed.status_code == 200 and parsed.json["origin"]["connector"] is None
    live, offline = delivery(proposed), delivery(parsed.json)
    displays = [{**live, "connector": CONNECTOR}, {**offline, "connector": "card0-DP-1"}]
    for route, option in (("write-group", "confirm"), ("persist-group", "dry_run")):
        result = client.post("/api/" + route, json={"displays": displays, option: True})
        assert result.status_code == 409 and "Read this connector" in result.json["error"]
    assert not simulated and not client.get("/api/trials").json["trials"]
    for review in (live, offline):
        assert client.post("/api/export", json=review).data == bytes.fromhex(proposed["edid_hex"])


def test_auto_install_without_any_backend_keeps_the_review(client, proposed, monkeypatch, simulated):
    # Exercise real selection with neither live service available and no bootloader.
    probes = []

    def unavailable(command):
        probes.append(command[0])
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(persist, "preflight_install", cascade.preflight_install)
    monkeypatch.setattr(persist, "auto_select_method", cascade.auto_select_method)
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda path: True)
    monkeypatch.setattr(persist, "_run", unavailable)
    monkeypatch.setattr(cascade, "_BOOTLOADER_BACKEND_CASCADE", ())
    # A failed confirmation must leave the same ticket valid for another preview.
    for flags in ({}, {"dry_run": True, "confirm": False}):
        probes.clear()
        result = client.post("/api/persist", json={**proposed, **flags})
        assert result.status_code == 409 and result.json["code"] == "unsupported_backend"
        assert "No supported bootloader manager" in result.json["error"]
        assert set(probes) == {"udevadm", "systemctl"}
    assert simulated == ["persist"]


@pytest.mark.parametrize("drift", ["target", "recovery", "files", "replacement", "method"])
def test_reviewed_installation_refuses_a_changed_plan_before_consuming_review(client, proposed, monkeypatch, drift):
    targets = [(Path("/boot/initial.img"), "6.1")]
    loader = object()
    image = SimpleNamespace(target_image_releases=lambda: tuple(targets))
    resolved = ["firmware", loader, image, True]
    plans = [Path("initial")]
    installs = []

    def install(*args, **options):
        installs.append(options)
        return persist.InstallResult(
            True, plans[0], "configured", method="firmware", installation_id=INSTALLATION_ID,
            activation="image_verified", backup_path=Path("recovery.bin"),
        )

    monkeypatch.setattr(persist, "preflight_candidate", lambda *a, **kw: None)
    monkeypatch.setattr(persist, "preflight_install", lambda *a: tuple(resolved))
    monkeypatch.setattr(persist, "planned_paths", lambda *a, **kw: list(plans))
    monkeypatch.setattr(persist, "install_firmware_edid", install)
    preview = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert preview.status_code == 200 and not installs
    assert preview.json["boot_targets"] == ["Rebuild /boot/initial.img for Linux 6.1"]
    command = {**proposed, "review_sha256": preview.json["review_sha256"]}
    changed = command.copy()
    if drift == "target":
        targets[0] = (Path("/boot/new.img"), "6.1")
    elif drift == "recovery":
        resolved[-1] = False
    elif drift == "files":
        plans.append(Path("second"))
    elif drift == "replacement":
        changed["previous_installation_id"] = "c7" * 16
    else:
        resolved[:] = ["systemd", None, None, False]
    failure = client.post("/api/persist", json=changed)
    assert failure.status_code == 409 and "installation plan changed" in failure.json["error"]
    assert not installs
    targets[0] = (Path("/boot/initial.img"), "6.1")
    plans[:] = [Path("initial")]
    resolved[:] = ["firmware", loader, image, True]
    assert client.post("/api/persist", json=command).status_code == 200
    assert len(installs) == 1 and installs[0]["review_sha256"] == command["review_sha256"]


@pytest.mark.parametrize("method", ["firmware", "systemd", "udev"])
def test_preview_and_install_with_actual_preflight(client, monkeypatch, proposed, simulated, method):
    loader, image = (object(), object()) if method == "firmware" else (None, None)
    probes, installs, plans = [], [], []
    once, grace = method == "udev", method != "udev"
    activation = {"firmware": "image_verified", "systemd": "enabled", "udev": "applied"}[method]
    previous = None if once else "b7" * 16
    checks = []

    def candidate(connector, data, resolved, **kwargs):
        checks.append((connector, data, resolved, kwargs))
        return previous

    def preflight(connector, requested):
        probes.append((connector, requested))
        return method, loader, image, method == "firmware"

    def planned(connector, resolved, **kwargs):
        plans.append((connector, resolved, kwargs))
        return [Path("first"), Path("second")]

    def install(connector, data, **kwargs):
        installs.append((connector, data, kwargs))
        return persist.InstallResult(
            True, Path("first"), "configured", method=method,
            installation_id=INSTALLATION_ID, activation=activation,
            backup_path=Path("recovery.bin"), apply_verified=once,
        )

    monkeypatch.setattr(persist, "preflight_install", preflight)
    monkeypatch.setattr(persist, "preflight_candidate", candidate)
    monkeypatch.setattr(persist, "planned_paths", planned)
    backend = "install_firmware_edid" if method == "firmware" else "install_" + method + "_override"
    monkeypatch.setattr(persist, backend, install)
    options = {"method": "auto", "grace": grace, "oneshot": once}
    preview = client.post("/api/persist", json={**proposed, **options, "dry_run": True, "confirm": False})
    assert preview.status_code == 200 and preview.json["dry_run"] is True
    assert preview.json["method"] == method and preview.json["planned_paths"] == ["first", "second"]
    assert plans == [(CONNECTOR, method, {"grace": grace, "oneshot": once})]
    assert probes == [(CONNECTOR, "auto")] and not installs and not simulated
    assert preview.json["previous_installation_id"] == previous
    assert checks == [(CONNECTOR, bytes.fromhex(proposed["edid_hex"]), method, {
        "grace": grace, "oneshot": once, "bootloader": loader, "initramfs": image,
        "expected_original": bytes.fromhex(proposed["original_hex"]),
    })]
    payload = {**proposed, **options, "method": method, "previous_installation_id": previous}
    applied = client.post("/api/persist", json=payload)
    assert applied.status_code == 200 and applied.json["pending_confirmation"] is True
    assert applied.json["activation"] == activation and applied.json["apply_verified"] is once
    assert applied.json["installation_id"] == INSTALLATION_ID
    assert applied.json["backup_path"] == "recovery.bin" and applied.json["method"] == method
    assert probes[-1] == (CONNECTOR, method) and simulated == ["persist"]
    expected = {"confirm": True, "install_grace": grace, "expected_original": bytes.fromhex(proposed["original_hex"])}
    expected["expected_previous_installation_id"] = previous or ""
    if method == "firmware":
        expected.update(bootloader=loader, initramfs=image, review_sha256=None)
    if once:
        expected["oneshot"] = True
    assert installs == [(CONNECTOR, bytes.fromhex(proposed["edid_hex"]), expected)]
    assert client.post("/api/persist", json=payload).status_code == 409 and len(installs) == 1


def test_preview_checks_data_and_current_display(client, monkeypatch, proposed):
    body = {**proposed, "dry_run": True, "confirm": False}
    assert client.post("/api/persist", json={**body, "edid_hex": "zz"}).status_code == 400
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: b"different")
    assert client.post("/api/persist", json=body).status_code == 409


def test_preview_reports_inaccessible_backup_without_assuming_ownership(client, monkeypatch, proposed, simulated):
    def deny(*args, **kw):
        raise PermissionError("private contents")

    monkeypatch.setattr(persist, "preflight_install", lambda *args: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", deny)
    response = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert response.status_code == 403 and "administrator" in response.json["error"]
    assert "private contents" not in response.json["error"] and not simulated


@pytest.mark.parametrize(("error", "status", "code"), [
    (LockdownActiveError("kernel lockdown"), 403, "kernel_lockdown"),
    (NoSupportedBootloaderError("unsupported bootloader"), 409, "unsupported_backend"),
    (ValueError("unsupported target"), 400, "invalid_request"),
])
def test_preflight_failures_stop_install(client, monkeypatch, proposed, error, status, code):
    def refuse(*args):
        raise error

    monkeypatch.setattr(persist, "preflight_install", refuse)
    for flags in ({"dry_run": True, "confirm": False}, {}):
        result = client.post("/api/persist", json={**proposed, **flags})
        assert result.status_code == status and result.json["code"] == code
        assert "needs_sudo" not in result.json


def test_late_permission_error_is_not_a_clean_privilege_refusal(client, monkeypatch, proposed):
    def fail(*args, **kw):
        raise PermissionError("post-operation")

    monkeypatch.setattr(persist, "preflight_install", lambda *args: ("udev", None, None, False))
    monkeypatch.setattr(persist, "install_udev_override", fail)
    result = client.post("/api/persist", json=proposed)
    assert result.status_code == 403 and "needs_sudo" not in result.json
    assert "Nothing was applied" not in result.json["error"]
    assert client.post("/api/persist", json=proposed).status_code == 409


def test_status_has_recovery_owner_and_optional_comparison(app, monkeypatch, client, proposed):
    loaded = []

    def current(connector, *, loaded_hex=None):
        loaded.append(loaded_hex)
        return {
            "installation_id": INSTALLATION_ID, "installed_method": "systemd", "activation": "configured",
            "pending_confirmation": True, "apply_verified": False, "backup_path": "/mock/backup", "issues": [],
        }

    monkeypatch.setattr(persist, "get_persistence_status", current)
    route = "/api/persist-status"
    result = authenticated_client(app, csrf=False).get(route, query_string={"connector": CONNECTOR})
    assert result.status_code == 200 and result.json["connector"] == CONNECTOR
    assert result.json["installation_id"] == INSTALLATION_ID and result.json["pending_confirmation"]
    assert client.post(route, json={"connector": CONNECTOR, "loaded_hex": proposed["edid_hex"]}).status_code == 200
    assert loaded == [None, proposed["edid_hex"]]
    assert client.get(route).status_code == 400
    assert client.get(route + "?connector=bad").status_code == 400
    assert client.get(route, query_string={"connector": [CONNECTOR, CONNECTOR]}).status_code == 400


@pytest.mark.parametrize(("method", "once", "route", "backend"), [
    ("firmware", False, "unpersist", "remove_firmware_edid"),
    ("systemd", False, "unpersist", "remove_systemd_override"),
    ("udev", True, "unpersist", "remove_udev_override"),
    ("udev", True, "confirm", "confirm_oneshot"),
    ("udev", False, "confirm", "confirm_grace"),
    ("systemd", False, "confirm", "confirm_grace"),
    ("firmware", False, "confirm", "confirm_grace"),
])
def test_recovery_uses_recorded_method_and_expected_identity(client, monkeypatch, route, method, once, backend):
    data = installation(monkeypatch, method, once=once)
    calls = []

    def change(connector, *, confirm, expected_installation_id):
        calls.append((connector, confirm, expected_installation_id))
        return True

    monkeypatch.setattr(persist, backend, change)
    url = "/api/" + route
    assert client.post(url, json={**data, "method": "auto"}).status_code == 400
    assert client.post(url, json={**data, "installation_id": "malformed"}).status_code == 400
    assert client.post(url, json={**data, "installation_id": "f" * 32}).status_code == 409
    assert not calls
    response = client.post(url, json=data)
    assert response.status_code == 200 and response.json["method"] == method
    assert response.json["installation_id"] == INSTALLATION_ID and response.json["success"] is True
    assert calls == [(CONNECTOR, True, INSTALLATION_ID)]


def test_no_confirm_without_pending_installation(client, monkeypatch):
    data = installation(monkeypatch, "udev")
    monkeypatch.setattr(persist, "get_persistence_status", lambda connector: {
        "installation_id": INSTALLATION_ID, "installed_method": "udev", "pending_confirmation": False,
    })
    assert client.post("/api/confirm", json=data).status_code == 409
