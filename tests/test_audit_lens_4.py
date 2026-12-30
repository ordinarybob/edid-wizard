"""Adverse checks for direct writes, persistence and recovery on isolated endpoints."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import asdict, fields
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import _lockdown, persist, system
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.cli import main
from edid_wizard.persist import _io
from edid_wizard.persist._io import Transaction
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation, digest, read_installation
from tests.persist_lab import DISPLAY, PORT, Lab, Services, display_variant
from tests.test_delivery import _display
from tests.test_direct_transactions import Device

_OVERRIDE = "/sys/kernel/debug/dri/0/HDMI-A-1/edid_override"


@pytest.fixture
def web(monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, device_delivery

    client = authenticated_client(create_app())
    monkeypatch.setattr(system, "require_root", lambda action: None)
    return client, device_delivery(client, monkeypatch, _display())


@pytest.mark.parametrize("mode,number,path,code", [
    ("integrity", errno.EPERM, _OVERRIDE, "kernel_lockdown"),
    ("confidentiality", errno.EPERM, _OVERRIDE, "kernel_lockdown"),
    (None, errno.EPERM, _OVERRIDE, "permission_denied"),
    ("integrity", errno.EACCES, _OVERRIDE, "permission_denied"),
    ("integrity", errno.EPERM, "/private/backup.bin", "permission_denied"),
])
def test_privileged_trial_identifies_debugfs_lockdown(web, monkeypatch, mode, number, path, code):
    def deny(*args, **kwargs):
        raise PermissionError(number, "denied", path)

    client, payload = web
    monkeypatch.setattr(system, "write_trial", deny)
    monkeypatch.setattr(_lockdown, "detect_lockdown_mode", lambda: mode)
    response = client.post("/api/write", json=payload)
    assert response.status_code == 403 and response.json["code"] == code
    assert response.json["state"] == "failed" and not response.json.get("needs_sudo")
    assert not response.json["apply_verified"] and path not in response.json["error"]
    if code == "kernel_lockdown":
        assert "lockdown" in response.json["error"].lower() and "firmware" in response.json["error"].lower()


def test_refusal_and_preview_never_consume_the_review_or_write(web, monkeypatch, tmp_path):
    client, payload = web
    calls = []

    @contextmanager
    def trial(connector, data, **kwargs):
        calls.append((connector, data))
        yield system.OverrideSnapshot(connector, data, None, tmp_path / "mock.bin", data), lambda: None

    monkeypatch.setattr(system, "write_trial", trial)
    for flags in ({"dry_run": True}, {"dry_run": "true"}, {"confirm": False}, {"confirm": 1}, {"confirm": None}):
        assert client.post("/api/write", json={**payload, **flags}).status_code == 400
    assert not calls
    started = client.post("/api/write", json=payload)
    assert started.status_code == 200 and started.json["state"] == "pending"
    result = client.post("/api/trial", json={"trial_id": started.json["trial_id"], "decision": "undo"})
    assert result.json["state"] == "reverted"
    assert client.post("/api/write", json=payload).status_code == 409
    assert calls == [(PORT, _display())]


@pytest.mark.parametrize("limit", [17, 30])
def test_reviewed_297_mhz_draft_cannot_activate_on_170_mhz_display(web, monkeypatch, limit):
    from tests.web_helpers import delivery

    client, payload = web
    calls = []
    monkeypatch.setattr(system, "write_trial", lambda *args, **kw: calls.append(args))
    draft = client.post("/api/modify", json={
        "edid_hex": _display(29700, limit=limit).hex(), "modifications": [],
        "origin": payload["origin"], "original_hex": payload["original_hex"],
    })
    assert draft.status_code == 200 and not draft.json["review"]["can_activate"]
    result = client.post("/api/write", json={
        **delivery(draft.json, payload["original_hex"]), "connector": PORT, "confirm": True,
    })
    assert result.status_code == 400 and not calls
    assert ("170 MHz" if limit == 17 else "original") in result.json["error"]


@pytest.mark.parametrize("limit", [17, 30])
def test_direct_297_mhz_refusal_preserves_prior_and_cli_preview_is_read_only(monkeypatch, tmp_path, limit):
    device = Device(tmp_path, _display())
    device.node().write_bytes(device.original)
    device.candidate = _display(29700, limit=limit)
    monkeypatch.setattr(system, "require_root", lambda action: None)
    monkeypatch.setattr(system, "_write_once", device.program)
    if os.name != "posix":
        monkeypatch.setattr(system, "_lock", lambda fd: None)
    with pytest.raises(ValueError, match="170 MHz|original"):
        device.apply(backup_dir=str(device.backup))
    assert not device.commands and device.node().read_bytes() == device.original and not device.backup.exists()
    source = tmp_path / "file.bin"
    source.write_bytes(device.original)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: device.original)
    monkeypatch.setattr(system, "override_status", lambda connector: system.OverrideStatus(True, device.original, None))
    monkeypatch.setattr(system, "write_edid_to_drm", lambda *a, **kw: pytest.fail("Preview attempted a write"))
    assert main(["write", PORT, str(source), "--dry-run"]) == 0


@pytest.mark.parametrize("missing", ["grace", "rehearsal", "oneshot", "services", "backends", "empty-backends"])
def test_recovery_record_cannot_default_missing_ownership(tmp_path, missing):
    roots = Paths(**{item.name: str(tmp_path / item.name) for item in fields(Paths)})
    owner = Installation(
        PORT, "firmware", roots, digest(DISPLAY), digest(DISPLAY), grace=True,
        boot="a8540803-2f2f-4db2-b63d-6104d7fe8b40", bootloader="Loader", initramfs="Image",
    )
    owner.artifacts = {str(path): digest(DISPLAY) for path in owner.tracked}
    data = asdict(owner)
    owner.record.parent.mkdir()
    owner.record.write_text(json.dumps(data))
    assert read_installation(PORT, roots.state) == owner
    if missing == "services":
        del data["roots"]["services"]
    elif missing == "backends":
        del data["bootloader"], data["initramfs"]
    elif missing == "empty-backends":
        data.update(bootloader="", initramfs="")
    else:
        del data[missing]
    owner.record.write_text(json.dumps(data))
    with pytest.raises(PersistError, match="Invalid installation"):
        read_installation(PORT, roots.state)


def test_reload_timeout_reloads_previous_service_definition(tmp_path, monkeypatch):
    roots = Paths(state=str(tmp_path), services=str(tmp_path))
    unit = roots.primary(PORT, "systemd")[1]
    unit.write_bytes(b"old")
    services = Services()
    reloads = []

    def run(args, **kwargs):
        if args == ["systemctl", "daemon-reload"]:
            reloads.append(unit.read_bytes())
            if len(reloads) == 1:
                raise subprocess.TimeoutExpired("systemctl", 30)
        return services.dispatch(args, **kwargs)

    monkeypatch.setattr(persist, "_run", run)
    tx = Transaction(roots, PORT, [unit], "systemd")
    with pytest.raises(subprocess.TimeoutExpired), tx.protect([unit]):
        tx.publish(unit, b"new")
        tx.enable(unit)
    assert reloads == [b"new", b"old"] and not services.enabled
    assert unit.read_bytes() == b"old" and not roots.journal(PORT).exists()


@pytest.fixture
def interrupted_reload(tmp_path, monkeypatch):
    roots = Paths(**{item.name: str(tmp_path / item.name) for item in fields(Paths)})
    Path(roots.state).mkdir()
    services = Services()
    unit = roots.primary(PORT, "systemd")[1]
    unit.parent.mkdir()
    unit.write_bytes(b"old")
    services.enabled.add(unit.name)
    monkeypatch.setattr(persist, "require_root", lambda action: None)
    monkeypatch.setattr(persist, "_run", services.run)
    if os.name != "posix":
        lock = threading.Lock()

        @contextmanager
        def simulated_lock(path):
            assert path.parent == Path(roots.state)
            with lock:
                yield

        monkeypatch.setattr(_io, "advisory_lock", simulated_lock)
    for name in ("service_reload_id", "retry_service_reload", "list_installations"):
        monkeypatch.setattr(persist, name, partial(getattr(persist, name), state_dir=roots.state))

    def timeout(args, **kwargs):
        if args == ["systemctl", "daemon-reload"]:
            raise subprocess.TimeoutExpired("systemctl", 30)
        return services.dispatch(args, **kwargs)

    tx = Transaction(roots, PORT, [*roots.primary(PORT, "systemd"), roots.record(PORT)], "systemd")
    with monkeypatch.context() as patch:
        patch.setattr(persist, "_run", timeout)
        with pytest.raises(PersistError, match="service reload ID"), tx.protect([unit]):
            tx.publish(unit, b"new")
            tx.enable(unit)
    assert unit.read_bytes() == b"old" and roots.journal(PORT).is_file()
    identifier = persist.service_reload_id(PORT)
    assert identifier and persist.list_installations() == [PORT]
    return unit, roots.journal(PORT), identifier, services


@pytest.mark.parametrize("incomplete", ["services", "payload", "root", "mixed"])
def test_incomplete_or_mixed_journals_never_offer_a_reload(interrupted_reload, incomplete):
    unit, journal, _, services = interrupted_reload
    stored = json.loads(journal.read_bytes())
    if incomplete == "services":
        del stored["services"][unit.name]
    elif incomplete == "payload":
        roots = Paths(**stored["reload_roots"])
        del stored["files"][str(roots.primary(PORT, "systemd")[0])]
    elif incomplete == "root":
        del stored["reload_roots"]["scripts"]
    else:
        del stored["reload_roots"]
    journal.write_bytes(_io.encode_json(stored))
    assert persist.service_reload_id(PORT) is None
    assert persist.list_installations() == [PORT]  # Still blocks the connector even when no retry is safe.
    assert journal.exists() and not services.run.called


def test_drift_during_reload_keeps_the_recovery_record(interrupted_reload, monkeypatch):
    unit, journal, identifier, services = interrupted_reload

    def drift(args, **kwargs):
        if args == ["systemctl", "daemon-reload"]:
            unit.write_bytes(b"newer contents")
        return services.dispatch(args, **kwargs)

    monkeypatch.setattr(persist, "_run", drift)
    with pytest.raises(ConfirmGateError, match="Files changed"):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    assert journal.exists() and unit.read_bytes() == b"newer contents"


def test_only_unchanged_service_reload_can_resume(interrupted_reload):
    unit, journal, identifier, services = interrupted_reload
    original = journal.read_bytes()
    with pytest.raises(ValueError, match="confirm"):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier)
    with pytest.raises(ConfirmGateError):
        persist.retry_service_reload(PORT, expected_recovery_id="0" * 64, confirm=True)
    unit.write_bytes(b"another service")
    assert not persist.service_reload_id(PORT)
    with pytest.raises(ConfirmGateError):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    assert not services.run.called and journal.read_bytes() == original
    unit.write_bytes(b"old")
    services.failures[("systemctl", "daemon-reload")] = 1
    with pytest.raises(PersistError, match="exit 1"):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    services.enabled.clear()
    with pytest.raises(PersistError, match="activation changed"):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    assert journal.read_bytes() == original
    services.enabled.add(unit.name)
    assert persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    assert not journal.exists() and unit.read_bytes() == b"old" and not persist.list_installations()
    with pytest.raises(ConfirmGateError):
        persist.retry_service_reload(PORT, expected_recovery_id=identifier, confirm=True)
    assert all(call.args[0][1] in ("daemon-reload", "is-enabled") for call in services.run.call_args_list)


def test_cli_reload_preview_and_exact_confirmation(interrupted_reload, capsys):
    _, journal, identifier, services = interrupted_reload
    args = ["retry-service-reload", PORT, "--recovery-id", identifier]
    assert main([*args, "--dry-run"]) == 0 and "Reload systemd" in capsys.readouterr().out
    assert main(args) != 0 and main([*args, "--confirm", "--dry-run"]) != 0
    assert not services.run.called and journal.exists()
    assert main([*args, "--confirm"]) == 0 and not journal.exists()
    assert main([*args, "--confirm"]) != 0


def test_http_reload_confirmation_and_stale_replay(interrupted_reload, web, monkeypatch):
    _, journal, identifier, services = interrupted_reload
    client, _ = web
    route = "/api/retry-service-reload"
    payload = {"connector": PORT, "recovery_id": identifier, "confirm": True}
    assert client.get("/api/installations").json == {"connectors": [PORT]}
    assert client.post(route, json=payload, headers={"X-CSRF-Token": "wrong"}).status_code == 403

    def deny(action):
        raise PermissionError("restricted")

    with monkeypatch.context() as patch:
        patch.setattr(system, "require_root", deny)
        refusal = client.post(route, json=payload)
        assert refusal.status_code == 403 and refusal.json["needs_sudo"]
    for invalid in ({"confirm": False}, {"confirm": 1}, {"recovery_id": "short"}, {"dry_run": True}):
        assert client.post(route, json={**payload, **invalid}).status_code == 400
    assert client.post(route, json={**payload, "recovery_id": "f" * 64}).status_code == 409
    assert not services.run.called and journal.exists()
    response = client.post(route, json=payload)
    assert response.json == {"success": True, "connector": PORT, "action": "service_reloaded"}
    assert not journal.exists() and client.post(route, json=payload).status_code == 409
    assert client.get("/api/installations").json == {"connectors": []}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("Requires Linux advisory locks and service paths")
    return Lab(tmp_path, monkeypatch)


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.parametrize("limit", [17, 30])
def test_297_mhz_refusal_preserves_prior_owned_install(lab, method, limit):
    lab.active = _display()
    original = lab.install(method, lab.active)
    before = {file: file.read_bytes() for file in [*original.paths, lab.roots.record(PORT), original.backup_path]}
    lab.services.run.reset_mock()
    with pytest.raises(ValueError, match="170 MHz|original"):
        lab.install(method, _display(29700, limit=limit))
    assert {file: file.read_bytes() for file in before} == before
    assert not lab.services.run.called and not lab.writes and not lab.roots.journal(PORT).exists()


@pytest.mark.parametrize("rehearse", [True, False])
def test_grace_refuses_rehearsal_mismatch_and_missing_method_then_retries(lab, rehearse):
    installed = lab.rehearse("firmware") if rehearse else lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(installed, rehearse=rehearse) == "record-test-boot"
    marker, boot, trial, unit = lab.roots.grace_files(PORT)
    before = {path: path.read_bytes() for path in (marker, boot, trial, unit, lab.roots.record(PORT), installed.path)}
    with pytest.raises(ConfirmGateError, match="Rehearsal"):
        lab.reboot(installed, rehearse=not rehearse)
    damaged = json.loads(marker.read_bytes())
    damaged.pop("method")
    marker.write_text(json.dumps(damaged))
    with pytest.raises(ConfirmGateError, match="metadata"):
        lab.reboot(installed, rehearse=rehearse)
    marker.write_bytes(before[marker])
    assert {path: path.read_bytes() for path in before} == before
    assert lab.reboot(installed, rehearse=rehearse) == ("reverted-rehearse" if rehearse else "reverted")
    assert not installed.path.exists() and not lab.loader.args and not lab.image.images
    assert bool(list(Path(lab.roots.rehearsal).glob("*.log"))) == rehearse


@pytest.mark.parametrize("failure", ["remove_kernel_arg", "unregister_firmware_file", "regenerate"])
def test_failed_firmware_grace_removal_is_complete_and_retryable(lab, monkeypatch, failure):
    def fail(*args):
        raise PermissionError("simulated boot write denied")

    installed = lab.install("firmware", DISPLAY, install_grace=True)
    assert lab.reboot(installed) == "record-test-boot"
    files = [*lab.roots.grace_files(PORT), installed.path, lab.roots.record(PORT)]
    before = {file: file.read_bytes() for file in files}
    with monkeypatch.context() as patch:
        patch.setattr(lab.loader if failure == "remove_kernel_arg" else lab.image, failure, fail)
        with pytest.raises(PermissionError, match="simulated"):
            lab.reboot(installed)
    assert {file: file.read_bytes() for file in before} == before
    assert lab.loader.has_kernel_arg(persist.get_firmware_kernel_param(PORT)) and lab.loader.recovery
    assert lab.image.registered == {str(installed.path)} and lab.image.images == {str(installed.path): DISPLAY}
    assert lab.reboot(installed) == "reverted"
    assert not lab.loader.args and not lab.loader.recovery and not lab.image.images and not lab.image.registered


def test_grace_recovery_preserves_disabled_prior_service(lab):
    previous = lab.install("systemd")
    service = previous.paths[1]
    lab.services.enabled.remove(service.name)
    old_unit = service.read_bytes()
    result = lab.install("systemd", display_variant(), install_grace=True)
    assert service.name in lab.services.enabled
    assert lab.reboot(result) == "record-test-boot"
    assert lab.reboot(result) == "reverted"
    assert service.read_bytes() == old_unit and previous.path.read_bytes() == DISPLAY
    assert not lab.services.enabled
