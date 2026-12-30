"""Linux persistence audit. All commands and machine state are isolated."""

from __future__ import annotations

import errno
import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from unittest.mock import patch

import pytest

from edid_wizard import _bootloader_backends as boot
from edid_wizard import _initramfs_backends as images
from edid_wizard import _lockdown, persist, system
from edid_wizard._errors import (
    BootloaderInvocationError,
    InitramfsRegenerateError,
    LockdownActiveError,
    NoSupportedBootloaderError,
    PersistError,
)
from edid_wizard.cli import main
from edid_wizard.persist import _io, _manage, cascade, grace, oneshot
from edid_wizard.persist._state import Installation, digest
from tests.persist_lab import DISPLAY, PORT, Image, Lab, display_variant

DP = "card0-DP-1"
ARG = persist.get_firmware_kernel_param(DP)
FILE = "/lib/firmware/edid/card0-DP-1.bin"


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    def refused(*args, **kwargs):
        pytest.fail("Unexpected external command")

    monkeypatch.setattr(subprocess, "run", refused)


@pytest.mark.parametrize("error", [PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "failed")])
def test_unreadable_lockdown_is_not_inactive(monkeypatch, tmp_path, error):
    target = tmp_path / "edid_override"
    target.touch()
    monkeypatch.setattr(persist, "_run", lambda *a, **kw: pytest.fail("Tried a live method"))
    monkeypatch.setattr(cascade, "_BOOTLOADER_BACKEND_CASCADE", ())
    with patch.object(_lockdown, "open", side_effect=error, create=True):
        assert _lockdown.detect_lockdown_mode() == "unknown"
        assert not _lockdown.probe_debugfs_writable(str(target))
        assert "cannot verify" in _lockdown.lockdown_diagnostic_text().lower()
        denial = PermissionError(errno.EPERM, "denied", "/sys/kernel/debug/dri/0/x")
        assert not _lockdown.is_lockdown_permission_error(denial, None)
        with pytest.raises(NoSupportedBootloaderError):
            persist.auto_select_method(PORT)
        for method in ("udev", "systemd"):
            with pytest.raises(LockdownActiveError, match="Cannot verify"):
                persist.preflight_install(PORT, method)


@pytest.mark.parametrize("bad", [b"", b"none integrity", b"[none] [integrity]", b"\xff"])
def test_unknown_and_absent_lockdown_are_distinct(tmp_path, monkeypatch, bad):
    path = tmp_path / "lockdown"
    monkeypatch.setattr(_lockdown, "_LOCKDOWN_PATH", str(path))
    assert persist.detect_lockdown_mode() is None
    path.write_bytes(bad)
    assert persist.detect_lockdown_mode() == "unknown"
    path.write_bytes(b"[none] integrity confidentiality\n")
    assert persist.detect_lockdown_mode() is None


@pytest.fixture()
def lab(tmp_path, monkeypatch):
    if os.name != "posix":
        monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)

        @contextmanager
        def lock(path, *, wait=False):
            assert path.parent == tmp_path / "state"
            assert not wait or path.name == ".firmware-lock"
            path.parent.mkdir(exist_ok=True)
            yield

        monkeypatch.setattr(_io, "advisory_lock", lock)
        monkeypatch.setattr(_manage, "advisory_lock", lock)
    return Lab(tmp_path, monkeypatch)


@pytest.fixture()
def discover(lab, tmp_path, monkeypatch):
    """Re-discover real BLS entries and the builder on every operation."""
    directory = tmp_path / "loader" / "entries"
    directory.mkdir(parents=True)
    first = directory / "original.conf"
    release, = lab.image.releases
    kernel = tmp_path / f"vmlinuz-{release}"
    initrd = tmp_path / f"initramfs-{release}.img"
    first.write_bytes(f"linux /{kernel.name}\ninitrd /{initrd.name}\noptions root=a ro\n".encode())
    kernel.write_bytes(b"test kernel")
    initrd.write_bytes(b"original")
    lab.boot_plan = [f"Kernel {kernel} with initramfs {initrd}", f"Rebuild {initrd} for Linux {release}"]
    lab.default = first
    lab.regular = first
    lab.systemd_boot = True

    def image_path(path):
        # Only the hook contents and archive names use the kernel's canonical path.
        return f"/lib/firmware/edid/{Path(path).name}"

    class Builder(images.DracutBackend):
        @classmethod
        def probe(cls):
            return True

        def __init__(self):
            super().__init__(conf_d=str(tmp_path / "dracut.conf.d"))
            self.regenerate = lab.image.regenerate

        @contextmanager
        def transaction(self, path):
            # Keep Dracut's rollback copies of existing hooks armed through commit.
            # The simulated builder reads only the temporary payloads.
            with lab.image.transaction(path), super().transaction(image_path(path)):
                self.previous_images = lab.image.images.copy()
                yield

        def register_firmware_file(self, path):
            super().register_firmware_file(image_path(path))
            lab.image.register_firmware_file(path)

        def unregister_firmware_file(self, path):
            super().unregister_firmware_file(image_path(path))
            lab.image.unregister_firmware_file(path)

        def is_firmware_file_registered(self, path):
            return super().is_firmware_file_registered(image_path(path))

        def verify_firmware_file(self, path, *, preserve=None):
            if preserve is not None:
                for peer, data in self.previous_images.items():
                    if peer != path and preserve(image_path(peer)) and lab.image.images.get(peer) != data:
                        raise InitramfsRegenerateError(f"Regeneration lost or changed {peer}")
            return lab.image.verify_firmware_file(path)

    def bootctl(cmd, context):
        if cmd == ["bootctl", "--print-boot-path"]:
            return str(tmp_path).encode()
        assert cmd == ["bootctl", "list", "--json=short"]
        return json.dumps([{"type": "type1", "path": str(lab.default), "isDefault": True}]).encode()

    read_text = boot._text
    access = os.access

    def local(path):
        if path == Path("/etc/machine-id"):
            return "local"
        if path == Path("/proc/cmdline"):
            return "root=a ro"
        assert path.is_relative_to(tmp_path)
        return read_text(path)

    monkeypatch.setattr(boot, "_text", local)
    monkeypatch.setattr(boot, "_check_call", bootctl)
    monkeypatch.setattr(boot, "_active_loader_is_systemd_boot", lambda: lab.systemd_boot)
    monkeypatch.setattr(boot, "_KERNEL_INSTALL_DIR", str(tmp_path / "plugins"))
    monkeypatch.setattr(os, "access", lambda p, mode: p == "/usr/bin/python3" or access(p, mode))
    monkeypatch.setattr(boot._subproc, "find_executable", lambda tool: tool if tool == "grubby" else None)
    monkeypatch.setattr(cascade, "_INITRAMFS_BACKEND_CASCADE", (Builder,))
    monkeypatch.setattr(persist, "firmware_backends", cascade.firmware_backends)
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO("root=a ro"))
    return lab


def test_rediscover_original_loader_or_leave_installation_intact(discover, tmp_path):
    lab = discover
    before = lab.regular.read_bytes()
    result = lab.install("firmware", display_variant())
    arg = persist.get_firmware_kernel_param(PORT)
    assert arg in lab.regular.read_text()
    assert lab.status()["firmware_install_effective"]
    sibling = lab.regular.with_name("original-edid-recovery.conf")
    owned = (lab.regular, sibling, result.path, lab.roots.record(PORT), *list((tmp_path / "plugins").iterdir()))
    unchanged = {path: path.read_bytes() for path in owned}
    assert persist.auto_select_method(PORT)[0] == "systemd"
    lab.systemd_boot = False
    with pytest.raises(NoSupportedBootloaderError):
        lab.remove("firmware")
    assert {path: path.read_bytes() for path in owned} == unchanged
    lab.systemd_boot = True
    # A new default carries a machine ID where the original entry identified
    # the same installation by root alone. It has a different boot image.
    lab.default = lab.regular.with_name("new.conf")
    replacement = b"machine-id local\nlinux /vmlinuz-7\ninitrd /initramfs-7.img\noptions root=a ro\n"
    lab.default.write_bytes(replacement)
    (tmp_path / "vmlinuz-7").write_bytes(b"replacement kernel")
    (tmp_path / "initramfs-7.img").write_bytes(b"new")
    with pytest.raises(PersistError):
        lab.remove("firmware")
    assert {path: path.read_bytes() for path in owned} == unchanged
    assert lab.default.read_bytes() == replacement
    lab.default = lab.regular
    assert lab.remove("firmware")
    assert lab.regular.read_bytes() == before
    assert not any(p.exists() for p in owned[1:])
    assert not lab.image.images and not lab.image.registered


@pytest.mark.parametrize("case", ["bls", "update-grub", "grub-mkconfig", "mkinitcpio", "booster"])
def test_seven_byte_staging_failure_preserves_original(tmp_path, monkeypatch, case):
    path = tmp_path / "regular.conf"
    if case == "bls":
        path.write_bytes(b'linux /v\noptions root=a test="two  words"\n')
        editor = boot.SystemdBootBackend(entries_dir=str(tmp_path)).add_kernel_arg
    elif case in ("update-grub", "grub-mkconfig"):
        path.write_bytes(b'GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n')
        kind = boot.UpdateGrubBackend if case == "update-grub" else boot.GrubMkconfigBackend
        editor = kind(grub_default_path=str(path)).add_kernel_arg
    elif case == "mkinitcpio":
        path.write_bytes(b"HOOKS=(base linux)\nFILES=(/existing)\n")
        editor = images.MkinitcpioBackend(
            conf_path=str(path), conf_d=str(tmp_path / "conf.d")
        ).register_firmware_file
    else:
        path.write_bytes(b"compression: zstd\nextra_files: /existing\n")
        editor = images.BoosterBackend(config_path=str(path)).register_firmware_file
    before = path.read_bytes()
    real_fdopen = os.fdopen
    written = []

    @contextmanager
    def short_write(fd, mode, **kwargs):
        with real_fdopen(fd, mode, **kwargs) as stream:
            if mode == "w+b":
                write = stream.write

                def limited(data):
                    n = write(data[:7])
                    written.append(n)
                    return n

                with patch.object(stream, "write", limited):
                    yield stream
            else:
                yield stream

    monkeypatch.setattr(os, "fdopen", short_write)
    for _ in range(2):
        with pytest.raises((BootloaderInvocationError, OSError), match="Short write"):
            editor(FILE if case in ("mkinitcpio", "booster") else ARG)
        assert path.read_bytes() == before
        assert list(tmp_path.iterdir()) == [path]
    assert written == [7, 7]


@pytest.mark.parametrize("error", [PermissionError("denied"), InitramfsRegenerateError("failed"), ValueError("bad")])
def test_failure_after_boot_edit_restores_every_connector_and_is_retryable(discover, tmp_path, error):
    lab = discover
    lab.regular.write_bytes(lab.regular.read_bytes().replace(b"options root=a ro", b'options root=a test="two  words"'))
    saved = lab.install("firmware", display_variant())
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and not p.name.startswith(".")}
    lab.image.fail = error
    with pytest.raises(type(error)):
        lab.install("firmware", display_variant(2), connector=DP)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and not p.name.startswith(".")}
    assert lab.image.images == {str(saved.path): display_variant()}
    assert lab.image.registered == {str(saved.path)}
    assert not lab.roots.record(DP).exists() and not lab.roots.journal(DP).exists()
    lab.image.fail = None
    lab.install("firmware", display_variant(2), connector=DP)
    assert lab.regular.read_bytes().count(b"drm.edid_firmware=") == 1
    for connector in (PORT, DP):
        assert lab.status(connector)["firmware_install_effective"]
    assert lab.remove("firmware", connector=DP)
    assert lab.status()["firmware_recovery_entry"]
    assert not lab.remove("firmware", connector=DP)
    assert lab.status()["firmware_recovery_entry"]
    assert lab.remove("firmware")
    assert b'test="two  words"' in lab.regular.read_bytes()


@pytest.mark.parametrize("collision", ["card1-DP-1", "card0-DP-10"])
@pytest.mark.parametrize("reverse", [False, True])
def test_alias_order_does_not_change_selector_safety(lab, collision, reverse):
    lab.connectors = [DP, collision][:: -1 if reverse else 1]
    with pytest.raises(ValueError, match="Ambiguous"):
        lab.install("firmware", connector=DP)
    assert not lab.image.registered and not lab.loader.preflights
    if collision == "card0-DP-10":
        persist.check_firmware_selector(collision)


def test_stale_bound_builder_cannot_commit_a_different_image(tmp_path):
    entries = tmp_path / "loader" / "entries"
    entries.mkdir(parents=True)
    regular = entries / "linux.conf"
    original = b"linux /vmlinuz-6\ninitrd /initramfs-6.img\noptions root=a\n"
    regular.write_bytes(original)
    (tmp_path / "vmlinuz-6").write_bytes(b"test kernel")
    for version in (6, 7):
        (tmp_path / f"initramfs-{version}.img").write_bytes(b"original")
    loader = boot.SystemdBootBackend(entries_dir=str(entries))
    builder = images.select_image_backend(loader, [images.DracutBackend(conf_d=str(tmp_path / "dracut"))])
    changed = original.replace(b"6.img", b"7.img")
    regular.write_bytes(changed)
    with pytest.raises(InitramfsRegenerateError), builder.transaction(FILE):
        pytest.fail("Changed target accepted")
    regular.write_bytes(original)
    with pytest.raises(InitramfsRegenerateError), builder.transaction(FILE):
        builder.register_firmware_file(FILE)
        regular.write_bytes(changed)
    assert not builder.is_firmware_file_registered(FILE)


def test_upgrade_replaces_inherited_quoted_mapping_and_preserves_init_args(tmp_path, monkeypatch):
    entries = tmp_path / "loader" / "entries"
    entries.mkdir(parents=True)
    regular = entries / "token-6.4+2-1.conf"
    old = persist.get_firmware_kernel_param(PORT)
    regular.write_bytes(f'linux /v\noptions root=a "{old}"\noptions ro -- init=abc\n'.encode())
    monkeypatch.setattr(sys, "argv", ["plugin", "add", "6.4"])
    monkeypatch.setenv("KERNEL_INSTALL_LAYOUT", "bls")
    monkeypatch.setenv("KERNEL_INSTALL_ENTRY_TOKEN", "token")
    monkeypatch.setenv("KERNEL_INSTALL_BOOT_ROOT", str(tmp_path))
    monkeypatch.delenv("KERNEL_INSTALL_ENTRY_NAME", raising=False)
    if os.name != "posix":
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: None, raising=False)
    script = boot._render_kernel_install_plugin("drm.edid_firmware=", (ARG.split("=")[1],))
    exec(compile(script, "test-plugin", "exec"), {})
    text = regular.read_text()
    assert text.count("drm.edid_firmware=") == 1 and old not in text
    assert boot.kernel_arg_present(" ".join(boot._fields(text, "options")), ARG)
    recovery = (entries / "token-6.4-edid-recovery.conf").read_text()
    assert "drm.edid_firmware=" not in recovery and "ro -- init=abc" in recovery


def test_cli_recommendations_are_for_each_readable_connector(lab, monkeypatch, capsys):
    other = "card1-DP-2"
    probes = []

    def choose(connector):
        probes.append(connector)
        return ("udev" if connector == DP else "systemd"), None, None, False

    monkeypatch.setattr(system, "list_drm_connectors", lambda: [DP, PORT])
    monkeypatch.setattr(persist, "list_installations", lambda: [other])
    monkeypatch.setattr(persist, "auto_select_method", choose)
    monkeypatch.setattr(persist, "get_persistence_status", lambda connector: {
        "effective_hex": DISPLAY.hex() if connector != other else None,
        "installed_method": "firmware" if connector == other else None,
        "issues": [],
    })
    assert main(["persist-status", "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert sorted(probes) == sorted([DP, PORT])
    assert output["recommended_method"] is None
    by_name = {record["connector"]: record for record in output["connectors"]}
    assert by_name[DP]["recommended_method"] == "udev"
    assert by_name[PORT]["recommended_method"] == "systemd"
    assert by_name[other]["recommended_method"] is None and by_name[other]["recommendation_error"]
    assert by_name[other]["installed_method"] == "firmware"
    assert main(["persist-status", DP, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["recommended_method"] == "udev"


def test_explicit_firmware_uses_real_plan_or_fails_before_publication(discover, monkeypatch, tmp_path, capsys):
    lab = discover
    candidate = tmp_path / "proposed.bin"
    candidate.write_bytes(display_variant())
    args = ["persist", PORT, str(candidate), "--method", "firmware"]
    monkeypatch.setattr(system, "read_edid_from_drm", lambda port: DISPLAY)
    monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
    monkeypatch.setattr(persist, "install_firmware_edid", partial(
        persist.install_firmware_edid, **lab.options("firmware"), grace_service_dir=lab.roots.services,
    ))
    assert persist.auto_select_method(PORT)[0] == "systemd"
    assert main([*args, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert "systemd-boot" in preview and "Builder" in preview and "grubby" not in preview
    assert all(label in preview for label in lab.boot_plan)
    assert not lab.roots.record(PORT).exists() and not lab.image.registered
    with monkeypatch.context() as unavailable:
        unavailable.setattr(cascade, "_INITRAMFS_BACKEND_CASCADE", ())
        assert main([*args, "--confirm"]) != 0
        assert "Installed" not in capsys.readouterr().out
        assert not lab.roots.primary(PORT, "firmware")[0].exists()
    assert main([*args, "--confirm"]) == 0
    assert lab.status()["firmware_install_effective"]
    assert lab.remove("firmware")


@pytest.fixture()
def web(discover, monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, device_delivery

    client = authenticated_client(create_app())
    lab = discover
    monkeypatch.setattr(persist, "install_firmware_edid", partial(
        persist.install_firmware_edid, **lab.options("firmware"), grace_service_dir=lab.roots.services,
    ))
    monkeypatch.setattr(persist, "remove_firmware_edid", partial(
        persist.remove_firmware_edid, **lab.options("firmware"),
    ))
    monkeypatch.setattr(persist, "get_persistence_status", partial(
        persist.get_persistence_status, state_dir=lab.roots.state, firmware_dir=lab.roots.firmware,
    ))

    def request():
        return {**device_delivery(client, monkeypatch, DISPLAY), "method": "firmware"}

    return client, request, lab


@pytest.mark.parametrize("resolved", ["firmware", "systemd"])
def test_auto_never_drops_one_shot_or_retargets_a_review(web, monkeypatch, resolved):
    client, request, lab = web
    payload = {**request(), "method": "auto", "oneshot": True}
    monkeypatch.setattr(persist, "auto_select_method", lambda port: (resolved, lab.loader, lab.image, False))
    for confirm in (False, True):
        body = {**payload, "confirm": confirm, "dry_run": not confirm}
        assert client.post("/api/persist", json={**body, "connector": DP}).status_code == 409
        result = client.post("/api/persist", json=body)
        assert result.status_code == 400 and "udev" in result.json["error"]
    assert not lab.image.registered and not lab.roots.record(PORT).exists()


def test_privilege_denial_after_registration_restores_boot_state_and_allows_reviewed_retry(web, monkeypatch):
    client, request, lab = web
    before = lab.regular.read_bytes()
    payload = request()

    def denied(action):
        raise PermissionError("administrator required")

    with patch.object(system, "require_root", denied):
        early = client.post("/api/persist", json=payload)
    assert early.status_code == 403 and early.json["needs_sudo"]
    assert lab.regular.read_bytes() == before and not lab.image.registered

    def late_denial(builder, path):
        assert persist.get_firmware_kernel_param(PORT) in lab.regular.read_text()
        builder.registered.add(path)
        raise PermissionError("denied")

    with patch.object(Image, "register_firmware_file", late_denial):
        late = client.post("/api/persist", json=payload)
    assert late.status_code == 403 and late.json["code"] == "permission_denied"
    assert not late.json.get("needs_sudo") and "Nothing was applied" not in late.json["error"]
    assert lab.regular.read_bytes() == before and not lab.image.registered
    assert not lab.roots.record(PORT).exists() and not lab.roots.primary(PORT, "firmware")[0].exists()
    assert client.post("/api/persist", json=payload).status_code == 409
    result = client.post("/api/persist", json=request())
    assert result.status_code == 200 and result.json["method"] == "firmware"
    assert result.json["boot_targets"] == lab.boot_plan
    cleanup = {"connector": PORT, "installation_id": result.json["installation_id"], "confirm": True}
    monkeypatch.setattr(persist, "auto_select_method", lambda *a: pytest.fail("Guessed a removal method"))
    assert client.post("/api/unpersist", json=cleanup).status_code == 200
    assert lab.regular.read_bytes() == before and not lab.image.registered
    assert client.post("/api/unpersist", json=cleanup).status_code == 409


@pytest.mark.parametrize("method,once", [("systemd", False), ("udev", False), ("udev", True)])
def test_local_status_uses_owned_payload_and_actual_rule(lab, method, once):
    data = display_variant()
    record = Installation(
        PORT, method, lab.roots, digest(data), digest(DISPLAY), oneshot=once, boot=lab.boot,
    )
    for path in record.primary:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if path == record.primary[0] else b"test service or rule")
    record.record.parent.mkdir(exist_ok=True)
    if method == "systemd":
        lab.services.enabled.add(record.primary[1].name)
    else:
        record.primary[2].chmod(0o755)  # Match the installed udev helper.
    if once:
        record.activation = "applied"  # Mirror publication after the successful one-shot readback.
        for path in lab.roots.trial_files(PORT)[1:3]:
            path.write_bytes(oneshot.witness(record, lab.boot))
    with _io.Transaction(lab.roots, PORT, [*record.files, record.backup], method).protect() as tx:
        tx.save(record.backup, original=DISPLAY)
        record.publish(tx, backup_digest=digest(record.backup.read_bytes()))
    status = lab.status(loaded_hex=data.hex())
    assert status["backup_verified"] is True
    assert status["persisted_hex"] == data.hex() and status["persisted_hex_source"] == "override_file"
    assert status["effective_hex"] == DISPLAY.hex() and not status["apply_verified"]
    assert status["state_label"] == ("oneshot_consumed" if once else "persisted_pending_reboot")
    assert status["udev_oneshot"] == once and status["pending_confirmation"] == once
    if method == "udev":
        assert status["udev_rule_path"] == str(record.primary[1])
        assert record.primary[1].name.startswith("91-" if once else "90-")
        if once:
            names = {path.name for path in persist.planned_paths(PORT, method, oneshot=True)}
            assert lab.roots.trial_files(PORT)[0].name == f"udev-pending-{PORT}"
            assert lab.roots.trial_files(PORT)[0].name in names
    else:
        assert status["systemd_service_enabled"]
    lab.active = lab.override = data
    assert lab.status(loaded_hex=data.hex())["state_label"] == "active_matches_persisted"
    record.primary[1].unlink()
    status = lab.status()
    assert not status["apply_verified"] and status["state_label"] == "mismatch_needs_investigation"


@pytest.mark.parametrize("token", [ARG, ARG + ".old", ARG.replace("DP-1:", "DP-2:")])
def test_status_requires_owned_configuration_and_exact_current_token(lab, monkeypatch, token):
    path = lab.roots.primary(DP, "firmware")[0]
    path.parent.mkdir()
    path.write_bytes(DISPLAY)
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO(token))
    status = lab.status(DP, loaded_hex=DISPLAY.hex())
    assert status["firmware_kernel_arg_current_boot"] == (token == ARG)
    assert status["state_label"] == "mismatch_needs_investigation"
    assert not status["apply_verified"] and not status["firmware_install_effective"]
    path.unlink()
    assert lab.status(DP)["persisted_hex"] is None


def test_grace_refuses_early_keep_and_distinguishes_cleanup_from_clean_boot(lab, monkeypatch):
    if os.name != "posix":
        monkeypatch.setattr(grace, "render_grace_unit", lambda *a, **kw: "isolated unit")
    current = ""
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO(current))
    installed = lab.install("firmware", display_variant(), install_grace=True)
    options = dict(state_dir=lab.roots.state, expected_installation_id=installed.installation_id, confirm=True)
    with pytest.raises(persist.ConfirmGateError, match="trial boot"):
        persist.confirm_grace(PORT, **options)
    current = persist.get_firmware_kernel_param(PORT)
    assert lab.reboot(installed) == "record-test-boot"
    with pytest.raises(persist.ConfirmGateError, match="exact installed"):
        persist.confirm_grace(PORT, **options)
    lab.active = display_variant()
    assert lab.status()["apply_verified"]
    # A newly visible graphics card can invalidate a previously unique selector.
    lab.connectors.append("card1-HDMI-A-1")
    ambiguous = lab.status()
    assert not ambiguous["apply_verified"] and not ambiguous["firmware_install_effective"]
    assert any("Ambiguous firmware selector" in issue for issue in ambiguous["issues"])
    with pytest.raises(persist.ConfirmGateError):
        persist.confirm_grace(PORT, **options)
    assert lab.reboot(installed) == "reverted"
    cleanup = lab.status()
    assert cleanup["firmware_kernel_arg_current_boot"] and cleanup["effective_hex"] == display_variant().hex()
    assert not cleanup["apply_verified"] and not cleanup["firmware_install_effective"]
    assert not lab.loader.args and not lab.image.images
    current, lab.active = "", DISPLAY
    assert lab.reboot(installed) == "not-installed"
    clean = lab.status()
    assert clean["effective_hex"] == DISPLAY.hex() and clean["persisted_hex"] is None
    assert not clean["issues"] and not clean["firmware_kernel_arg_current_boot"]


@pytest.mark.parametrize("change", ["loader", "path", "recovery"])
def test_firmware_confirmation_rechecks_bls_after_grace_retirement(discover, monkeypatch, change):
    lab = discover
    if os.name != "posix":
        monkeypatch.setattr(grace, "render_grace_unit", lambda *a, **kw: "isolated unit")
    trial = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    lab.active = display_variant()
    current = "root=a ro " + persist.get_firmware_kernel_param(PORT)
    monkeypatch.setattr("edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO(current))
    assert lab.status()["apply_verified"]
    options = dict(confirm=True, state_dir=lab.roots.state, expected_installation_id=trial.installation_id)
    unit = lab.roots.grace_files(PORT)[-1]
    sibling = lab.regular.with_name("original-edid-recovery.conf")
    regular, recovery = lab.regular.read_bytes(), sibling.read_bytes()
    saved = {p: p.read_bytes() for p in [*lab.roots.grace_files(PORT), lab.roots.record(PORT), trial.backup_path]}

    def change_selection(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            if change == "loader":
                lab.systemd_boot = False
            elif change == "path":
                lab.regular.write_bytes(regular.replace(b"options ", b"options firmware_class.path=/alt ", 1))
            else:
                sibling.unlink()
        return result

    lab.services.run.side_effect = change_selection
    with pytest.raises(persist.ConfirmGateError, match="Cannot confirm firmware selection"):
        persist.confirm_grace(PORT, **options)
    assert all(p.read_bytes() == data for p, data in saved.items())
    assert unit.name in lab.services.enabled and not lab.roots.journal(PORT).exists()
    if change == "loader":
        assert not lab.systemd_boot
        lab.systemd_boot = True
    elif change == "path":
        assert b"firmware_class.path=/alt" in lab.regular.read_bytes()
        lab.regular.write_bytes(regular)
    else:
        assert not sibling.exists()
        sibling.write_bytes(recovery)
    lab.services.run.side_effect = lab.services.dispatch
    assert persist.confirm_grace(PORT, **options)
    assert unit.name not in lab.services.enabled and lab.image.regenerate_calls == 1


def test_conflicting_root_parameters_cannot_select_another_installation(discover):
    lab = discover
    original = b"linux /v\ninitrd /initramfs-6.img\noptions root=a\noptions root=b\n"
    lab.regular.write_bytes(original)
    with pytest.raises(BootloaderInvocationError, match="Conflicting"):
        lab.install("firmware")
    assert lab.regular.read_bytes() == original and not lab.roots.record(PORT).exists()


def test_foreign_installation_with_own_recovery_is_left_alone(discover):
    lab = discover
    foreign = lab.regular.with_name("other.conf")
    sibling = lab.regular.with_name("other-edid-recovery.conf")
    other = b"machine-id other\nlinux /v2\ninitrd /initramfs-8.img\noptions root=b"
    foreign.write_bytes(other + b" " + ARG.encode() + b"\n")
    sibling.write_bytes(b"# Generated by edid-wizard\n" + other + b"\n")
    original = foreign.read_bytes(), sibling.read_bytes()
    lab.install("firmware")
    assert lab.remove("firmware")
    assert (foreign.read_bytes(), sibling.read_bytes()) == original
