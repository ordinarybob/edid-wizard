"""In-process boot, service and display models for isolated persistence tests."""

from __future__ import annotations

import io
import os
import subprocess
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from edid_wizard import persist, system
from edid_wizard.persist import _manage, _paths, grace
from edid_wizard.persist._paths import Paths

PORT = "card0-HDMI-A-1"
DISPLAY = (Path(__file__).parent.parent / "fixtures" / "lg-g4-oled.bin").read_bytes()


def clean_kernel(root: Path) -> Path:
    """Supply an empty boot command line only when the caller has not set one."""
    command = root / "proc/cmdline"
    command.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileExistsError), command.open("xb") as stream:
        stream.write(b"\n")
    return root


def display_variant(value: int = 1) -> bytes:
    data = bytearray(DISPLAY)
    data[23] = value
    data[127] = -sum(data[:127]) & 255
    return bytes(data)


class Image:
    releases = ("6.18.0-lab",)

    def target_kernel_releases(self):
        return self.releases

    def __init__(self):
        self.registered = set()
        self.images = {}
        self.regenerate_calls = 0
        self.fail = None

    @contextmanager
    def transaction(self, path):
        before = self.registered.copy(), self.images.copy()
        try:
            yield
        except BaseException:
            self.registered, self.images = before
            raise

    def register_firmware_file(self, path):
        self.registered.add(path)

    def unregister_firmware_file(self, path):
        self.registered.discard(path)

    def is_firmware_file_registered(self, path):
        return path in self.registered

    def regenerate(self):
        self.regenerate_calls += 1
        self.images = {path: Path(path).read_bytes() for path in self.registered}
        if self.fail:
            raise self.fail

    def verify_firmware_file(self, path):
        if path not in self.images:
            return False
        return True if Path(path).read_bytes() == self.images[path] else None


class Loader:
    supports_recovery_entry = True

    def __init__(self):
        self.args = set()
        self.recovery = False
        self.installed_with = []
        self.preflights = []
        self.remove_calls = 0

    @contextmanager
    def transaction(self):
        before = self.args.copy(), self.recovery
        try:
            yield
        except BaseException:
            self.args, self.recovery = before
            raise

    def preflight(self, arg):
        self.preflights.append(arg)

    def add_kernel_arg(self, arg):
        self.args.add(arg)

    def remove_kernel_arg(self, arg):
        self.args.discard(arg)

    def has_kernel_arg(self, arg):
        return arg in self.args

    def install_recovery_entry(self, prefix):
        self.installed_with.append(prefix)
        self.recovery = True

    def remove_recovery_entry(self):
        self.remove_calls += 1
        self.recovery = bool(self.args)

    def has_recovery_entry(self):
        return self.recovery


class Services:
    def __init__(self):
        self.enabled = set()
        self.failures = {}
        self.run = MagicMock(side_effect=self.dispatch)

    def dispatch(self, args, **kwargs):
        failure = self.failures.pop(tuple(args), None)
        if isinstance(failure, Exception):
            raise failure
        if failure:
            return subprocess.CompletedProcess(args, failure, "", "injected failure")
        if args[:2] == ["systemctl", "enable"]:
            self.enabled.add(args[2])
        elif args[:2] == ["systemctl", "disable"]:
            self.enabled.discard(args[2])
        elif args[:2] == ["systemctl", "is-enabled"]:
            enabled = args[2] in self.enabled
            return subprocess.CompletedProcess(args, int(not enabled), "enabled\n" if enabled else "disabled\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")


class Lab:
    """Keep every write under tmp_path and replace all external commands and live endpoints."""

    def __init__(self, tmp_path, monkeypatch, original=DISPLAY, *, kernel_root=None):
        self.roots = Paths(**{
            name: str(tmp_path / name)
            for name in ("state", "firmware", "services", "rules", "overrides", "scripts", "rehearsal")
        })
        self.services = Services()
        self.loader = Loader()
        self.image = Image()
        self.kernel_root = clean_kernel(kernel_root or tmp_path / "kernel")
        config = self.kernel_root / "boot" / f"config-{self.image.releases[0]}"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("CONFIG_DRM_LOAD_EDID_FIRMWARE=y\n")
        monkeypatch.setattr("edid_wizard.persist._kernel._ROOT", self.kernel_root)
        monkeypatch.setattr("edid_wizard.persist._kernel._running_release", lambda: "6.18.0-lab")
        self.active = original
        self.override = None
        self.connected = True
        self.boot = str(uuid.uuid4())
        self.writes = []
        self.restores = []
        self.activate = True
        self.connectors = [PORT, "card1-DP-2", "card0-DP-1"]
        self.resolutions = []
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(subprocess, "run", self.services.run)
        monkeypatch.setattr(persist, "read_edid_from_drm", lambda connector: self.active)
        monkeypatch.setattr(system, "connector_connected", lambda connector: self.connected)
        monkeypatch.setattr(
            system, "override_status",
            lambda connector: system.OverrideStatus(
                self.connected, self.active if self.connected else b"", self.override,
            ),
        )
        monkeypatch.setattr(persist, "list_drm_connectors", lambda: self.connectors)
        monkeypatch.setattr(persist, "_current_boot_id", lambda: self.boot)
        monkeypatch.setattr(
            "edid_wizard.persist.status.open", lambda *a, **kw: io.StringIO(" ".join(self.loader.args)), raising=False,
        )
        monkeypatch.setattr(persist, "detect_lockdown_mode", lambda: None)
        monkeypatch.setattr(persist, "probe_debugfs_writable", lambda path: True)
        monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: None)
        monkeypatch.setattr(persist, "_resolve_status_initramfs_backend", lambda: None)
        monkeypatch.setattr(persist, "firmware_backends", self.resolve)
        monkeypatch.setattr(_manage, "boot_python", lambda: "/usr/bin/python3")
        monkeypatch.setattr(grace, "boot_python", lambda: "/usr/bin/python3")
        monkeypatch.setattr(_paths, "uses_systemd_udev", lambda: True)
        monkeypatch.setattr(system, "write_edid_to_drm", self.write)
        monkeypatch.setattr(system, "restore_override", self.restore, raising=False)

    def resolve(self, **kwargs):
        self.resolutions.append(kwargs)
        return self.loader, self.image

    def write(
        self, connector, data, *, confirm, activate, expected_original, backup_dir,
        expected_override, expected_baseline,
    ):
        assert activate is True
        assert confirm is True and self.connected and self.active == expected_original
        assert (self.override or b"") == expected_override
        assert Path(backup_dir) == Path(self.roots.state) / "backups"
        self.writes.append((connector, data))
        previous, self.override = self.override, data
        if self.activate:
            self.active = data
        return SimpleNamespace(original=expected_original, previous=previous, applied=data, activate=activate)

    def restore(self, snapshot, *, confirm):
        assert confirm is True and snapshot.activate is True
        self.restores.append(snapshot)
        self.active = snapshot.original
        self.override = snapshot.previous

    def options(self, method):
        if method == "firmware":
            return dict(firmware_dir=self.roots.firmware, grace_state_dir=self.roots.state)
        if method == "systemd":
            return dict(
                edid_dir=self.roots.overrides, service_dir=self.roots.services, grace_state_dir=self.roots.state,
            )
        assert method == "udev"
        return dict(
            edid_dir=self.roots.overrides, rules_dir=self.roots.rules, grace_state_dir=self.roots.state,
            grace_service_dir=self.roots.services, apply_script_dir=self.roots.scripts,
        )

    def install(self, method, data=DISPLAY, connector=PORT, **kwargs):
        options = self.options(method)
        if method == "firmware":
            options["grace_service_dir"] = self.roots.services
        options.update(kwargs)
        function = {
            "firmware": persist.install_firmware_edid,
            "systemd": persist.install_systemd_override,
            "udev": persist.install_udev_override,
        }[method]
        return function(connector, data, confirm=True, **options)

    def remove(self, method, connector=PORT, **kwargs):
        options = self.options(method)
        options.update(kwargs)
        function = {
            "firmware": persist.remove_firmware_edid,
            "systemd": persist.remove_systemd_override,
            "udev": persist.remove_udev_override,
        }[method]
        return function(connector, confirm=True, **options)

    def status(self, connector=PORT, **kwargs):
        return persist.get_persistence_status(
            connector, state_dir=self.roots.state, edid_dir=self.roots.overrides,
            firmware_dir=self.roots.firmware, service_dir=self.roots.services,
            rules_dir=self.roots.rules, **kwargs,
        )

    def reboot(self, installation, *, rehearse=False):
        self.boot = str(uuid.uuid4())
        return persist.run_grace_revert(
            PORT, state_dir=self.roots.state, installation_id=installation.installation_id, rehearse=rehearse,
        )

    def rehearse(self, method="systemd"):
        return persist.install_grace_rehearsal_unit(
            PORT, method=method, confirm=True, state_dir=self.roots.state,
            service_dir=self.roots.services, rehearsal_marker_dir=self.roots.rehearsal,
        )
