"""Read-only installation checks using private files and simulated Linux observations."""

from __future__ import annotations

import json
from dataclasses import asdict, fields
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.cli import main
from edid_wizard.persist import _manage, _paths
from edid_wizard.persist._paths import Paths
from edid_wizard.persist._state import Installation, digest
from tests.persist_lab import DISPLAY, PORT, Image, Loader, clean_kernel, display_variant


def _forbid(*args, **kwargs):
    pytest.fail("Preflight attempted a write, lock, privilege check or external command")


@pytest.fixture
def roots(tmp_path, monkeypatch):
    roots = Paths(**{field.name: str(tmp_path / field.name) for field in fields(Paths)})
    monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: True)
    monkeypatch.setattr("edid_wizard.persist.cascade.find_executable", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(_manage, "boot_python", lambda: "/simulated/python")
    monkeypatch.setattr(_manage, "connector_lock", _forbid)
    monkeypatch.setattr(_manage, "Transaction", _forbid)
    monkeypatch.setattr(_manage, "advisory_lock", _forbid)
    monkeypatch.setattr(persist, "require_root", _forbid)
    monkeypatch.setattr(system, "require_root", _forbid)
    monkeypatch.setattr(persist, "_run", _forbid)
    monkeypatch.setattr(persist, "_current_boot_id", lambda: "a8540803-2f2f-4db2-b63d-6104d7fe8b40")
    monkeypatch.setattr(persist, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(system, "connector_connected", lambda connector: True)
    monkeypatch.setattr(system, "override_status", lambda connector: system.OverrideStatus(True, DISPLAY, None))
    monkeypatch.setattr("edid_wizard.persist._kernel._ROOT", clean_kernel(tmp_path / "kernel"))
    monkeypatch.setattr(persist, "list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr(persist, "require_firmware_support", lambda image: image.releases)
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=roots))
    return roots


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _owner(roots):
    existing = Installation(PORT, "systemd", roots, digest(display_variant(2)), digest(DISPLAY))
    _write(existing.backup, json.dumps({"original": DISPLAY.hex()}).encode())
    for path, data in zip(existing.primary, [display_variant(2), b"existing service"], strict=True):
        _write(path, data)
        existing.artifacts[str(path)] = digest(data)
    _write(existing.record, json.dumps(asdict(existing)).encode())
    return existing


def _snapshot(folder):
    return {p.relative_to(folder): p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}


def _check(method="systemd", **options):
    return persist.preflight_candidate(PORT, display_variant(), method, expected_original=DISPLAY, **options)


@pytest.mark.parametrize("method,grace,once", [
    ("systemd", False, False), ("systemd", True, False), ("udev", True, False),
    ("udev", False, True), ("firmware", False, False), ("firmware", True, False),
])
def test_candidate_check_does_not_create_any_paths(roots, tmp_path, method, grace, once):
    loader, image = Loader(), Image()
    before = _snapshot(tmp_path)
    assert _check(method, bootloader=loader, initramfs=image, grace=grace, oneshot=once) is None
    assert _snapshot(tmp_path) == before
    assert not loader.args and not image.registered and not image.regenerate_calls
    assert bool(loader.preflights) == (method == "firmware")


@pytest.mark.parametrize("collision", ["journal", "unowned", "oneshot", "grace", "trial"])
def test_unmanaged_files_and_incomplete_recovery_block_dry_run(roots, tmp_path, collision):
    path = {
        "journal": roots.journal(PORT), "unowned": roots.primary(PORT, "firmware")[0],
        "oneshot": roots.primary(PORT, "udev", oneshot=True)[1], "grace": roots.grace_files(PORT)[0],
        "trial": roots.trial_files(PORT)[-1],
    }[collision]
    _write(path, b"foreign")
    before = _snapshot(tmp_path)
    with pytest.raises((ValueError, PersistError)):
        _check()
    assert _snapshot(tmp_path) == before


def test_prior_owner_and_backed_up_original_are_checked_before_any_replacement(roots, tmp_path, monkeypatch):
    existing = _owner(roots)
    before = _snapshot(tmp_path)
    assert _check() == existing.installation_id
    with pytest.raises(ValueError, match="prior installation"):
        _check("udev")
    with pytest.raises(ConfirmGateError, match="prior installation changed"):
        _manage.prepare_record(PORT, display_variant(), "systemd", roots, grace=False, oneshot=False,
                               expected_original=DISPLAY, expected_previous_installation_id="")
    assert _snapshot(tmp_path) == before
    monkeypatch.setattr(persist, "read_edid_from_drm", lambda connector: display_variant(3))
    with pytest.raises(ValueError, match="changed since preview"):
        _check()
    with pytest.raises(ValueError, match="original or installed"):
        persist.preflight_candidate(PORT, display_variant(), "systemd", expected_original=display_variant(3))
    monkeypatch.setattr(persist, "read_edid_from_drm", lambda connector: DISPLAY)
    existing.backup.write_text(json.dumps({"original": display_variant(2).hex()}))
    with pytest.raises(PersistError, match="backup changed"):
        _check()
    existing.primary[1].write_bytes(b"different service")
    with pytest.raises(ConfirmGateError, match="Installed file changed"):
        _check()


def test_original_not_available_to_preview_is_not_treated_as_an_empty_slot(roots, monkeypatch):
    existing = _owner(roots)
    read = Path.read_bytes

    def restricted(path):
        if path == existing.backup:
            raise PermissionError("administrative file")
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", restricted)
    with pytest.raises(PermissionError, match="administrator"):
        _check()


@pytest.mark.parametrize("conflict", ["mapping", "registration"])
def test_existing_firmware_mapping_or_image_is_not_assumed_to_belong_to_this_target(roots, conflict):
    loader, image = Loader(), Image()
    if conflict == "mapping":
        loader.args.add(persist.get_firmware_kernel_param(PORT))
    else:
        image.registered.add(str(roots.primary(PORT, "firmware")[0]))
    with pytest.raises(PersistError, match="ownership"):
        _check("firmware", bootloader=loader, initramfs=image)


def test_preview_checks_for_valid_boot_interpreter(roots, monkeypatch):
    def fail():
        raise PersistError("boot interpreter unavailable")

    monkeypatch.setattr(_manage, "boot_python", fail)
    with pytest.raises(PersistError, match="boot interpreter"):
        _check(grace=True)


def test_cli_uses_candidate_checks_and_names_the_actual_replacement(roots, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(persist, "preflight_install", lambda *args: ("systemd", None, None, False))
    file = tmp_path / "candidate.bin"
    file.write_bytes(display_variant())
    previous = _owner(roots)
    args = ["persist", PORT, str(file), "--method", "systemd", "--dry-run"]
    before = _snapshot(tmp_path)
    assert main(args) == 0
    assert previous.installation_id in capsys.readouterr().out
    assert _snapshot(tmp_path) == before
    _write(roots.grace_files(PORT)[0], b"trial")
    assert main(args) != 0
    assert "grace install pending" in capsys.readouterr().err


@pytest.mark.parametrize("denied", [True, False])
def test_cli_discovery_includes_unplugged_owners_and_retains_active_status(roots, monkeypatch, capsys, denied):
    def discover():
        if denied:
            raise PermissionError("private state directory")
        return [PORT, "card1-DP-2"]

    monkeypatch.setattr(persist, "list_installations", discover)
    monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
    monkeypatch.setattr(persist, "auto_select_method", lambda target: ("systemd", None, None, False))
    monkeypatch.setattr(persist, "get_persistence_status", lambda connector: {
        "desktop_environment": "test", "issues": [], "apply_verified": False, "installation_id": "f" * 32,
    })
    assert main(["persist-status", "--json"]) == (1 if denied else 0)
    report = json.loads(capsys.readouterr().out)
    assert [entry["connector"] for entry in report["connectors"]] == ([PORT] if denied else [PORT, "card1-DP-2"])
    assert bool(report["discovery_error"]) == denied
    assert "private state directory" not in str(report)


def test_udev_grace_preflight_requires_systemctl_and_active_systemd(roots, monkeypatch):
    import subprocess

    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda _path: True)
    monkeypatch.setattr(persist, "_run", lambda _cmd: subprocess.CompletedProcess(_cmd, 0, "", ""))

    monkeypatch.setattr("edid_wizard.persist.cascade.find_executable", lambda _name: None)
    with pytest.raises(ValueError, match="requires systemd.*--oneshot"):
        persist.preflight_install(PORT, "udev", grace=True)
    with pytest.raises(ValueError, match="requires systemd.*--oneshot"):
        _check("udev", grace=True)

    monkeypatch.setattr("edid_wizard.persist.cascade.find_executable", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: False)
    with pytest.raises(ValueError, match="requires systemd.*--oneshot"):
        persist.preflight_install(PORT, "udev", grace=True)
    with pytest.raises(ValueError, match="requires systemd.*--oneshot"):
        _check("udev", grace=True)


def test_cascade_propagates_permission_error(monkeypatch):
    from edid_wizard.persist import cascade

    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda _path: True)

    def denied(_cmd):
        raise PermissionError("exec denied")

    monkeypatch.setattr(persist, "_run", denied)
    with pytest.raises(PermissionError, match="exec denied"):
        persist.auto_select_method(PORT)

    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "integrity")

    class _DeniedBootloader:
        @classmethod
        def probe(cls) -> bool:
            return True

        def __init__(self) -> None:
            raise PermissionError("boot entry denied")

    monkeypatch.setattr(cascade, "_BOOTLOADER_BACKEND_CASCADE", (_DeniedBootloader,))
    with pytest.raises(PermissionError, match="boot entry denied"):
        persist.firmware_backends()


def test_preflight_install_advisory_degrades_on_permission_error(monkeypatch):
    from edid_wizard.persist import cascade

    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)

    def denied_debugfs(_path):
        raise PermissionError("0700 debugfs")

    monkeypatch.setattr(persist, "probe_debugfs_writable", denied_debugfs)
    monkeypatch.setattr("edid_wizard.persist._state.installed_method", lambda _c: None)
    advisory = cascade.preflight_install_advisory(PORT, "auto")
    assert advisory.access_limited is True
    assert advisory.method is None
    assert f"sudo edid-wizard persist {PORT}" in advisory.access_note
    assert "--dry-run" in advisory.access_note

    with pytest.raises(PermissionError, match="sudo edid-wizard persist"):
        persist.preflight_install(PORT, "systemd")


def test_preflight_install_auto_respects_existing_installed_method(monkeypatch):
    import subprocess

    monkeypatch.setattr("edid_wizard.persist._state.installed_method", lambda _c: "udev")
    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda _path: True)
    monkeypatch.setattr(persist, "_run", lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""))
    assert persist.preflight_install(PORT, "auto") == ("udev", None, None, False)


def test_firmware_backend_errors_omit_blocked_live_advice_and_fix_manual_syntax(monkeypatch):
    from edid_wizard._errors import NoSupportedBootloaderError, NoSupportedInitramfsError
    from edid_wizard.persist import cascade

    monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: "integrity")
    monkeypatch.setattr(persist, "_run", lambda *_a, **_kw: pytest.fail("Should not probe live tools under lockdown"))

    class _BadProbeBootloader:
        @classmethod
        def probe(cls) -> bool:
            raise RuntimeError("efi unreadable")

    monkeypatch.setattr(cascade, "_BOOTLOADER_BACKEND_CASCADE", (_BadProbeBootloader,))
    with pytest.raises(NoSupportedBootloaderError) as bl_exc:
        persist.auto_select_method(PORT)
    msg = str(bl_exc.value)
    assert "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin" in msg
    assert "omit the cardN- prefix" in msg
    assert "efi unreadable" in msg
    assert "kernel lockdown is active" in msg
    assert "--method systemd" not in msg and "--method udev" not in msg
    assert "`" not in msg and "<conn>" not in msg

    class _OkBootloader:
        supports_recovery_entry = False

        @classmethod
        def probe(cls) -> bool:
            return True

        def __init__(self) -> None:
            pass

    monkeypatch.setattr(cascade, "_BOOTLOADER_BACKEND_CASCADE", (_OkBootloader,))
    monkeypatch.setattr(cascade, "_INITRAMFS_BACKEND_CASCADE", ())
    with pytest.raises(NoSupportedInitramfsError) as ir_exc:
        persist.firmware_backends(connector=PORT)
    ir_msg = str(ir_exc.value)
    assert "mkinitcpio -P" in ir_msg
    assert "--method systemd" not in ir_msg and "--method udev" not in ir_msg
