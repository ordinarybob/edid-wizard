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
        assert result.json["reason"] == "connector_mismatch"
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
    assert failure.json["reason"] == "plan_changed"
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
    assert authenticated_client(app, csrf=False).get(route, query_string={"connector": CONNECTOR}).status_code in (
        400,
        405,
    )
    direct_post = client.post(route, json={"connector": CONNECTOR})
    assert direct_post.status_code == 200 and direct_post.json["connector"] == CONNECTOR
    assert direct_post.json["installation_id"] == INSTALLATION_ID and direct_post.json["pending_confirmation"]
    assert client.post(route, json={"connector": CONNECTOR, "loaded_hex": proposed["edid_hex"]}).status_code == 200
    assert loaded == [None, proposed["edid_hex"]]
    assert client.get(route).status_code in (400, 405)
    assert client.get(route + "?connector=bad").status_code in (400, 405)
    assert client.get(route, query_string={"connector": [CONNECTOR, CONNECTOR]}).status_code in (400, 405)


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


def _enable_unprivileged_polkit(monkeypatch, *, available: bool = True, reason: str = "ready") -> None:
    import os

    from edid_wizard import _polkit
    from edid_wizard._polkit_contract import PolkitStatus

    status = PolkitStatus(available=available, reason=reason)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: available)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: status)
    monkeypatch.setattr(system, "require_root", lambda action: (_ for _ in ()).throw(PermissionError("root needed")))


def test_persist_status_elevate_opt_in_and_installations_verify(client, monkeypatch, proposed):
    from edid_wizard import _polkit

    _enable_unprivileged_polkit(monkeypatch, available=True)
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda connector, *, loaded_hex=None: {"state_label": "access_limited", "issues": []},
    )
    monkeypatch.setattr(
        _polkit,
        "invoke_persist_status_helper",
        lambda connector, *, loaded_hex=None, include_pre_install=False: (
            calls.append(("status", (connector, loaded_hex, include_pre_install)))
            or {"connector": connector, "state_label": "active", "apply_verified": True, "issues": []}
        ),
        raising=False,
    )

    passive_get = client.get("/api/persist-status", query_string={"connector": CONNECTOR})
    assert passive_get.status_code in (400, 405)
    passive_post = client.post("/api/persist-status", json={"connector": CONNECTOR, "elevate": False})
    assert passive_post.status_code == 200 and passive_post.json["state_label"] == "access_limited"
    assert not calls

    elevated = client.post(
        "/api/persist-status",
        json={"connector": CONNECTOR, "loaded_hex": proposed["edid_hex"], "elevate": True},
    )
    assert elevated.status_code == 200 and elevated.json["state_label"] == "active"
    assert elevated.json["connector"] == CONNECTOR
    assert calls == [("status", (CONNECTOR, proposed["edid_hex"], False))]

    monkeypatch.setattr(persist, "list_installations", lambda: (_ for _ in ()).throw(PermissionError("0600 journal")))
    passive_list = client.get("/api/installations")
    assert passive_list.status_code == 403 and passive_list.json["needs_sudo"] is True
    assert "sudo " in passive_list.json["error"] and "persist-status" in passive_list.json["error"]

    monkeypatch.setattr(
        _polkit,
        "invoke_list_installations_helper",
        lambda: calls.append(("list", None)) or {"connectors": [CONNECTOR]},
        raising=False,
    )
    verified = client.post("/api/installations/verify", json={})
    assert verified.status_code == 200 and verified.json == {"connectors": [CONNECTOR]}
    assert calls[-1] == ("list", None)


def test_persist_validate_delivery_permission_error_elevates_cleanly(client, monkeypatch, proposed):
    from edid_wizard import _polkit
    from edid_wizard._errors import PersistError
    from edid_wizard.web import _persistence

    _enable_unprivileged_polkit(monkeypatch, available=True)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: bytes.fromhex(proposed["original_hex"]))

    def wrapped_deny(*args):
        raise PersistError("backup locked") from PermissionError("denied")

    monkeypatch.setattr(_persistence, "validate_delivery", wrapped_deny)
    live_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        _polkit,
        "invoke_live_recovery_helper",
        lambda op, payload, **kw: (
            live_calls.append((op, payload))
            or {"connector": CONNECTOR, "dry_run": True, "review_sha256": "a" * 64}
        ),
    )
    dry = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert dry.status_code == 200 and live_calls[-1][0] == "preflight_persist"

    monkeypatch.setattr(
        _polkit,
        "invoke_validate_delivery_helper",
        lambda connector, active_hex, candidate_hex: {"replacement_id": INSTALLATION_ID},
        raising=False,
    )
    persist_calls: list[tuple[str, dict[str, object]]] = []
    monkeypatch.setattr(
        _polkit,
        "invoke_persist_helper",
        lambda op, payload, **kw: persist_calls.append((op, payload)) or {"success": True, "action": "configured"},
    )
    mismatch = client.post("/api/persist", json={**proposed, "previous_installation_id": "1" * 32})
    assert mismatch.status_code == 409 and not persist_calls
    ok = client.post("/api/persist", json={**proposed, "previous_installation_id": INSTALLATION_ID})
    assert ok.status_code == 200 and persist_calls[-1][0] == "persist"


def test_persist_group_confirm_avoids_duplicate_preflight_and_unpersist_group_elevates(client, monkeypatch, lg_g4_raw):
    from edid_wizard import _polkit
    from edid_wizard._errors import PersistError

    _enable_unprivileged_polkit(monkeypatch, available=True)
    monkeypatch.setattr("edid_wizard.web.app.read_edid_from_drm", lambda connector: lg_g4_raw)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: lg_g4_raw)
    first = client.post("/api/read/" + CONNECTOR).json
    second = client.post("/api/read/card0-DP-1").json
    displays = [
        {**delivery(first), "connector": CONNECTOR},
        {**delivery(second), "connector": "card0-DP-1"},
    ]
    live_ops: list[str] = []
    persist_ops: list[str] = []
    plan_sha = "b" * 64

    def wrapped_deny(*args, **kw):
        raise PersistError("0600 backup") from PermissionError("denied")

    monkeypatch.setattr(persist, "preflight_group", wrapped_deny)
    monkeypatch.setattr(
        _polkit,
        "invoke_live_recovery_helper",
        lambda op, payload, **kw: live_ops.append(op) or {"plan_sha256": plan_sha, "displays": []},
    )
    monkeypatch.setattr(
        _polkit,
        "invoke_persist_helper",
        lambda op, payload, **kw: persist_ops.append(op) or {"success": True},
    )

    dry = client.post("/api/persist-group", json={"displays": displays, "dry_run": True})
    assert dry.status_code == 200 and live_ops == ["preflight_group"]
    confirm = client.post(
        "/api/persist-group",
        json={"displays": displays, "confirm": True, "review_sha256": dry.json["review_sha256"]},
    )
    assert confirm.status_code == 200
    assert live_ops == ["preflight_group"]
    assert persist_ops == ["persist_group"]

    installations = [
        {"connector": CONNECTOR, "installation_id": "1" * 32},
        {"connector": "card0-DP-1", "installation_id": "2" * 32},
    ]
    removal_calls: list[object] = []
    monkeypatch.setattr(persist, "preflight_removal", wrapped_deny)
    monkeypatch.setattr(
        _polkit,
        "invoke_preflight_removal_helper",
        lambda removals: removal_calls.append(removals) or {"plan_sha256": "c" * 64},
        raising=False,
    )
    r_dry = client.post("/api/unpersist-group", json={"installations": installations, "dry_run": True})
    assert r_dry.status_code == 200 and len(removal_calls) == 1
    r_ok = client.post(
        "/api/unpersist-group",
        json={"installations": installations, "confirm": True, "review_sha256": r_dry.json["review_sha256"]},
    )
    assert r_ok.status_code == 200
    assert len(removal_calls) == 1
    assert persist_ops[-1] == "unpersist_group"


def test_unlaunched_polkit_preserves_tickets_and_timeout_consumes(client, monkeypatch, proposed):
    from edid_wizard import _polkit
    from edid_wizard._polkit_contract import PolkitHelperError

    _enable_unprivileged_polkit(monkeypatch, available=True, reason="pkexec_missing")
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: bytes.fromhex(proposed["original_hex"]))

    attempts = {"n": 0}

    def raise_unlaunched(op, payload, **kw):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise PolkitHelperError("pkexec missing", status_code=503, code="polkit_not_launched")
        if attempts["n"] == 2:
            raise PolkitHelperError(
                "Popen failed", status_code=503, code="polkit_unavailable", payload={"launched": False},
            )
        raise PolkitHelperError("Timed out", status_code=504, code="polkit_timeout")

    monkeypatch.setattr(_polkit, "invoke_persist_helper", raise_unlaunched)
    first = client.post("/api/persist", json=proposed)
    assert first.status_code == 503 and first.json["needs_sudo"] is True
    assert first.json["polkit_reason"] == "pkexec_missing"
    second = client.post("/api/persist", json=proposed)
    assert second.status_code == 503 and second.json["needs_sudo"] is True
    third = client.post("/api/persist", json=proposed)
    assert third.status_code == 504 and "needs_sudo" not in third.json
    fourth = client.post("/api/persist", json=proposed)
    assert fourth.status_code == 409


def test_http_failure_preserves_actionable_diagnostics_and_direct_install_errors(client, monkeypatch, proposed):
    import errno

    from edid_wizard._errors import BootloaderInvocationError, InitramfsRegenerateError
    from edid_wizard.web import _http

    status_ref, data_ref = _http.failure(
        BootloaderInvocationError("SteamOS immutable root refuses firmware persistence.")
    )
    assert status_ref == 409 and data_ref["code"] == "unsupported_backend"
    assert data_ref["stage"] == "bootloader" and data_ref["hint"]
    assert "SteamOS immutable" in data_ref["error"]

    status_boot, data_boot = _http.failure(
        BootloaderInvocationError("grub2-mkconfig: exit 12: grub2-mkconfig -o /boot/grub.cfg\nraw stderr")
    )
    assert status_boot == 500 and data_boot["code"] == "bootloader_error"
    assert data_boot["stage"] == "bootloader" and data_boot["hint"]
    assert data_boot["exit_code"] == 12 and "raw stderr" not in data_boot["error"]

    status_init, data_init = _http.failure(InitramfsRegenerateError("Multiple mkinitcpio presets found."))
    assert status_init == 409 and "mkinitcpio" in data_init["error"]
    assert data_init["stage"] == "initramfs" and data_init["hint"]

    status_os, data_os = _http.failure(OSError(errno.ENOSPC, "No space left on device"))
    assert status_os == 500 and data_os["errno"] == "ENOSPC" and "ENOSPC" in data_os["error"]

    status_link, data_link = _http.failure(OSError("DRM link_status=Bad after activation"))
    assert status_link == 500 and "link_status=Bad" in data_link["error"]

    status_priv, data_priv = _http.failure(BootloaderInvocationError("private-message"))
    assert status_priv == 500 and "private-message" not in data_priv["error"]

    monkeypatch.setattr(persist, "preflight_install", lambda *a: ("systemd", None, None, False))
    monkeypatch.setattr(
        persist,
        "install_systemd_override",
        lambda *a, **kw: persist.InstallResult(
            False, Path("/etc/edid.service"), "configured", errors=["dracut failed"],
        ),
    )
    failed = client.post("/api/persist", json={**proposed, "method": "systemd"})
    assert failed.status_code == 500 and "dracut failed" in failed.json["error"]


def test_persist_api_read_only_permission_errors_and_reset_all(client, monkeypatch, proposed):
    import os

    from edid_wizard import _polkit
    from edid_wizard._errors import ConfirmGateError, PersistError
    from edid_wizard._polkit_contract import PolkitStatus
    from edid_wizard.persist.reset import ResetEntry, ResetReport

    _enable_unprivileged_polkit(monkeypatch, available=False, reason="policy_missing")
    monkeypatch.setattr(
        persist,
        "list_installations",
        lambda: (_ for _ in ()).throw(PersistError("state dir damaged")),
    )
    damaged = client.get("/api/installations")
    assert damaged.status_code == 409 and "state dir damaged" in damaged.json["error"]
    assert damaged.json["reason"] == "installation_changed"

    monkeypatch.setattr(
        persist,
        "get_persistence_status",
        lambda connector, **kw: (_ for _ in ()).throw(PermissionError("0600 record")),
    )
    ps_get = client.get("/api/persist-status", query_string={"connector": CONNECTOR})
    assert ps_get.status_code in (400, 405)
    ps = client.post("/api/persist-status", json={"connector": CONNECTOR})
    assert ps.status_code == 403 and ps.json["needs_sudo"] is True
    assert ps.json["polkit_reason"] == "policy_missing" and ps.json["polkit_detail"]
    assert f"persist-status {CONNECTOR}" in ps.json["command"]
    assert "do not trigger a desktop Polkit prompt" in ps.json["hint"]

    # Non-root without Polkit: /api/reset-all dry_run returns 403 with needs_sudo and sudo reset-all command.
    ra_denied = client.post("/api/reset-all", json={"dry_run": True})
    assert ra_denied.status_code == 403 and ra_denied.json["needs_sudo"] is True
    assert "reset-all --dry-run" in ra_denied.json["command"]
    assert ra_denied.json["polkit_reason"] == "policy_missing"

    # Non-root with Polkit: /api/reset-all delegates to preflight and reset helpers.
    monkeypatch.setattr(_polkit, "is_polkit_available", lambda **kw: True)
    monkeypatch.setattr(_polkit, "polkit_status", lambda **kw: PolkitStatus(available=True, reason="ready"))
    digest_val = "d" * 64
    calls: list[tuple[str, object]] = []
    monkeypatch.setattr(
        _polkit,
        "invoke_preflight_reset_all_helper",
        lambda: calls.append(("preflight", None)) or {
            "ok": True, "review_sha256": digest_val, "installations": [], "issue": "",
        },
        raising=False,
    )
    monkeypatch.setattr(
        _polkit,
        "invoke_reset_all_helper",
        lambda sha: calls.append(("reset", sha)) or {
            "ok": True, "review_sha256": sha, "installations": [], "issue": "", "removed": 0,
        },
        raising=False,
    )
    ra_dry = client.post("/api/reset-all", json={"dry_run": True})
    assert ra_dry.status_code == 200 and ra_dry.json["review_sha256"] == digest_val
    ra_ok = client.post("/api/reset-all", json={"confirm": True, "review_sha256": digest_val})
    assert ra_ok.status_code == 200 and ra_ok.json["dry_run"] is False
    assert calls == [("preflight", None), ("reset", digest_val)]

    # Root direct path + ConfirmGateError stays 409 confirmation_refused.
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    sample = ResetReport(
        installations=(ResetEntry(CONNECTOR, "reviewed", "systemd", INSTALLATION_ID, "ordinary"),),
        review_sha256=digest_val,
    )
    monkeypatch.setattr(persist, "preflight_reset_all", lambda: sample)
    root_dry = client.post("/api/reset-all", json={"dry_run": True})
    assert root_dry.status_code == 200 and root_dry.json["ok"] is True
    assert root_dry.json["installations"][0]["connector"] == CONNECTOR
    monkeypatch.setattr(
        persist,
        "reset_all",
        lambda **kw: (_ for _ in ()).throw(ConfirmGateError("Installations changed")),
    )
    stale = client.post("/api/reset-all", json={"confirm": True, "review_sha256": digest_val})
    assert stale.status_code == 409 and stale.json["code"] == "confirmation_refused"


def test_permanent_persist_safety_gui_messages_and_empty_edid(client, monkeypatch, proposed):
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: bytes.fromhex(proposed["original_hex"]))
    monkeypatch.setattr(persist, "preflight_install", lambda *a: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", lambda *a, **kw: None)
    monkeypatch.setattr(persist, "has_live_trial_witness", lambda *a, **kw: True)
    monkeypatch.setattr(system, "is_single_active_display", lambda conn: True)

    preview = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert preview.status_code == 200
    assert preview.json["live_trial_verified"] is True
    assert preview.json["single_display"] is True

    def refuse_untested(*a, **kw):
        raise ValueError("Refusing permanent persistence without a confirmed live display trial on this boot.")

    monkeypatch.setattr(persist, "require_permanent_persist_safety", refuse_untested)
    untested = client.post("/api/persist", json={**proposed, "grace": False, "oneshot": False})
    assert untested.status_code == 400 and untested.json["code"] == "untested_permanent_refused"
    assert "Apply on next boot and ask me to confirm (recommended)" in untested.json["error"]
    assert "--allow-untested" not in untested.json["error"]

    def refuse_single(*a, **kw):
        raise ValueError("Refusing untested permanent boot persistence; pass --allow-single-display-unsupervised.")

    monkeypatch.setattr(persist, "require_permanent_persist_safety", refuse_single)
    single = client.post(
        "/api/persist",
        json={**proposed, "grace": False, "oneshot": False, "allow_untested": True},
    )
    assert single.status_code == 400 and single.json["code"] == "single_display_unsupervised_refused"
    assert "--allow-single-display-unsupervised" not in single.json["error"]

    monkeypatch.setattr(
        system,
        "read_edid_from_drm",
        lambda conn: (_ for _ in ()).throw(system._EmptyEdid(f"EDID file is empty for connector: {conn}")),
    )
    monkeypatch.setattr(system, "connector_connected", lambda conn: False)
    empty = client.post("/api/persist", json={**proposed, "dry_run": True, "confirm": False})
    assert empty.status_code == 400 and "No display is currently detected" in empty.json["error"]


def test_web_persist_refuses_unflagged_udev_without_systemd(tmp_path, monkeypatch):
    from functools import partial

    from edid_wizard.persist._paths import Paths
    from tests.persist_lab import DISPLAY, PORT, Lab

    lab = Lab(tmp_path, monkeypatch)
    local_paths = partial(Paths, **vars(lab.roots))
    monkeypatch.setattr("edid_wizard.persist._paths.Paths", local_paths)
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda _c: DISPLAY)
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr(system, "require_root", lambda _op: None)
    monkeypatch.setattr(persist, "preflight_install", lambda *a, **kw: ("udev", None, None, False))
    monkeypatch.setattr(persist, "preflight_candidate", partial(cascade.preflight_candidate, roots=lab.roots))

    client = authenticated_client(create_app())
    packet = {**device_delivery(client, monkeypatch, DISPLAY), "method": "udev"}

    refused = client.post("/api/persist", json={**packet, "dry_run": True, "confirm": False})
    assert refused.status_code == 400
    assert "systemd" in refused.json["error"].lower()
    assert "one-shot" in refused.json["error"].lower()

    explicit = client.post("/api/persist", json={**packet, "dry_run": True, "confirm": False, "oneshot": True})
    assert explicit.status_code == 200
    assert explicit.json["method"] == "udev" and explicit.json["oneshot"] is True and explicit.json["grace"] is False
