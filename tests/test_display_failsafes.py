"""Comprehensive verification of the 10-part display failsafe architecture."""

from __future__ import annotations

import json
import os
import signal
import struct
import subprocess
import sys
import time
import uuid
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest

from edid_wizard import (
    _bootloader_backends,
    _live_guard,
    _modeset,
    _ostree_backends,
    _quarantine,
    _relight,
    _signal,
    _uki_backends,
    _watchdog,
    cli,
    diagnostics,
    persist,
    system,
)
from edid_wizard._boot_files import BootFiles
from edid_wizard._errors import BootloaderInvocationError, PersistError
from edid_wizard._platform_contract import OSTREE_MARKER_PATH, SECURE_BOOT_GUID
from edid_wizard.modifier import set_detailed_timing, set_max_frl_rate
from edid_wizard.parser import parse_edid
from edid_wizard.persist import grace
from edid_wizard.persist._paths import Paths
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant


class _FakeDrmEnv:
    """Minimal isolated sysfs + debugfs pair for testing live failsafes."""

    def __init__(self, root: Path, connectors: tuple[str, ...] = (PORT,), *, driver: str = "amdgpu") -> None:
        self.root = root
        self.drm = root / "drm"
        self.debug = root / "debug"
        self.backups = root / "backups"
        self.drm.mkdir(parents=True)
        self.debug.mkdir(parents=True)
        self.driver_target = root / "drivers" / driver
        self.driver_target.mkdir(parents=True)
        self.connectors: dict[str, dict[str, Path]] = {}
        self.native: dict[str, bytes] = {}
        self.reprobe_returns_empty: set[str] = set()
        self.force_link_bad: set[str] = set()
        for name in connectors:
            card = name.split("-", 1)[0]
            card_num = card.removeprefix("card")
            suffix = name.split("-", 1)[1]
            driver_link = self.drm / card / "device" / "driver"
            if not driver_link.exists() and not driver_link.is_symlink():
                driver_link.parent.mkdir(parents=True, exist_ok=True)
                driver_link.symlink_to(self.driver_target)
            conn_dir = self.drm / name
            conn_dir.mkdir(parents=True)
            dbg_dir = self.debug / card_num / suffix
            dbg_dir.mkdir(parents=True)
            nodes = {
                "edid": conn_dir / "edid",
                "status": conn_dir / "status",
                "enabled": conn_dir / "enabled",
                "dpms": conn_dir / "dpms",
                "modes": conn_dir / "modes",
                "link_status": conn_dir / "link_status",
                "override": dbg_dir / "edid_override",
                "force": dbg_dir / "force",
            }
            nodes["edid"].write_bytes(DISPLAY)
            nodes["status"].write_bytes(b"connected\n")
            nodes["enabled"].write_bytes(b"enabled\n")
            nodes["dpms"].write_bytes(b"On\n")
            nodes["modes"].write_bytes(b"3840x2160\n1920x1080\n")
            nodes["link_status"].write_bytes(b"Good\n")
            nodes["override"].write_bytes(b"")
            nodes["force"].write_bytes(b"unspecified\n")
            self.connectors[name] = nodes
            self.native[name] = DISPLAY

    def install_detect_hook(self, monkeypatch: pytest.MonkeyPatch) -> None:
        real_write = os.write
        status_inodes = {
            (nodes["status"].stat().st_dev, nodes["status"].stat().st_ino): name
            for name, nodes in self.connectors.items()
        }
        override_inodes = {
            (nodes["override"].stat().st_dev, nodes["override"].stat().st_ino): name
            for name, nodes in self.connectors.items()
        }

        def fake_write(fd: int, data: bytes) -> int:
            st = os.fstat(fd)
            ident = (st.st_dev, st.st_ino)
            if ident in override_inodes:
                name = override_inodes[ident]
                nodes = self.connectors[name]
                if data == b"reset":
                    nodes["override"].write_bytes(b"")
                else:
                    nodes["override"].write_bytes(data)
                return len(data)
            if ident in status_inodes and data == b"detect\n":
                name = status_inodes[ident]
                nodes = self.connectors[name]
                slot = nodes["override"].read_bytes()
                if slot:
                    nodes["edid"].write_bytes(slot)
                    if name in self.force_link_bad and slot != self.native[name]:
                        nodes["link_status"].write_bytes(b"Bad\n")
                    else:
                        nodes["link_status"].write_bytes(b"Good\n")
                elif name in self.reprobe_returns_empty:
                    nodes["edid"].write_bytes(b"")
                else:
                    nodes["edid"].write_bytes(self.native[name])
                    nodes["link_status"].write_bytes(b"Good\n")
                return len(data)
            return real_write(fd, data)

        monkeypatch.setattr(os, "write", fake_write)
        monkeypatch.setattr(system, "require_root", lambda _op: None)
        monkeypatch.setattr(system, "_REPROBE_TIMEOUT", 0.15)


# ===========================================================================
# Part 1 — Safe-by-default supervised live writes & single-head lockout guard
# ===========================================================================


class TestPart1SafeDefaultWriteAndSingleHeadGuard:
    def test_connected_and_single_active_display_helpers(self, tmp_path):
        env = _FakeDrmEnv(tmp_path, (PORT, "card0-DP-1"))
        assert system.connected_drm_connectors(drm_base=str(env.drm)) == ["card0-DP-1", PORT]
        assert not system.is_single_active_display(PORT, drm_base=str(env.drm))
        env.connectors["card0-DP-1"]["status"].write_bytes(b"disconnected\n")
        assert system.connected_drm_connectors(drm_base=str(env.drm)) == [PORT]
        assert system.is_single_active_display(PORT, drm_base=str(env.drm))

    def test_independent_control_session_and_single_display_guard(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/pts/0")
        assert not system.has_independent_control_session(environ={})
        assert system.has_independent_control_session(environ={"SSH_CONNECTION": "10.0.0.1 50000 10.0.0.2 22"})
        monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/ttyS0")
        assert system.has_independent_control_session(environ={})

        monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/pts/0")
        with pytest.raises(ValueError, match="only connected active display"):
            system.check_unsupervised_single_display(PORT, drm_base=str(env.drm), environ={})
        # Override or SSH permits the operation.
        system.check_unsupervised_single_display(PORT, allow_override=True, drm_base=str(env.drm), environ={})
        system.check_unsupervised_single_display(
            PORT, drm_base=str(env.drm), environ={"SSH_TTY": "/dev/pts/1"},
        )

    def test_cli_write_defaults_to_15s_trial_and_guards_no_trial(self, tmp_path, monkeypatch, capsys):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        candidate = display_variant()
        cand_file = tmp_path / "cand.bin"
        cand_file.write_bytes(candidate)
        witness_dir = tmp_path / "state"
        monkeypatch.setattr(system, "_DRM", str(env.drm))
        monkeypatch.setattr(system, "_DEFAULT_BACKUP_DIR", str(env.backups))
        monkeypatch.setattr(system, "read_edid_from_drm", partial(system.read_edid_from_drm, drm_base=str(env.drm)))
        monkeypatch.setattr(
            system,
            "override_status",
            partial(system.override_status, drm_base=str(env.drm), debug_base=str(env.debug)),
        )
        monkeypatch.setattr(system, "list_drm_connectors", partial(system.list_drm_connectors, drm_base=str(env.drm)))
        monkeypatch.setattr(system, "connector_connected", partial(system.connector_connected, drm_base=str(env.drm)))
        monkeypatch.setattr(
            system, "inspect_connector_driver", partial(system.inspect_connector_driver, drm_base=str(env.drm)),
        )
        monkeypatch.setattr(
            system, "check_unsupervised_single_display",
            partial(system.check_unsupervised_single_display, drm_base=str(env.drm)),
        )
        monkeypatch.setattr(
            system, "validate_connector_candidate",
            partial(system.validate_connector_candidate, drm_base=str(env.drm)),
        )
        monkeypatch.setattr(
            system, "validate_driver_capacity", partial(system.validate_driver_capacity, drm_base=str(env.drm)),
        )
        monkeypatch.setattr(
            system, "write_trial",
            partial(system.write_trial, drm_base=str(env.drm), debug_base=str(env.debug)),
        )
        monkeypatch.setattr(
            system, "write_edid_to_drm",
            partial(system.write_edid_to_drm, drm_base=str(env.drm), debug_base=str(env.debug)),
        )
        monkeypatch.setattr(
            _quarantine, "check_not_quarantined",
            partial(_quarantine.check_not_quarantined, drm_base=str(env.drm)),
        )
        monkeypatch.setattr(persist, "record_live_trial_witness", partial(
            persist.record_live_trial_witness, state_dir=str(witness_dir), current_boot=str(uuid.uuid4()),
        ))
        monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/pts/0")
        for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            monkeypatch.delenv(key, raising=False)

        # Dry run defaults to 15s KEEP supervised trial.
        assert cli.main(["write", PORT, str(cand_file), "--dry-run"]) == 0
        out = capsys.readouterr().out
        assert "15 seconds" in out and "'KEEP'" in out

        # --no-trial on sole local display without SSH is refused before touching hardware.
        assert cli.main(["write", PORT, str(cand_file), "--no-trial", "--dry-run"]) != 0
        assert "only connected active display" in capsys.readouterr().err

        # Flag conflicts are refused cleanly.
        assert cli.main(["write", PORT, str(cand_file), "--no-trial", "--grace", "10", "--dry-run"]) == 64
        assert cli.main(["write", PORT, str(cand_file), "--no-trial", "--stage", "--dry-run"]) == 64
        assert cli.main(["write", PORT, str(cand_file), "--allow-single-display-unsupervised", "--dry-run"]) == 64
        capsys.readouterr()

        # Default live write prompts for 15s KEEP and records live-trial witness on confirmation.
        fake_tty = Mock(isatty=Mock(return_value=True))
        monkeypatch.setattr(sys, "stdin", fake_tty)
        seen_prompt: list[tuple[float, str]] = []

        def fake_await(secs: float, word: str) -> bool:
            seen_prompt.append((secs, word))
            return True

        monkeypatch.setattr(system, "await_confirmation", fake_await)
        assert cli.main(["write", PORT, str(cand_file), "--confirm"]) == 0
        assert seen_prompt == [(15, "KEEP")]
        assert env.connectors[PORT]["edid"].read_bytes() == candidate
        assert any(witness_dir.glob("verified-live-*.witness"))

        # Explicit --no-trial --allow-single-display-unsupervised applies without prompting.
        env.connectors[PORT]["override"].write_bytes(b"")
        env.connectors[PORT]["edid"].write_bytes(DISPLAY)
        seen_prompt.clear()
        assert cli.main([
            "write", PORT, str(cand_file), "--no-trial", "--allow-single-display-unsupervised", "--confirm",
        ]) == 0
        assert seen_prompt == []


# ===========================================================================
# Part 2 — Safe-by-default persistence & live-trial confirmation witness
# ===========================================================================


class TestPart2SafeDefaultPersistAndWitness:
    def test_live_trial_witness_roundtrip_and_boot_binding(self, tmp_path, monkeypatch):
        cand = display_variant()
        boot1 = str(uuid.uuid4())
        boot2 = str(uuid.uuid4())
        state_dir = str(tmp_path / "state")
        assert not persist.has_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot=boot1)
        assert persist.record_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot=boot1)
        assert persist.has_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot=boot1)
        # Different boot, candidate, or original invalidates the witness.
        assert not persist.has_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot=boot2)
        assert not persist.has_live_trial_witness(
            PORT, DISPLAY, display_variant(2), state_dir=state_dir, current_boot=boot1,
        )
        # Invalid boot ID is rejected cleanly.
        assert not persist.record_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot="bad")
        assert not persist.has_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot="bad")
        # Witness filename is invisible to _state_entries / list_installations.
        assert persist.list_installations(state_dir=state_dir) == []

    def test_require_permanent_persist_safety_enforcement(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        cand = display_variant()
        boot = str(uuid.uuid4())
        state_dir = str(tmp_path / "state")
        monkeypatch.setattr(persist, "_current_boot_id", lambda: boot)
        monkeypatch.setattr(os, "ttyname", lambda fd: "/dev/pts/0")
        for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            monkeypatch.delenv(key, raising=False)

        with pytest.raises(ValueError, match="without a confirmed live display trial"):
            persist.require_permanent_persist_safety(PORT, DISPLAY, cand, state_dir=state_dir, drm_base=str(env.drm))

        # --allow-untested still blocks on sole local display without SSH/override.
        with pytest.raises(ValueError, match="only connected active display"):
            persist.require_permanent_persist_safety(
                PORT, DISPLAY, cand, allow_untested=True, state_dir=state_dir, drm_base=str(env.drm),
            )

        # Explicit single-display override passes.
        persist.require_permanent_persist_safety(
            PORT, DISPLAY, cand, allow_untested=True, allow_single_display_unsupervised=True,
            state_dir=state_dir, drm_base=str(env.drm),
        )

        # Confirmed live witness satisfies permanent safety with zero overrides.
        assert persist.record_live_trial_witness(PORT, DISPLAY, cand, state_dir=state_dir, current_boot=boot)
        persist.require_permanent_persist_safety(PORT, DISPLAY, cand, state_dir=state_dir, drm_base=str(env.drm))

    def test_cli_persist_defaults_to_grace_and_oneshot_without_systemd(self, tmp_path, monkeypatch, capsys):
        lab = Lab(tmp_path, monkeypatch)
        cand = display_variant()
        cand_file = tmp_path / "cand.bin"
        cand_file.write_bytes(cand)
        local_paths = partial(Paths, **vars(lab.roots))
        monkeypatch.setattr("edid_wizard.persist._paths.Paths", local_paths)
        monkeypatch.setattr("edid_wizard._cli_persist.Paths", local_paths)
        monkeypatch.setattr(system, "read_edid_from_drm", lambda _c: DISPLAY)
        monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
        monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
        monkeypatch.setattr(persist, "install_systemd_override", partial(
            persist.install_systemd_override, **lab.options("systemd"), grace_script_dir=lab.roots.scripts,
        ))
        monkeypatch.setattr(persist, "install_udev_override", partial(
            persist.install_udev_override, **lab.options("udev"),
        ))

        # Default systemd persist arms --grace automatically.
        assert cli.main(["persist", PORT, str(cand_file), "--method", "systemd", "--confirm"]) == 0
        status = lab.status()
        assert status["pending_confirmation"] is True and status["installed_method"] == "systemd"
        assert persist.remove_systemd_override(
            PORT, confirm=True, expected_installation_id=status["installation_id"], **lab.options("systemd"),
        )

        # Without systemd, unflagged udev persist refuses instead of running an uncountdowned live write.
        capsys.readouterr()
        monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
        assert cli.main(["persist", PORT, str(cand_file), "--method", "udev", "--dry-run"]) == 64
        err_text = capsys.readouterr().err
        assert "--oneshot" in err_text and "--no-grace" in err_text
        assert cli.main(["persist", PORT, str(cand_file), "--method", "udev", "--oneshot", "--dry-run"]) == 0
        assert "udev trial" in capsys.readouterr().out.lower()

        # Flag conflict checks.
        assert cli.main(["persist", PORT, str(cand_file), "--no-grace", "--grace", "--dry-run"]) == 64
        assert cli.main(["persist", PORT, str(cand_file), "--no-grace", "--rehearse", "--dry-run"]) == 64
        assert cli.main(["persist", PORT, str(cand_file), "--allow-untested", "--dry-run"]) == 64
        capsys.readouterr()

        # --no-grace refused without live witness, then accepted once witness is recorded.
        assert cli.main(["persist", PORT, str(cand_file), "--method", "systemd", "--no-grace", "--dry-run"]) != 0
        assert "confirmed live display trial" in capsys.readouterr().err
        assert persist.record_live_trial_witness(PORT, DISPLAY, cand, state_dir=lab.roots.state, current_boot=lab.boot)
        assert cli.main(["persist", PORT, str(cand_file), "--method", "systemd", "--no-grace", "--confirm"]) == 0
        assert lab.status()["pending_confirmation"] is False

    def test_web_api_persist_defaults_to_grace_and_blocks_untested_permanent(self, tmp_path, monkeypatch):
        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app
        from tests.web_helpers import authenticated_client, device_delivery

        lab = Lab(tmp_path, monkeypatch)
        local_paths = partial(Paths, **vars(lab.roots))
        monkeypatch.setattr("edid_wizard.persist._paths.Paths", local_paths)
        monkeypatch.setattr(system, "read_edid_from_drm", lambda _c: DISPLAY)
        monkeypatch.setattr(system, "list_drm_connectors", lambda: [PORT])
        monkeypatch.setattr(system, "require_root", lambda _op: None)
        monkeypatch.setattr(persist, "preflight_candidate", partial(persist.preflight_candidate, roots=lab.roots))
        client = authenticated_client(create_app())
        packet = {**device_delivery(client, monkeypatch, DISPLAY), "method": "systemd"}

        # Omitting grace and oneshot defaults to grace=True.
        plan = client.post("/api/persist", json={**packet, "dry_run": True, "confirm": False})
        assert plan.status_code == 200 and plan.json["grace"] is True and plan.json["oneshot"] is False

        # Explicit permanent (grace=False, oneshot=False) without live witness is refused (400).
        denied = client.post("/api/persist", json={
            **packet, "dry_run": True, "confirm": False, "grace": False, "oneshot": False,
        })
        assert denied.status_code == 400 and "live display trial" in denied.json["error"]


# ===========================================================================
# Part 3 — Out-of-process dead-man trial watchdog surviving SIGKILL
# ===========================================================================


class TestPart3OutOfProcessDeadManWatchdog:
    def test_watchdog_restores_override_after_owner_sigkill(self, tmp_path):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        cand = display_variant()
        # Create a real validated snapshot pointing at env's override endpoint.
        backup = tmp_path / "backups" / f"{PORT}_snap.bin"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(DISPLAY)
        ov_stat = env.connectors[PORT]["override"].stat()
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, DISPLAY, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=False,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))

        # Spawn a dummy owner subprocess that holds an exclusive flock on edid_override.
        owner_code = (
            "import fcntl, os, sys, time\n"
            "fd = os.open(sys.argv[1], os.O_RDWR)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "os.write(fd, bytes.fromhex(sys.argv[2]))\n"
            "open(sys.argv[3], 'w').write('locked')\n"
            "time.sleep(60)\n"
        )
        locked_flag = tmp_path / "owner.locked"
        owner = subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", owner_code, str(env.connectors[PORT]["override"]), cand.hex(),
             str(locked_flag)],
        )
        try:
            deadline = time.monotonic() + 5.0
            while not locked_flag.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            assert locked_flag.exists()
            assert env.connectors[PORT]["override"].read_bytes() == cand

            # Write armed watchdog state bound to that owner PID + starttime.
            wd_dir = tmp_path / "watchdogs"
            wd_dir.mkdir()
            state_file = wd_dir / "trial-sigkill.state"
            ready_file = wd_dir / "trial-sigkill.ready"
            payload = {
                "trial_id": "sigkill",
                "auth_token": "tok",
                "owner_pid": owner.pid,
                "owner_start_ticks": _watchdog._process_start_ticks(owner.pid),
                "deadline_monotonic": time.monotonic() + 30.0,
                "drm_base": str(env.drm),
                "debug_base": str(env.debug),
                "snapshots": [str(backup)],
                "pre_trial_state": None,
                "state": "armed",
            }
            state_file.write_text(json.dumps(payload), encoding="utf-8")

            # Launch the real out-of-process watchdog daemon using current PYTHONPATH.
            wd_env = dict(os.environ)
            wd_env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
            wd_proc = subprocess.Popen(
                [sys.executable, "-B", "-m", "edid_wizard", "_trial-watchdog", str(state_file)],
                env=wd_env,
            )
            try:
                wait_ready = time.monotonic() + 5.0
                while not ready_file.exists() and time.monotonic() < wait_ready:
                    time.sleep(0.02)
                assert ready_file.exists()

                # SIGKILL the owner process — kernel releases flock immediately; watchdog must recover!
                os.kill(owner.pid, signal.SIGKILL)
                owner.wait(timeout=5.0)
                assert wd_proc.wait(timeout=10.0) == 0
                assert env.connectors[PORT]["override"].read_bytes() == DISPLAY
                assert not state_file.exists() and not ready_file.exists()
            finally:
                if wd_proc.poll() is None:
                    wd_proc.kill()
        finally:
            if owner.poll() is None:
                owner.kill()

    def test_watchdog_in_process_rollback_and_cli_entry(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        backup = tmp_path / "backups" / f"{PORT}_snap.bin"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(DISPLAY)
        ov_stat = env.connectors[PORT]["override"].stat()
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, None, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=True,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))
        qdir = tmp_path / "quarantine"
        monkeypatch.setattr(_quarantine, "_resolve_dir", lambda _drm, q: Path(q) if q else qdir)

        payload = {
            "trial_id": "inproc",
            "auth_token": "tok",
            "owner_pid": os.getpid(),
            "owner_start_ticks": _watchdog._process_start_ticks(os.getpid()),
            "deadline_monotonic": time.monotonic() + 30.0,
            "drm_base": str(env.drm),
            "debug_base": str(env.debug),
            "snapshots": [str(backup)],
            "pre_trial_state": _relight.serialize_pre_trial_state(
                _relight.capture_pre_trial_state([PORT], drm_base=str(env.drm)),
            ),
            "state": "armed",
        }
        _watchdog._execute_watchdog_rollback(payload)
        assert env.connectors[PORT]["override"].read_bytes() == b""
        assert env.connectors[PORT]["edid"].read_bytes() == DISPLAY
        assert any(qdir.glob("*.quarantine"))

        # Cover hidden CLI entry point `_trial-watchdog` in-process cleanly.
        committed = tmp_path / "committed.state"
        committed.write_text(json.dumps({**payload, "state": "committed"}), encoding="utf-8")
        assert cli.main(["_trial-watchdog", str(committed)]) == 0

    def test_watchdog_arm_commit_disarm_and_error_paths(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        snap = system.OverrideSnapshot(PORT, DISPLAY, None, tmp_path / "b.bin", display_variant(), activate=True)

        # Non-host drm_base without explicit watchdog_dir is a clean no-op handle.
        noop = _watchdog.arm_trial_watchdog([snap], drm_base=str(env.drm))
        assert not noop.active
        noop.commit()
        noop.disarm_reverted()

        # Custom launcher writing .ready proves arm -> commit and arm -> disarm_reverted.
        def fake_launcher(state_path: Path, _tid: str, _use_systemd: bool) -> None:
            state_path.with_suffix(".ready").write_text("123\n", encoding="ascii")

        handle = _watchdog.arm_trial_watchdog(
            [snap], drm_base=str(env.drm), watchdog_dir=str(tmp_path / "wd"), launcher=fake_launcher,
        )
        assert handle.active and handle.state_path is not None
        handle.commit()
        assert not handle.active and json.loads(handle.state_path.read_text())["state"] == "committed"

        handle2 = _watchdog.arm_trial_watchdog(
            [snap], drm_base=str(env.drm), watchdog_dir=str(tmp_path / "wd"), launcher=fake_launcher,
        )
        handle2.disarm_reverted()
        assert handle2.state_path is not None and json.loads(handle2.state_path.read_text())["state"] == "reverted"

        # Watchdog daemon exits 0 cleanly when state is already committed, and 1 when missing.
        assert _watchdog.run_watchdog_daemon(str(handle.state_path), poll_interval=0.01) == 0
        assert _watchdog.run_watchdog_daemon(str(tmp_path / "missing.state")) == 1

        # Failing launcher aborts before writing hardware.
        with pytest.raises(OSError, match="could not start"):
            _watchdog.arm_trial_watchdog(
                [snap], drm_base=str(env.drm), watchdog_dir=str(tmp_path / "wd"),
                launcher=Mock(side_effect=OSError("boom")),
            )

        # Ready timeout aborts cleanly.
        monkeypatch.setattr(_watchdog, "_ARM_TIMEOUT", 0.05)
        with pytest.raises(OSError, match="did not become ready"):
            _watchdog.arm_trial_watchdog(
                [snap], drm_base=str(env.drm), watchdog_dir=str(tmp_path / "wd"),
                launcher=lambda _p, _t, _s: None,
            )

        # Default launcher systemd-run branch, systemd-run error fallback, and Popen branch.
        calls: list[list[str]] = []
        monkeypatch.setattr(_watchdog.shutil, "which", lambda _n: "/usr/bin/systemd-run")
        monkeypatch.setattr(
            _watchdog.subprocess, "run",
            lambda cmd, **kw: (calls.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
        )
        _watchdog._default_launcher(tmp_path / "x.state", "abc", True)
        assert calls and "systemd-run" in calls[0][0] and "--no-block" in calls[0]
        popen_calls: list[list[str]] = []
        monkeypatch.setattr(_watchdog.subprocess, "Popen", lambda cmd, **kw: popen_calls.append(cmd))
        _watchdog._default_launcher(tmp_path / "x.state", "abc", False)
        assert popen_calls and "run_watchdog_daemon" in " ".join(popen_calls[0])
        monkeypatch.setattr(_watchdog.subprocess, "run", Mock(side_effect=OSError("bus unavailable")))
        _watchdog._default_launcher(tmp_path / "x.state", "abc", True)
        assert len(popen_calls) == 2

        # Hung owner expiry triggers _terminate_hung_owner and rollback.
        assert not _watchdog._owner_alive(0, None)
        assert not _watchdog._owner_alive(999_999_999, None)
        killed: list[tuple[int, int]] = []
        alive_state = [True, True, False]
        monkeypatch.setattr(_watchdog, "_owner_alive", lambda _p, _t: alive_state.pop(0) if alive_state else False)
        monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
        monkeypatch.setattr(time, "sleep", lambda _s: None)
        _watchdog._terminate_hung_owner(4242, "100")
        assert killed == [(4242, signal.SIGTERM)]


# ===========================================================================
# Part 4 & Part 10 — Pre-trial desktop snapshot, relight ladder & quiescent reset
# ===========================================================================


class TestPart4RelightAndQuiescentReset:
    def test_layout_capture_serialization_restore_and_escalating_relight(self, tmp_path):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        home = tmp_path / "home"
        monitors = home / ".config" / "monitors.xml"
        monitors.parent.mkdir(parents=True)
        monitors.write_bytes(b"<monitors>original</monitors>")
        kscreen = home / ".local" / "share" / "kscreen"
        kscreen.mkdir(parents=True)
        ks_existing = kscreen / "orig-cfg"
        ks_existing.write_bytes(b'{"id":"orig"}')

        state = _relight.capture_pre_trial_state([PORT], drm_base=str(env.drm), session_homes=[home])
        roundtrip = _relight.deserialize_pre_trial_state(_relight.serialize_pre_trial_state(state))
        assert roundtrip is not None and roundtrip.kms[PORT].enabled == "enabled"
        assert _relight.deserialize_pre_trial_state("invalid") is None

        # Simulate compositor poisoning monitors.xml + writing new broken kscreen entry + disabling output.
        monitors.write_bytes(b"<monitors>broken</monitors>")
        poison_ks = kscreen / "trial-broken"
        poison_ks.write_bytes(b'{"enabled":false}')
        env.connectors[PORT]["enabled"].write_bytes(b"disabled\n")
        env.connectors[PORT]["dpms"].write_bytes(b"Off\n")
        env.connectors[PORT]["link_status"].write_bytes(b"Bad\n")

        invoked: list[list[str]] = []

        def fake_runner(cmd: list[str], _timeout: float) -> subprocess.CompletedProcess[str]:
            invoked.append(cmd)
            stdout = "2\n" if cmd[0] == "fgconsole" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        actions = _relight.recover_display_output(
            PORT,
            roundtrip,
            drm_base=str(env.drm),
            link_wedged=True,
            quiescent_seconds=0.0,
            runner=fake_runner,
            which=lambda name: f"/usr/bin/{name}",
        )
        assert monitors.read_bytes() == b"<monitors>original</monitors>"
        assert not poison_ks.exists()
        assert "restored_layout:monitors.xml" in actions
        assert "removed_trial_layout:trial-broken" in actions
        assert "quiescent_sway_dpms_off" in actions
        assert "relight_kscreen" in actions and "relight_xrandr" in actions
        assert "vt_bounce:2->1->2" in actions
        assert any(cmd[0] == "chvt" and cmd[1] == "1" for cmd in invoked)
        assert any(cmd[0] == "chvt" and cmd[1] == "2" for cmd in invoked)
        # Cover real subprocess runner helper directly.
        completed = _relight._default_runner([sys.executable, "-c", "pass"], 5.0)
        assert completed.returncode == 0
        # No-op path when display is already healthy and not wedged.
        env.connectors[PORT]["enabled"].write_bytes(b"enabled\n")
        env.connectors[PORT]["dpms"].write_bytes(b"On\n")
        env.connectors[PORT]["link_status"].write_bytes(b"Good\n")
        assert _relight.recover_display_output(
            PORT, roundtrip, drm_base=str(env.drm), link_wedged=False, runner=fake_runner, which=lambda _: None,
        ) == []


# ===========================================================================
# Part 5 & Part 6 — Boot self-healing, Tier-2 quarantine, deadline & Boot-2 firmware
# ===========================================================================


class TestParts5And6BootRecoveryAndFirmwareGrace:
    def test_journal_unwind_and_tier2_emergency_quarantine_to_native(self, tmp_path, monkeypatch):
        lab = Lab(tmp_path, monkeypatch)
        env = _FakeDrmEnv(tmp_path / "hw", (PORT,))
        env.install_detect_hook(monkeypatch)
        monkeypatch.setattr(system, "connector_connected", lambda _c, **_kw: True)
        cand = display_variant()
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)

        res = lab.install("systemd", cand, install_grace=True)
        # Advance to Boot 1 (test boot) then Boot 2 (revert boot).
        lab.boot = str(uuid.uuid4())
        assert persist.run_grace_revert(
            PORT, state_dir=lab.roots.state, installation_id=res.installation_id,
        ) == "record-test-boot"

        # Leave a stale interrupted connector journal AND corrupt the backup archive so Tier-1 fails.
        stale_file = Path(lab.roots.overrides) / "stale-tmp.bin"
        stale_file.write_bytes(b"partial")
        lab.roots.journal(PORT).write_bytes(json.dumps({
            "connector": PORT, "method": "systemd", "files": {str(stale_file): None},
        }).encode("utf-8"))
        Path(res.backup_path).write_bytes(b"corrupted-archive")

        lab.boot = str(uuid.uuid4())
        # Without emergency_fallback (S14 unit contract), Tier-1 raises PersistError.
        with pytest.raises(PersistError):
            persist.run_grace_revert(
                PORT, state_dir=lab.roots.state, installation_id=res.installation_id, emergency_fallback=False,
            )

        # With emergency_fallback=True (unattended boot service), journal unwinds + Tier-2 quarantines to native!
        outcome = persist.run_grace_revert(
            PORT,
            state_dir=lab.roots.state,
            installation_id=res.installation_id,
            emergency_fallback=True,
            drm_base=str(env.drm),
            debug_base=str(env.debug),
        )
        assert outcome == "quarantined-to-native"
        assert not stale_file.exists()
        assert not lab.roots.journal(PORT).exists()
        assert not lab.roots.record(PORT).exists()
        qdir = Path(lab.roots.state) / f"quarantined-{PORT}-{res.installation_id}"
        assert qdir.is_dir() and (qdir / "reason.txt").is_file()
        assert env.connectors[PORT]["override"].read_bytes() == b""
        assert env.connectors[PORT]["edid"].read_bytes() == DISPLAY

    def test_forced_connector_still_clears_slot_on_live_rollback(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        with pytest.raises(system.OverrideRollbackError), system.write_trial(
            PORT, cand, confirm=True, activate=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            # Connector becomes forced mid-trial so detect cannot run during rollback.
            env.connectors[PORT]["force"].write_bytes(b"on\n")
        # Even though detect was blocked by force=on, the trial slot itself was cleared!
        assert env.connectors[PORT]["override"].read_bytes() == b""

    def test_boot1_deadline_timer_and_boot2_firmware_live_push_and_reboot(self, tmp_path, monkeypatch):
        lab = Lab(tmp_path, monkeypatch)
        env = _FakeDrmEnv(tmp_path / "hw", (PORT,))
        env.install_detect_hook(monkeypatch)
        monkeypatch.setattr(system, "connector_connected", lambda _c, **_kw: True)
        cand = display_variant()

        # Verify render_grace_unit includes --emergency-fallback for real trials and omits it for rehearsals.
        unit = persist.render_grace_unit(PORT, installation_id="a" * 32)
        assert "--emergency-fallback" in unit
        reh_unit = persist.render_grace_unit(PORT, rehearse=True, installation_id="a" * 32)
        assert "--emergency-fallback" not in reh_unit

        # Verify deadline helper arming / cancelling / env parsing.
        armed_cmds: list[list[str]] = []
        monkeypatch.setenv("EDID_WIZARD_GRACE_DEADLINE_SEC", "90")
        assert grace._arm_grace_deadline_timer(
            PORT, "a" * 32, lab.roots.state,
            runner=lambda cmd: (armed_cmds.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1],
        )
        assert armed_cmds and "--on-active=30s" in armed_cmds[0] and "_grace-deadline" in armed_cmds[0]
        assert grace._cancel_grace_deadline_timer(
            PORT, runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
        )
        monkeypatch.setenv("EDID_WIZARD_GRACE_DEADLINE_SEC", "0")
        assert not grace._arm_grace_deadline_timer(PORT, "a" * 32, lab.roots.state)
        monkeypatch.delenv("EDID_WIZARD_GRACE_DEADLINE_SEC")

        # Install firmware grace trial.
        res = lab.install("firmware", cand, install_grace=True)
        lab.boot = str(uuid.uuid4())
        assert persist.run_grace_revert(
            PORT, state_dir=lab.roots.state, installation_id=res.installation_id, emergency_fallback=True,
        ) == "record-test-boot"

        # Firing _grace-deadline on unconfirmed Boot 1 triggers reboot once and skips duplicate triggers.
        reboots: list[str] = []
        assert grace.run_grace_deadline(
            PORT, installation_id=res.installation_id, state_dir=lab.roots.state,
            reboot_runner=lambda: reboots.append("reboot"),
        ) == "reboot-triggered"
        assert reboots == ["reboot"]
        assert grace.run_grace_deadline(
            PORT, installation_id=res.installation_id, state_dir=lab.roots.state,
            reboot_runner=lambda: reboots.append("reboot2"),
        ) == "already-rebooted"

        # Boot 2 firmware recovery pushes safe baseline EDID live into debugfs immediately.
        lab.boot = str(uuid.uuid4())
        env.connectors[PORT]["edid"].write_bytes(cand)
        assert persist.run_grace_revert(
            PORT,
            state_dir=lab.roots.state,
            installation_id=res.installation_id,
            emergency_fallback=True,
            drm_base=str(env.drm),
            debug_base=str(env.debug),
            reboot_runner=lambda: reboots.append("boot2-reboot"),
        ) == "reverted"
        assert env.connectors[PORT]["override"].read_bytes() == DISPLAY
        assert env.connectors[PORT]["edid"].read_bytes() == DISPLAY
        assert len(reboots) == 1  # Live debugfs push succeeded, so no extra Boot-2 reboot needed!

        # Deadline after removal is a clean no-op (cover hidden CLI entry point too).
        assert grace.run_grace_deadline(
            PORT, installation_id=res.installation_id, state_dir=lab.roots.state,
        ) == "already-resolved"
        assert cli.main([
            "_grace-deadline", PORT, "--installation-id", res.installation_id, "--state-dir", lab.roots.state,
        ]) == 0

        # When debugfs is unavailable (e.g. lockdown) and firmware mapping is still active on cmdline,
        # Boot-2 firmware recovery triggers one single-shot reboot!
        res2 = lab.install("firmware", cand, install_grace=True)
        lab.boot = str(uuid.uuid4())
        assert persist.run_grace_revert(
            PORT, state_dir=lab.roots.state, installation_id=res2.installation_id, emergency_fallback=True,
        ) == "record-test-boot"
        lab.boot = str(uuid.uuid4())
        monkeypatch.setattr(system, "apply_emergency_baseline_edid", lambda *a, **kw: False)
        monkeypatch.setattr("edid_wizard.persist._kernel.running_firmware_mapping", lambda _arg: True)
        assert persist.run_grace_revert(
            PORT,
            state_dir=lab.roots.state,
            installation_id=res2.installation_id,
            emergency_fallback=True,
            drm_base=str(env.drm),
            debug_base=str(env.debug),
            reboot_runner=lambda: reboots.append("boot2-lockdown-reboot"),
        ) == "reverted"
        assert "boot2-lockdown-reboot" in reboots


# ===========================================================================
# Part 7 — Visible non-zero bootloader recovery menu timeout & oneshot helpers
# ===========================================================================


class TestPart7BootloaderVisibleMenuTimeout:
    def test_grub_enforces_visible_timeout_when_hidden_or_zero_and_strips_on_removal(self, tmp_path, monkeypatch):
        defaults = tmp_path / "grub"
        grub_d = tmp_path / "grub.d"
        grub_d.mkdir()
        (grub_d / "10_linux").write_text("#!/bin/sh\n", encoding="utf-8")
        (grub_d / "10_linux").chmod(0o755)
        cfg = tmp_path / "grub.cfg"
        defaults.write_text(
            'GRUB_DEFAULT=saved\nGRUB_TIMEOUT=0\nGRUB_TIMEOUT_STYLE=hidden\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n',
            encoding="utf-8",
        )
        cfg.write_text(
            "### BEGIN /etc/grub.d/10_linux ###\n"
            "menuentry 'Linux' {\n"
            "\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 quiet\n"
            "\tinitrd /boot/initrd.img-6.1\n"
            "}\n"
            "### END /etc/grub.d/10_linux ###\n",
            encoding="utf-8",
        )
        (tmp_path / "grubenv").write_text("# GRUB Environment Block\nsaved_entry=0\n", encoding="utf-8")

        backend = _bootloader_backends.GrubMkconfigBackend(
            grub_default_path=str(defaults), grub_d_dir=str(grub_d), grub_cfg_path=str(cfg),
        )
        monkeypatch.setattr(_bootloader_backends, "_run", lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""))
        arg = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        backend.add_kernel_arg(arg)
        after_add = defaults.read_text(encoding="utf-8")
        assert _bootloader_backends._GRUB_MENU_BEGIN in after_add
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in after_add

        # One-shot GRUB helper checks GRUB_DEFAULT=saved + grub-reboot.
        monkeypatch.setattr(
            _bootloader_backends._subproc, "find_executable",
            lambda n: "/usr/sbin/grub-reboot" if n == "grub-reboot" else None,
        )
        assert backend.supports_oneshot_entry() is True
        assert backend.arm_oneshot_recovery("Recovery") is True

        # Update generated grub.cfg to match before removing arg.
        cfg.write_text(
            "### BEGIN /etc/grub.d/10_linux ###\n"
            "menuentry 'Linux' {\n"
            f"\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 {arg} quiet\n"
            "\tinitrd /boot/initrd.img-6.1\n"
            "}\n"
            "### END /etc/grub.d/10_linux ###\n",
            encoding="utf-8",
        )
        backend.remove_kernel_arg(arg)
        after_remove = defaults.read_text(encoding="utf-8")
        assert _bootloader_backends._GRUB_MENU_BEGIN not in after_remove
        assert "GRUB_TIMEOUT=0\nGRUB_TIMEOUT_STYLE=hidden" in after_remove

        # Short positive visible timeout (< 10 s) is raised to 10 s and stripped on removal.
        defaults.write_text('GRUB_TIMEOUT=7\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
        cfg.write_text(
            "### BEGIN /etc/grub.d/10_linux ###\n"
            "menuentry 'Linux' {\n"
            "\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 quiet\n"
            "\tinitrd /boot/initrd.img-6.1\n"
            "}\n"
            "### END /etc/grub.d/10_linux ###\n",
            encoding="utf-8",
        )
        backend.add_kernel_arg(arg)
        raised = defaults.read_text(encoding="utf-8")
        assert _bootloader_backends._GRUB_MENU_BEGIN in raised
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in raised
        cfg.write_text(
            "### BEGIN /etc/grub.d/10_linux ###\n"
            "menuentry 'Linux' {\n"
            f"\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 {arg} quiet\n"
            "\tinitrd /boot/initrd.img-6.1\n"
            "}\n"
            "### END /etc/grub.d/10_linux ###\n",
            encoding="utf-8",
        )
        backend.remove_kernel_arg(arg)
        assert _bootloader_backends._GRUB_MENU_BEGIN not in defaults.read_text(encoding="utf-8")

        # Longer (>= 10 s) or indefinite (-1) timeouts are left untouched.
        for kept_timeout in ("GRUB_TIMEOUT=15\n", "GRUB_TIMEOUT=-1\n"):
            defaults.write_text(f'{kept_timeout}GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
            cfg.write_text(
                "### BEGIN /etc/grub.d/10_linux ###\n"
                "menuentry 'Linux' {\n"
                "\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 quiet\n"
                "\tinitrd /boot/initrd.img-6.1\n"
                "}\n"
                "### END /etc/grub.d/10_linux ###\n",
                encoding="utf-8",
            )
            backend.add_kernel_arg(arg)
            assert _bootloader_backends._GRUB_MENU_BEGIN not in defaults.read_text(encoding="utf-8")
            cfg.write_text(
                "### BEGIN /etc/grub.d/10_linux ###\n"
                "menuentry 'Linux' {\n"
                f"\tlinux /boot/vmlinuz-6.1 root=/dev/sda1 {arg} quiet\n"
                "\tinitrd /boot/initrd.img-6.1\n"
                "}\n"
                "### END /etc/grub.d/10_linux ###\n",
                encoding="utf-8",
            )
            backend.remove_kernel_arg(arg)

    def test_systemd_boot_loader_conf_timeout_and_oneshot(self, tmp_path, monkeypatch):
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        loader_conf = tmp_path / "loader" / "loader.conf"
        loader_conf.write_text("default linux.conf\ntimeout 0\n", encoding="utf-8")
        entry = entries / "linux.conf"
        entry.write_text("title Linux\nlinux /vmlinuz\ninitrd /initrd.img\noptions root=/dev/sda1 quiet\n")
        plugin_dir = tmp_path / "kernel" / "install.d"
        plugin_dir.mkdir(parents=True)

        backend = _bootloader_backends.SystemdBootBackend(
            entries_dir=str(entries), kernel_install_dir=str(plugin_dir), selected_entry="linux.conf",
        )
        arg = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        backend.add_kernel_arg(arg)
        backend.install_recovery_entry("drm.edid_firmware=")
        assert _bootloader_backends._LOADER_MENU_BEGIN in loader_conf.read_text(encoding="utf-8")
        assert "timeout 10" in loader_conf.read_text(encoding="utf-8")

        # One-shot bootctl helper.
        monkeypatch.setattr(
            _bootloader_backends._subproc, "find_executable",
            lambda n: "/usr/bin/bootctl" if n == "bootctl" else None,
        )
        monkeypatch.setattr(_bootloader_backends, "_run", lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""))
        assert backend.supports_oneshot_entry() is True
        assert backend.arm_oneshot_recovery("linux-edid-recovery.conf") is True

        backend.remove_kernel_arg(arg)
        backend.remove_recovery_entry()
        assert _bootloader_backends._LOADER_MENU_BEGIN not in loader_conf.read_text(encoding="utf-8")
        assert "timeout 0" in loader_conf.read_text(encoding="utf-8")

        # Short positive timeout (< 10 s) gets raised; >= 10 s and menu-force stay untouched.
        assert _bootloader_backends._loader_needs_visible_menu("timeout 5\n")
        assert not _bootloader_backends._loader_needs_visible_menu("timeout 10\n")
        assert not _bootloader_backends._loader_needs_visible_menu("timeout 15\n")
        assert not _bootloader_backends._loader_needs_visible_menu("timeout menu-force\n")
        assert _bootloader_backends._loader_needs_visible_menu("timeout menu-hidden\n")
        assert _bootloader_backends._loader_needs_visible_menu("")

    def test_grub_needs_visible_menu_and_rewrite_block(self):
        fn = _bootloader_backends._grub_needs_visible_menu
        assert fn("GRUB_HIDDEN_TIMEOUT=3\n")
        assert fn("GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=hidden\n")
        assert fn("GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=countdown\n")
        assert fn("GRUB_TIMEOUT=invalid\n")
        assert not fn('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', min_timeout=1)
        assert fn('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n')
        assert not fn("GRUB_TIMEOUT=-1\n")
        assert fn("GRUB_TIMEOUT=5\n")
        assert not fn("GRUB_TIMEOUT=5\n", min_timeout=1)
        assert fn("GRUB_TIMEOUT=5\n", min_timeout=10)
        assert not fn("GRUB_TIMEOUT=10\n")
        assert not fn("GRUB_TIMEOUT=15\n")

        base = 'GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n'
        raised = _bootloader_backends._rewrite_grub_menu_block(base, active=True, force_visible=False)
        assert _bootloader_backends._GRUB_MENU_BEGIN in raised
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in raised
        assert _bootloader_backends._rewrite_grub_menu_block(raised, active=False, force_visible=False) == base
        forced = _bootloader_backends._rewrite_grub_menu_block(base, active=True, force_visible=True)
        assert _bootloader_backends._GRUB_MENU_BEGIN in forced
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in forced
        assert _bootloader_backends._rewrite_grub_menu_block(forced, active=False, force_visible=True) == base
        for kept in ('GRUB_TIMEOUT=10\n', 'GRUB_TIMEOUT=15\n', 'GRUB_TIMEOUT=-1\n'):
            cfg = kept + 'GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n'
            assert _bootloader_backends._rewrite_grub_menu_block(cfg, active=True, force_visible=False) == cfg

    def test_parse_grubenv_output_and_sync_grubenv_menu(self, tmp_path, monkeypatch):
        parsed = _bootloader_backends._parse_grubenv_output(
            "# GRUB Environment Block\n"
            "\n"
            "no_equals_here\n"
            "=empty_key\n"
            "   =spaces_key\n"
            "  menu_auto_hide =1\n"
            "kernelopts=root=UUID=1234 ro quiet\n"
        )
        assert parsed == {
            "menu_auto_hide": "1",
            "kernelopts": "root=UUID=1234 ro quiet",
        }

        tools = _FakeGrubTools()
        monkeypatch.setattr(_bootloader_backends, "_run", tools)
        saved_key = _bootloader_backends._GRUBENV_SAVED_KEY
        grubenv = tmp_path / "grubenv"

        def run_sync(*, active: bool, path: Path, editenv_bin: str | None) -> tuple[bool, set[Path]]:
            files = BootFiles()
            try:
                result = _bootloader_backends._sync_grubenv_menu(
                    files, active=active, grubenv_path=path, editenv_bin=editenv_bin,
                )
                return result, set(files.saved)
            finally:
                files.finish(restore=False)

        # Missing tool (explicit empty string or shutil.which returning None) is a clean no-op.
        grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
        assert run_sync(active=True, path=grubenv, editenv_bin="") == (False, set())
        monkeypatch.setattr(_bootloader_backends._subproc, "find_executable", lambda _n: None)
        assert run_sync(active=True, path=grubenv, editenv_bin=None) == (False, set())
        assert tools.calls == []

        # Missing grubenv file is a clean no-op.
        missing = tmp_path / "missing-grubenv"
        assert run_sync(active=True, path=missing, editenv_bin="/usr/bin/grub2-editenv") == (False, set())

        # Symlink grubenv is refused.
        link = tmp_path / "link-grubenv"
        link.symlink_to(grubenv)
        with pytest.raises(BootloaderInvocationError, match="symlink"):
            run_sync(active=True, path=link, editenv_bin="/usr/bin/grub2-editenv")

        # active=True unhides both menu_auto_hide=1 and menu_auto_hide=2, records saved marker, and restores cleanly.
        for initial_val in ("1", "2"):
            grubenv.write_text(f"# GRUB Environment Block\nmenu_auto_hide={initial_val}\n", encoding="utf-8")
            tools.calls.clear()
            hidden, remembered = run_sync(active=True, path=grubenv, editenv_bin="/usr/bin/grub2-editenv")
            assert hidden is True and grubenv in remembered
            env_after = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
            assert env_after["menu_auto_hide"] == "0"
            assert env_after[saved_key] == initial_val

            # Repeat active=True returns True without issuing any mutating `set` command.
            tools.calls.clear()
            assert run_sync(active=True, path=grubenv, editenv_bin="/usr/bin/grub2-editenv") == (True, set())
            assert [c[2] for c in tools.calls] == ["list"]

            # active=False restores original value and unsets marker.
            tools.calls.clear()
            hidden_after, remembered_after = run_sync(
                active=False, path=grubenv, editenv_bin="/usr/bin/grub2-editenv",
            )
            assert hidden_after is False and grubenv in remembered_after
            env_restored = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
            assert env_restored["menu_auto_hide"] == initial_val
            assert saved_key not in env_restored

        # active=True when menu_auto_hide=1 and saved marker already exists preserves prior saved value.
        grubenv.write_text(
            f"# GRUB Environment Block\nmenu_auto_hide=1\n{saved_key}=2\n",
            encoding="utf-8",
        )
        assert run_sync(active=True, path=grubenv, editenv_bin="/usr/bin/grub2-editenv")[0] is True
        env_kept = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_kept["menu_auto_hide"] == "0" and env_kept[saved_key] == "2"

        # active=True when menu_auto_hide=0 or absent and no saved marker leaves grubenv untouched.
        for content in ("# GRUB Environment Block\nmenu_auto_hide=0\n", "# GRUB Environment Block\n"):
            grubenv.write_text(content, encoding="utf-8")
            tools.calls.clear()
            assert run_sync(active=True, path=grubenv, editenv_bin="/usr/bin/grub2-editenv") == (False, set())
            assert [c[2] for c in tools.calls] == ["list"]
            assert grubenv.read_text(encoding="utf-8") == content

            # active=False with absent saved marker is a no-op.
            tools.calls.clear()
            assert run_sync(active=False, path=grubenv, editenv_bin="/usr/bin/grub2-editenv") == (False, set())
            assert [c[2] for c in tools.calls] == ["list"]

        # active=False with corrupt saved marker unsets marker without writing bogus menu_auto_hide.
        grubenv.write_text(
            f"# GRUB Environment Block\nmenu_auto_hide=0\n{saved_key}=bogus\n",
            encoding="utf-8",
        )
        tools.calls.clear()
        assert run_sync(active=False, path=grubenv, editenv_bin="/usr/bin/grub2-editenv")[0] is False
        assert [c[2] for c in tools.calls] == ["list", "unset"]
        env_cleaned = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_cleaned["menu_auto_hide"] == "0" and saved_key not in env_cleaned

    def test_grubby_path_resolution_and_fedora_visible_menu_lifecycle(self, tmp_path, monkeypatch):
        # Verify _resolved_*_path for explicit overrides, isolated entries_dir, and default host paths.
        override_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(tmp_path / "entries"),
            kernel_install_dir=str(tmp_path / "plugins"),
            grubenv_path=str(tmp_path / "grubenv"),
            grub_default_path=str(tmp_path / "grub"),
            grub_cfg_path=str(tmp_path / "grub.cfg"),
        )
        assert override_be._resolved_grubenv_path() == tmp_path / "grubenv"
        assert override_be._resolved_grub_default_path() == tmp_path / "grub"
        assert override_be._resolved_grub_cfg_path() == tmp_path / "grub.cfg"

        isolated_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(tmp_path / "entries"),
            kernel_install_dir=str(tmp_path / "plugins"),
        )
        assert isolated_be._resolved_grubenv_path() is None
        assert isolated_be._resolved_grub_default_path() is None
        assert isolated_be._resolved_grub_cfg_path() is None

        default_be = _bootloader_backends.GrubbyBackend()
        assert default_be._resolved_grubenv_path() == Path(_bootloader_backends._GRUBENV_PATH)
        assert default_be._resolved_grub_default_path() == Path("/etc/default/grub")
        orig_is_file = Path.is_file
        orig_is_symlink = Path.is_symlink
        with monkeypatch.context() as mp:
            mp.setattr(
                Path,
                "is_symlink",
                lambda p: False if str(p).startswith("/boot/grub") else orig_is_symlink(p),
            )
            mp.setattr(
                Path,
                "is_file",
                lambda p: str(p) == "/boot/grub2/grub.cfg" if str(p).startswith("/boot/grub") else orig_is_file(p),
            )
            assert default_be._resolved_grub_cfg_path() == Path("/boot/grub2/grub.cfg")
            mp.setattr(
                Path,
                "is_file",
                lambda p: False if str(p).startswith("/boot/grub") else orig_is_file(p),
            )
            assert default_be._resolved_grub_cfg_path() is None

        # Fedora Workstation default: menu_auto_hide=1 + GRUB_TIMEOUT=5 -> unhides + 10s menu + grub2-mkconfig.
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "fedora.conf"
        entry.write_text(
            "title Fedora Linux\nlinux /vmlinuz-6.12\ninitrd /initramfs-6.12.img\noptions root=/dev/sda1 quiet\n",
            encoding="utf-8",
        )
        plugin_dir = tmp_path / "install.d"
        plugin_dir.mkdir()
        grubenv = tmp_path / "grubenv"
        grub_default = tmp_path / "grub"
        grub_cfg = tmp_path / "grub.cfg"
        grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
        grub_default.write_text('GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
        grub_cfg.write_text("# original grub.cfg\n", encoding="utf-8")

        tools = _FakeGrubTools()
        monkeypatch.setattr(_bootloader_backends, "_run", tools)
        backend = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(grub_default),
            grub_cfg_path=str(grub_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="/usr/sbin/grub2-mkconfig",
        )
        arg_hdmi = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        backend.add_kernel_arg(arg_hdmi)
        backend.install_recovery_entry("drm.edid_firmware=")

        env_now = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_now["menu_auto_hide"] == "0"
        assert env_now[_bootloader_backends._GRUBENV_SAVED_KEY] == "1"
        default_text = grub_default.read_text(encoding="utf-8")
        assert _bootloader_backends._GRUB_MENU_BEGIN in default_text
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in default_text
        assert tools.mkconfig_calls == [["/usr/sbin/grub2-mkconfig", "-o", str(grub_cfg)]]

        backend.remove_kernel_arg(arg_hdmi)
        backend.remove_recovery_entry()
        env_done = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_done["menu_auto_hide"] == "1"
        assert _bootloader_backends._GRUBENV_SAVED_KEY not in env_done
        assert _bootloader_backends._GRUB_MENU_BEGIN not in grub_default.read_text(encoding="utf-8")
        assert len(tools.mkconfig_calls) == 2

        # User-configured longer (15s) or infinite (-1) timeout: unhide grubenv, preserve grub, skip mkconfig!
        for custom_timeout in ("GRUB_TIMEOUT=15\n", "GRUB_TIMEOUT=-1\n"):
            tools.calls.clear()
            tools.mkconfig_calls.clear()
            grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
            original_default = f'{custom_timeout}GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n'
            grub_default.write_text(original_default, encoding="utf-8")

            backend.add_kernel_arg(arg_hdmi)
            backend.install_recovery_entry("drm.edid_firmware=")
            assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "0"
            assert grub_default.read_text(encoding="utf-8") == original_default
            assert tools.mkconfig_calls == []

            backend.remove_kernel_arg(arg_hdmi)
            backend.remove_recovery_entry()
            assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "1"
            assert grub_default.read_text(encoding="utf-8") == original_default
            assert tools.mkconfig_calls == []

        # Omitted GRUB_TIMEOUT + menu_auto_hide=1 upgrades to 10s visible menu and calls mkconfig.
        tools.mkconfig_calls.clear()
        grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
        grub_default.write_text('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
        backend.add_kernel_arg(arg_hdmi)
        backend.install_recovery_entry("drm.edid_firmware=")
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in grub_default.read_text(encoding="utf-8")
        assert len(tools.mkconfig_calls) == 1
        backend.remove_kernel_arg(arg_hdmi)
        backend.remove_recovery_entry()

    def test_grubby_multi_override_symlinks_rollback_and_expected_mappings(self, tmp_path, monkeypatch):
        entries = tmp_path / "loader" / "entries"
        entries.mkdir(parents=True)
        entry = entries / "fedora.conf"
        entry.write_text(
            "title Fedora Linux\nlinux /vmlinuz-6.12\ninitrd /initramfs-6.12.img\noptions root=/dev/sda1 quiet\n",
            encoding="utf-8",
        )
        plugin_dir = tmp_path / "install.d"
        plugin_dir.mkdir()
        grubenv = tmp_path / "grubenv"
        grub_default = tmp_path / "grub"
        grub_cfg = tmp_path / "grub.cfg"
        grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
        grub_default.write_text('GRUB_TIMEOUT=5\nGRUB_CMDLINE_LINUX_DEFAULT="quiet"\n', encoding="utf-8")
        grub_cfg.write_text("# original grub.cfg\n", encoding="utf-8")

        tools = _FakeGrubTools()
        monkeypatch.setattr(_bootloader_backends, "_run", tools)
        backend = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(grub_default),
            grub_cfg_path=str(grub_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="/usr/sbin/grub2-mkconfig",
        )
        arg_hdmi = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        arg_dp = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"

        # 2-display multi-override lifecycle: removing 1 of 2 keeps menu_auto_hide=0 and 10s menu block.
        backend.add_kernel_arg(arg_hdmi)
        backend.add_kernel_arg(arg_dp)
        backend.install_recovery_entry("drm.edid_firmware=")
        assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "0"
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in grub_default.read_text(encoding="utf-8")

        backend.remove_kernel_arg(arg_hdmi)
        backend.remove_recovery_entry()
        assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "0"
        assert "GRUB_TIMEOUT=10\nGRUB_TIMEOUT_STYLE=menu" in grub_default.read_text(encoding="utf-8")

        backend.remove_kernel_arg(arg_dp)
        backend.remove_recovery_entry()
        assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "1"
        assert _bootloader_backends._GRUB_MENU_BEGIN not in grub_default.read_text(encoding="utf-8")

        # Symlink refusal on grub_default_path and grub_cfg_path.
        sym_default = tmp_path / "sym-grub"
        sym_default.symlink_to(grub_default)
        sym_cfg = tmp_path / "sym-grub.cfg"
        sym_cfg.symlink_to(grub_cfg)
        backend.add_kernel_arg(arg_hdmi)
        sym_default_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(sym_default),
            grub_cfg_path=str(grub_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="/usr/sbin/grub2-mkconfig",
        )
        with pytest.raises(BootloaderInvocationError, match="symlink GRUB defaults"):
            sym_default_be.install_recovery_entry("drm.edid_firmware=")

        sym_cfg_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(grub_default),
            grub_cfg_path=str(sym_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="/usr/sbin/grub2-mkconfig",
        )
        with pytest.raises(BootloaderInvocationError, match="symlink GRUB config"):
            sym_cfg_be.install_recovery_entry("drm.edid_firmware=")

        # Missing grub_default file or empty mkconfig_bin skips /etc/default/grub rewrite cleanly.
        no_default_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(tmp_path / "absent-grub"),
            grub_cfg_path=str(grub_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="/usr/sbin/grub2-mkconfig",
        )
        no_default_be.install_recovery_entry("drm.edid_firmware=")
        no_default_be.remove_kernel_arg(arg_hdmi)
        no_default_be.remove_recovery_entry()
        no_mkconfig_be = _bootloader_backends.GrubbyBackend(
            entries_dir=str(entries),
            kernel_install_dir=str(plugin_dir),
            selected_entry="fedora.conf",
            grubenv_path=str(grubenv),
            grub_default_path=str(grub_default),
            grub_cfg_path=str(grub_cfg),
            editenv_bin="/usr/bin/grub2-editenv",
            mkconfig_bin="",
        )
        no_mkconfig_be.add_kernel_arg(arg_hdmi)
        no_mkconfig_be.install_recovery_entry("drm.edid_firmware=")
        assert _bootloader_backends._GRUB_MENU_BEGIN not in grub_default.read_text(encoding="utf-8")
        no_mkconfig_be.remove_kernel_arg(arg_hdmi)
        no_mkconfig_be.remove_recovery_entry()

        # Atomic rollback when grub2-mkconfig fails during install_recovery_entry() and inside transaction().
        orig_env = grubenv.read_bytes()
        orig_default = grub_default.read_bytes()
        orig_cfg = grub_cfg.read_bytes()
        orig_entry = entry.read_bytes()
        tools.fail_mkconfig = True
        with pytest.raises(BootloaderInvocationError, match="mkconfig failed"), backend.transaction():
            backend.add_kernel_arg(arg_hdmi)
            backend.install_recovery_entry("drm.edid_firmware=")
        assert grubenv.read_bytes() == orig_env
        assert grub_default.read_bytes() == orig_default
        assert grub_cfg.read_bytes() == orig_cfg
        assert entry.read_bytes() == orig_entry

        backend.add_kernel_arg(arg_hdmi)
        with pytest.raises(BootloaderInvocationError, match="mkconfig failed"):
            backend.install_recovery_entry("drm.edid_firmware=")
        assert grubenv.read_bytes() == orig_env
        assert grub_default.read_bytes() == orig_default
        assert grub_cfg.read_bytes() == orig_cfg
        backend.remove_kernel_arg(arg_hdmi)
        tools.fail_mkconfig = False

        # expected_firmware_mappings() inside transaction() remembers grubenv, grub_default, and grub_cfg.
        with pytest.raises(RuntimeError, match="abort"), backend.transaction():
            planned = _bootloader_backends.expected_firmware_mappings(backend, arg_hdmi, remove=False)
            assert planned is not None
            grubenv.write_bytes(b"mutated-env")
            grub_default.write_bytes(b"mutated-default")
            grub_cfg.write_bytes(b"mutated-cfg")
            raise RuntimeError("abort")
        assert grubenv.read_bytes() == orig_env
        assert grub_default.read_bytes() == orig_default
        assert grub_cfg.read_bytes() == orig_cfg

    def test_uki_visible_recovery_menu_preflight_sync_and_rollback(self, tmp_path, monkeypatch):
        esp = tmp_path / "esp"
        efi = esp / "EFI" / "Linux" / "arch-linux.efi"
        loader_conf = esp / "loader" / "loader.conf"
        loader_conf.parent.mkdir(parents=True)
        cmdline_dir = tmp_path / "cmdline.d"
        cmdline_dir.mkdir()
        efivars = tmp_path / "efivars"
        efivars.mkdir()
        (efivars / f"SecureBoot-{SECURE_BOOT_GUID}").write_bytes(b"\x07\x00\x00\x00\x00")
        _write_minimal_uki(efi, cmdline="root=UUID=1234 rw quiet")
        arg = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"

        # Absent loader.conf returns None from _resolve_loader_conf_path and is a clean no-op.
        auto_be = _uki_backends.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_dir),
            builder_cmd=["/bin/true"],
            efivars_root=str(efivars),
        )
        assert auto_be._resolve_loader_conf_path() is None
        auto_be.preflight(arg)
        auto_be.install_recovery_entry("drm.edid_firmware=")
        auto_be.remove_recovery_entry()

        # Ancestor ESP discovery resolves <esp>/EFI/Linux/arch-linux.efi -> <esp>/loader/loader.conf.
        loader_conf.write_text("default arch-linux.efi\ntimeout 0\n", encoding="utf-8")
        assert auto_be._resolve_loader_conf_path() == loader_conf

        # Explicit override takes precedence and missing explicit file returns None from _read_loader_conf.
        override_path = tmp_path / "custom-loader.conf"
        override_be = _uki_backends.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_dir),
            builder_cmd=["/bin/true"],
            efivars_root=str(efivars),
            loader_conf_path=str(override_path),
        )
        assert override_be._resolve_loader_conf_path() == override_path
        assert override_be._read_loader_conf(override_path) is None
        override_be.preflight(arg)

        # Preflight rejects symlink, unpaired marker, and invalid UTF-8 in loader.conf.
        sym_loader = tmp_path / "sym-loader.conf"
        sym_loader.symlink_to(loader_conf)
        sym_be = _uki_backends.UkiBootBackend(
            uki_path=str(efi),
            cmdline_dir=str(cmdline_dir),
            builder_cmd=["/bin/true"],
            efivars_root=str(efivars),
            loader_conf_path=str(sym_loader),
        )
        with pytest.raises(BootloaderInvocationError, match="symlink loader config"):
            sym_be.preflight(arg)

        loader_conf.write_text(f"{_bootloader_backends._LOADER_MENU_BEGIN}\ntimeout 10\n", encoding="utf-8")
        with pytest.raises(BootloaderInvocationError, match="malformed managed block"):
            auto_be.preflight(arg)

        loader_conf.write_bytes(b"\xff\xfe\x00invalid-utf8")
        with pytest.raises(BootloaderInvocationError, match="Cannot read loader config"):
            auto_be.preflight(arg)

        # Omitted timeout, timeout 0, and timeout menu-hidden all insert managed `timeout 10` and strip on removal.
        for initial in (
            "default arch-linux.efi\n",
            "default arch-linux.efi\ntimeout 0\n",
            "default arch-linux.efi\ntimeout menu-hidden\n",
        ):
            loader_conf.write_text(initial, encoding="utf-8")
            auto_be.preflight(arg)
            auto_be.install_recovery_entry("drm.edid_firmware=")
            installed_text = loader_conf.read_text(encoding="utf-8")
            assert _bootloader_backends._LOADER_MENU_BEGIN in installed_text
            assert "timeout 10" in installed_text

            # Even if the recovery UKI file was already deleted, remove_recovery_entry() still cleans loader.conf.
            if initial == "default arch-linux.efi\ntimeout 0\n":
                auto_be.recovery_uki_path().unlink()
            auto_be.remove_recovery_entry()
            assert loader_conf.read_text(encoding="utf-8") == initial

        # Repeat install_recovery_entry() when active UKI has EDID and recovery UKI exists still syncs loader.conf.
        loader_conf.write_text("default arch-linux.efi\ntimeout 0\n", encoding="utf-8")
        auto_be.install_recovery_entry("drm.edid_firmware=")
        _write_minimal_uki(efi, cmdline=f"root=UUID=1234 rw quiet {arg}")
        loader_conf.write_text("default arch-linux.efi\ntimeout 0\n", encoding="utf-8")
        auto_be.install_recovery_entry("drm.edid_firmware=")
        assert "timeout 10" in loader_conf.read_text(encoding="utf-8")
        auto_be.remove_recovery_entry()
        _write_minimal_uki(efi, cmdline="root=UUID=1234 rw quiet")

        # Existing positive timeout (12) or menu-force is untouched.
        for preserved in ("default arch-linux.efi\ntimeout 12\n", "default arch-linux.efi\ntimeout menu-force\n"):
            loader_conf.write_text(preserved, encoding="utf-8")
            auto_be.install_recovery_entry("drm.edid_firmware=")
            assert loader_conf.read_text(encoding="utf-8") == preserved
            auto_be.remove_recovery_entry()
            assert loader_conf.read_text(encoding="utf-8") == preserved

        # transaction() and expected_firmware_mappings() remember and roll back loader.conf on failure.
        orig_loader = "default arch-linux.efi\ntimeout 0\n"
        loader_conf.write_text(orig_loader, encoding="utf-8")
        with pytest.raises(RuntimeError, match="tx-fail"), auto_be.transaction():
            auto_be.install_recovery_entry("drm.edid_firmware=")
            assert "timeout 10" in loader_conf.read_text(encoding="utf-8")
            raise RuntimeError("tx-fail")
        assert loader_conf.read_text(encoding="utf-8") == orig_loader
        assert not auto_be.recovery_uki_path().exists()

        with pytest.raises(RuntimeError, match="map-fail"), auto_be._changes():
            planned = _bootloader_backends.expected_firmware_mappings(auto_be, arg, remove=False)
            assert planned is not None
            loader_conf.write_text("corrupted\n", encoding="utf-8")
            raise RuntimeError("map-fail")
        assert loader_conf.read_text(encoding="utf-8") == orig_loader

        # OSError while writing loader.conf in _sync_loader_timeout raises BootloaderInvocationError.
        monkeypatch.setattr(BootFiles, "write", Mock(side_effect=OSError("disk full")))
        files = BootFiles()
        try:
            with pytest.raises(BootloaderInvocationError, match="Cannot write loader config"):
                auto_be._sync_loader_timeout(files, active=True)
        finally:
            files.finish(restore=False)

    def test_rpm_ostree_visible_recovery_menu_lifecycle_and_combined_rollback(self, tmp_path, monkeypatch):
        grubenv = tmp_path / "grubenv"
        grubenv.write_text("# GRUB Environment Block\nmenu_auto_hide=1\n", encoding="utf-8")
        marker = tmp_path / "ostree-booted"
        marker.write_text("", encoding="utf-8")

        # Verify _resolved_grubenv_path for override, custom ostree_marker, and default OSTREE_MARKER_PATH.
        be_override = _ostree_backends.RpmOstreeBootBackend(
            ostree_marker=str(marker),
            grubenv_path=str(grubenv),
            editenv_bin="/usr/bin/grub2-editenv",
        )
        assert be_override._resolved_grubenv_path() == grubenv
        be_custom = _ostree_backends.RpmOstreeBootBackend(ostree_marker=str(marker))
        assert be_custom._resolved_grubenv_path() is None
        be_default = _ostree_backends.RpmOstreeBootBackend(ostree_marker=OSTREE_MARKER_PATH)
        assert be_default._resolved_grubenv_path() == Path(_bootloader_backends._GRUBENV_PATH)

        fake_ostree = _FakeOstreeRunner()
        fake_grub = _FakeGrubTools()
        monkeypatch.setattr(_ostree_backends, "_run", fake_ostree)
        monkeypatch.setattr(_bootloader_backends, "_run", fake_grub)

        # Custom marker without grubenv_path succeeds as a clean no-op for grubenv sync.
        be_custom.install_recovery_entry("drm.edid_firmware=")
        be_custom.remove_recovery_entry()
        assert fake_grub.calls == []

        # Multi-override lifecycle: unhide -> keep unhidden while peer mapping remains -> restore on last removal.
        arg_hdmi = "drm.edid_firmware=HDMI-A-1:edid/card0-HDMI-A-1.bin"
        arg_dp = "drm.edid_firmware=DP-1:edid/card0-DP-1.bin"
        be_override.add_kernel_arg(arg_hdmi)
        be_override.add_kernel_arg(arg_dp)
        be_override.install_recovery_entry("drm.edid_firmware=")
        env_active = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_active["menu_auto_hide"] == "0"
        assert env_active[_bootloader_backends._GRUBENV_SAVED_KEY] == "1"

        be_override.remove_kernel_arg(arg_hdmi)
        be_override.remove_recovery_entry()
        env_partial = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_partial["menu_auto_hide"] == "0"
        assert env_partial[_bootloader_backends._GRUBENV_SAVED_KEY] == "1"

        be_override.remove_kernel_arg(arg_dp)
        be_override.remove_recovery_entry()
        env_restored = _bootloader_backends._parse_grubenv_output(grubenv.read_text(encoding="utf-8"))
        assert env_restored["menu_auto_hide"] == "1"
        assert _bootloader_backends._GRUBENV_SAVED_KEY not in env_restored

        # Combined transactional rollback restores BOTH grubenv (via BootFiles) AND rpm-ostree kargs.
        orig_grubenv = grubenv.read_bytes()
        orig_kargs = list(fake_ostree.kargs)
        with pytest.raises(RuntimeError, match="rollback-both"), be_override.transaction():
            be_override.add_kernel_arg(arg_hdmi)
            be_override.install_recovery_entry("drm.edid_firmware=")
            assert _bootloader_backends._parse_grubenv_output(grubenv.read_text("utf-8"))["menu_auto_hide"] == "0"
            assert arg_hdmi in fake_ostree.kargs
            raise RuntimeError("rollback-both")
        assert grubenv.read_bytes() == orig_grubenv
        assert fake_ostree.kargs == orig_kargs


class _FakeGrubTools:
    """Stateful fake runner for grub2-editenv and grub2-mkconfig operating on tmp_path files."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.mkconfig_calls: list[list[str]] = []
        self.fail_mkconfig: bool = False

    def __call__(self, cmd: list[str]) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(cmd))
        tool = Path(cmd[0]).name
        if tool == "grub2-editenv":
            path = Path(cmd[1])
            action = cmd[2]
            if action == "list":
                return subprocess.CompletedProcess(cmd, 0, path.read_bytes(), b"")
            env = _bootloader_backends._parse_grubenv_output(path.read_text(encoding="utf-8"))
            if action == "set":
                for assignment in cmd[3:]:
                    key, _, val = assignment.partition("=")
                    env[key] = val
            elif action == "unset":
                for key in cmd[3:]:
                    env.pop(key, None)
            lines = ["# GRUB Environment Block", *(f"{k}={v}" for k, v in env.items())]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if tool == "grub2-mkconfig":
            self.mkconfig_calls.append(list(cmd))
            out_path = Path(cmd[2])
            if self.fail_mkconfig:
                out_path.write_text("# partial broken grub.cfg\n", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 1, b"", b"mkconfig failed")
            out_path.write_text("# regenerated grub.cfg\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        return subprocess.CompletedProcess(cmd, 1, b"", f"unexpected tool {cmd}".encode())


def _write_minimal_uki(efi_path: Path, *, cmdline: str) -> bytes:
    """Write a minimal valid PE32+ UKI with .cmdline and .initrd sections."""
    sections = [
        (b".cmdline", cmdline.encode("utf-8") + b"\x00"),
        (b".initrd\x00", b"dummy-initrd"),
    ]
    e_lfanew = 0x80
    size_of_opt = 240
    cur_offset = e_lfanew + 4 + 20 + size_of_opt + len(sections) * 40
    headers: list[bytes] = []
    payloads: list[bytes] = []
    for raw_name, payload in sections:
        headers.append(
            struct.pack("<8sIIIIIIHHI", raw_name, len(payload), 0, len(payload), cur_offset, 0, 0, 0, 0, 0),
        )
        payloads.append(payload)
        cur_offset += len(payload)
    dos_hdr = b"MZ" + b"\x00" * (0x3C - 2) + struct.pack("<I", e_lfanew) + b"\x00" * (e_lfanew - 0x40)
    coff_hdr = struct.pack("<HHIIIHH", 0x8664, len(sections), 0, 0, 0, size_of_opt, 0x0022)
    opt_hdr = struct.pack("<H", 0x20B) + b"\x00" * (size_of_opt - 2)
    blob = dos_hdr + b"PE\x00\x00" + coff_hdr + opt_hdr + b"".join(headers) + b"".join(payloads)
    efi_path.parent.mkdir(parents=True, exist_ok=True)
    efi_path.write_bytes(blob)
    return blob


class _FakeOstreeRunner:
    """Stateful fake runner for rpm-ostree kargs and status --json."""

    def __init__(self) -> None:
        self.kargs: list[str] = ["quiet", "rhgb"]
        self.deployments: list[dict[str, object]] = [
            {"booted": True, "kernel-version": "6.12.4-200.fc41.x86_64"},
        ]

    def __call__(self, cmd: list[str], *, timeout: float = 30.0) -> subprocess.CompletedProcess[bytes]:
        del timeout
        if cmd[1:] == ["kargs"]:
            return subprocess.CompletedProcess(cmd, 0, (" ".join(self.kargs) + "\n").encode("utf-8"), b"")
        if len(cmd) == 3 and cmd[1] == "kargs":
            opt = cmd[2]
            if opt.startswith("--append-if-missing="):
                tok = opt.removeprefix("--append-if-missing=")
                if tok not in self.kargs:
                    self.kargs.append(tok)
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if opt.startswith("--delete-if-present="):
                tok = opt.removeprefix("--delete-if-present=")
                self.kargs = [item for item in self.kargs if item != tok]
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
            if opt.startswith("--replace="):
                spec = opt.removeprefix("--replace=")
                key, _, rest = spec.partition("=")
                old_val, _, new_val = rest.partition("=")
                old_tok = f"{key}={old_val}"
                new_tok = f"{key}={new_val}"
                self.kargs = [new_tok if item == old_tok else item for item in self.kargs]
                return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if cmd[1:] == ["status", "--json"]:
            payload = json.dumps({"deployments": self.deployments}).encode("utf-8")
            return subprocess.CompletedProcess(cmd, 0, payload, b"")
        return subprocess.CompletedProcess(cmd, 1, b"", f"unexpected rpm-ostree cmd {cmd}".encode())


# ===========================================================================
# Part 8 — Non-DDC driver classification & Emergency Baseline Replay
# ===========================================================================


class TestPart8NonDdcDriverAndEmergencyBaselineReplay:
    def test_non_ddc_driver_classification(self, tmp_path):
        env_bochs = _FakeDrmEnv(tmp_path / "bochs", (PORT,), driver="bochs-drm")
        info = system.inspect_connector_driver(PORT, drm_base=str(env_bochs.drm))
        assert info.driver == "bochs-drm" and info.non_ddc_reprobe is True and info.note is not None

        env_amd = _FakeDrmEnv(tmp_path / "amd", (PORT,), driver="amdgpu")
        info_amd = system.inspect_connector_driver(PORT, drm_base=str(env_amd.drm))
        assert info_amd.driver == "amdgpu" and info_amd.non_ddc_reprobe is False
        assert info_amd.max_edid_bytes == system._DRIVER_MAX_EDID and info_amd.note is None

    def test_emergency_baseline_replay_recovers_empty_edid_after_reset(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,), driver="bochs-drm")
        env.reprobe_returns_empty.add(PORT)
        env.install_detect_hook(monkeypatch)
        cand = display_variant()

        # Unconfirmed trial rolls back: reset leaves 0-byte EDID -> Emergency Baseline Replay writes DISPLAY!
        with system.write_trial(
            PORT, cand, confirm=True, activate=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ) as (snap, _keep):
            assert env.connectors[PORT]["edid"].read_bytes() == cand
            assert snap.original == DISPLAY

        # Display is NOT left with 0 bytes: pre-trial baseline EDID is active!
        assert env.connectors[PORT]["edid"].read_bytes() == DISPLAY
        assert env.connectors[PORT]["override"].read_bytes() == DISPLAY
        assert snap.emergency_baseline_replayed is True
        with pytest.raises(ValueError, match=r"newer override.*clear-override"):
            system._check_restore_slot(snap, DISPLAY)


# ===========================================================================
# Part 9 — Volatile /run/udev/rules.d disconnect & monitor-swap guard
# ===========================================================================


class TestPart9VolatileLiveUdevGuard:
    def test_arm_disconnect_swap_superseded_and_disarm(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        run_dir = tmp_path / "run"
        rules_dir = tmp_path / "rules"

        assert _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
            python_path="/usr/bin/python3", reload_rules=False,
        )
        rule_path = rules_dir / f"92-edid-wizard-live-{PORT}.rules"
        assert rule_path.is_file() and "_live-udev-guard" in rule_path.read_text()

        # Same connected monitor keeps the temporary override intact.
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "retained"
        assert env.connectors[PORT]["override"].read_bytes() == cand

        # Disconnecting the cable clears the temporary override and disarms the rule!
        env.connectors[PORT]["status"].write_bytes(b"disconnected\n")
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "cleared-on-disconnect"
        assert env.connectors[PORT]["override"].read_bytes() == b""
        assert not rule_path.exists()

        # Re-arm and test connected monitor identity swap -> clears override and disarms!
        env.connectors[PORT]["status"].write_bytes(b"connected\n")
        assert _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
            python_path="/usr/bin/python3", reload_rules=False,
        )
        env.connectors[PORT]["override"].write_bytes(cand)
        other_display = bytearray(DISPLAY)
        other_display[10] ^= 0x01  # Change product code -> different display identity
        other_display[127] = (-sum(other_display[:127])) % 256
        env.connectors[PORT]["edid"].write_bytes(bytes(other_display))
        assert cli.main([
            "_live-udev-guard", PORT, "--runtime-dir", str(run_dir), "--volatile-rules-dir", str(rules_dir),
        ]) == 0
        assert env.connectors[PORT]["override"].read_bytes() == b""
        assert not rule_path.exists()

        # Inactive call returns cleanly.
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "inactive"

        # Superseded slot disarms without clearing another tool's override.
        assert _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
            python_path="/usr/bin/python3", reload_rules=False,
        )
        other_override = display_variant(2)
        env.connectors[PORT]["override"].write_bytes(other_override)
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "superseded"
        assert env.connectors[PORT]["override"].read_bytes() == other_override

        # Cover udevadm reload helper directly and corrupt-state cleanup path.
        reloads: list[list[str]] = []
        monkeypatch.setattr(
            _live_guard.subprocess, "run",
            lambda cmd, **kw: (reloads.append(cmd), subprocess.CompletedProcess(cmd, 0))[1],
        )
        _live_guard._reload_udev_rules()
        assert reloads and "udevadm" in reloads[0][0]
        bad_state = run_dir / "live" / f"{PORT}.state"
        bad_state.parent.mkdir(parents=True, exist_ok=True)
        bad_state.write_bytes(b"{broken-json")
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "invalid"


# ===========================================================================
# Part 10 — link_status=Bad auto-rollback, quarantine & signal-stress gating
# ===========================================================================


class TestPart10LinkStatusQuarantineAndSignalStress:
    def test_link_status_bad_triggers_immediate_rollback_and_quarantine(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.force_link_bad.add(PORT)
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        qdir = tmp_path / "quarantine"
        monkeypatch.setattr(_quarantine, "_resolve_dir", lambda _drm, q: Path(q) if q else qdir)

        with pytest.raises(OSError, match="link_status=Bad"), system.write_trial(
            PORT, cand, confirm=True, activate=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pytest.fail("Trial must roll back immediately on link_status=Bad before yielding")

        # Hardware rolled back to original EDID & empty slot.
        assert env.connectors[PORT]["edid"].read_bytes() == DISPLAY
        assert env.connectors[PORT]["override"].read_bytes() == b""

        # Candidate is now quarantined and refused on retry unless --clear-quarantine is used.
        with pytest.raises(ValueError, match="quarantined"):
            system.write_edid_to_drm(
                PORT, cand, confirm=True, activate=False,
                backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
            )
        # Clearing quarantine allows retrying.
        env.force_link_bad.clear()
        snap = system.write_edid_to_drm(
            PORT, cand, confirm=True, activate=True, clear_quarantine=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        )
        assert snap.applied == cand

    def test_signal_stress_blocks_sub_150us_vblank_and_warns_multi_axis(self):
        base_doc = parse_edid(DISPLAY)
        # 1920x1080 with tiny v_blanking=4 at 148500 kHz -> ~57 us vblank (<150 us hard floor).
        extreme_doc = set_detailed_timing(
            base_doc,
            1,
            h_active=1920,
            h_front_porch=88,
            h_sync_width=44,
            h_blanking=200,
            v_active=1080,
            v_front_porch=1,
            v_sync_width=2,
            v_blanking=4,
            pixel_clock_khz=148_500,
            interlaced=False,
            h_sync_positive=True,
            v_sync_positive=True,
        )
        findings = diagnostics.assess_signal_stress(base_doc, extreme_doc)
        assert any(f.code == "vblank_below_physical_floor" and f.severity == "error" for f in findings)
        with pytest.raises(ValueError, match="physical sync floor"):
            diagnostics.check_signal_stress_activation(DISPLAY, extreme_doc.raw)

        # ~228 us vblank (<300 us warning threshold, >=150 us) + FRL change triggers both stress warnings.
        tight_doc = set_max_frl_rate(
            set_detailed_timing(
                base_doc,
                1,
                h_active=1920,
                h_front_porch=88,
                h_sync_width=44,
                h_blanking=200,
                v_active=1080,
                v_front_porch=2,
                v_sync_width=5,
                v_blanking=16,
                pixel_clock_khz=148_500,
                interlaced=False,
                h_sync_positive=True,
                v_sync_positive=True,
            ),
            4,
        )
        # D3.8: lowering FRL (5 -> 4) does NOT trigger multi_axis_link_timing_jump.
        tight_findings = diagnostics.assess_signal_stress(base_doc, tight_doc)
        codes = {f.code for f in tight_findings}
        assert "vblank_tight_stress" in codes
        assert "multi_axis_link_timing_jump" not in codes
        # Expanding FRL (5 -> 6) with tighter blanking DOES trigger multi_axis_link_timing_jump.
        expanded_doc = set_max_frl_rate(tight_doc, 6)
        exp_codes = {f.code for f in diagnostics.assess_signal_stress(base_doc, expanded_doc)}
        assert "vblank_tight_stress" in exp_codes
        assert "multi_axis_link_timing_jump" in exp_codes
        # Warning-only candidate does NOT trigger the hard <150 us activation error.
        diagnostics.check_signal_stress_activation(DISPLAY, tight_doc.raw)


# ===========================================================================
# E1 Stage 1 regressions — KMS link-status, Polkit relight, guard, watchdog,
# trial_timeout, quarantine & check_force
# ===========================================================================


class TestE1Stage1LiveSafetyAndRelight:
    def test_kms_link_status_helper_fallback_and_relight_delegation(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.connectors[PORT]["link_status"].write_bytes(b"Bad\n")
        assert system.read_connector_link_status(PORT, drm_base=str(env.drm)) == "Bad"
        assert _relight.read_kms_state(PORT, drm_base=str(env.drm)).link_status == "Bad"
        monkeypatch.setattr(system.os, "open", Mock(side_effect=PermissionError("denied")))
        assert system.read_connector_link_status(PORT, drm_base="/sys/class/drm") is None
        monkeypatch.setattr(system.os, "open", Mock(side_effect=FileNotFoundError("missing")))
        assert system.read_connector_link_status("card99-HDMI-A-1", drm_base="/sys/class/drm") is None

    def test_session_context_pkexec_serialization_and_privilege_drop(self, tmp_path, monkeypatch):
        if os.name != "posix":
            pytest.skip("POSIX pwd/geteuid required")
        import pwd

        fake_home = tmp_path / "alice"
        kscreen_outputs = fake_home / ".local" / "share" / "kscreen" / "outputs"
        kscreen_outputs.mkdir(parents=True)
        orig_output = kscreen_outputs / "disp-1"
        orig_output.write_bytes(b'{"scale":1.5}')
        monitors = fake_home / ".config" / "monitors.xml"
        monitors.parent.mkdir(parents=True)
        monitors.write_bytes(b"<monitors>saved</monitors>")

        monkeypatch.setattr(
            pwd, "getpwuid",
            lambda uid: pwd.struct_passwd(("alice", "x", uid, 1001, "Alice", str(fake_home), "/bin/bash")),
        )
        monkeypatch.delenv("SUDO_UID", raising=False)
        monkeypatch.setenv("PKEXEC_UID", "1001")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setenv("LD_PRELOAD", "/tmp/bad.so")
        monkeypatch.setenv("EVIL_VAR", "host-evil")

        ctx = _relight.capture_session_context({
            "session_env": {
                "DISPLAY": ":1",
                "WAYLAND_DISPLAY": "wayland-1",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1001/bus",
                "XDG_RUNTIME_DIR": "/run/user/1001",
                "XAUTHORITY": "/run/user/1001/gdm/Xauthority",
                "EVIL_VAR": "drop-me",
                "SWAYSOCK": "../escape",
            },
        })
        assert ctx is not None and ctx.uid == 1001 and ctx.gid == 1001 and ctx.home == fake_home
        assert ctx.env["DISPLAY"] == ":1" and ctx.env["WAYLAND_DISPLAY"] == "wayland-1"
        assert ctx.env["XAUTHORITY"] == "/run/user/1001/gdm/Xauthority"
        assert "EVIL_VAR" not in ctx.env and "SWAYSOCK" not in ctx.env and "LD_PRELOAD" not in ctx.env
        assert fake_home in _relight._discover_session_homes("/sys/class/drm", None)

        env = _FakeDrmEnv(tmp_path / "drm_root", (PORT,))
        state = _relight.capture_pre_trial_state(
            [PORT], drm_base=str(env.drm), session_homes=[fake_home], session_context=ctx,
        )
        assert str(orig_output) in state.layout_files
        roundtrip = _relight.deserialize_pre_trial_state(_relight.serialize_pre_trial_state(state))
        assert roundtrip is not None and roundtrip.session_context == ctx

        # Simulate deleted layout file + new kscreen output file + dark display.
        monitors.unlink()
        new_ks = kscreen_outputs / "trial-new"
        new_ks.write_bytes(b'{"enabled":false}')
        env.connectors[PORT]["enabled"].write_bytes(b"disabled\n")
        env.connectors[PORT]["dpms"].write_bytes(b"Off\n")
        env.connectors[PORT]["link_status"].write_bytes(b"Bad\n")

        seen_calls: list[tuple[list[str], dict[str, object]]] = []

        def fake_subproc_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            seen_calls.append((cmd, dict(kw)))
            stdout = ""
            if cmd[:3] == ["hyprctl", "monitors", "all"]:
                stdout = json.dumps([{"name": "HDMI-A-1", "scale": 1.5, "x": 1920, "y": 0}])
            elif cmd[:2] == ["gdctl", "show"]:
                stdout = "Monitor HDMI-A-1 (LG)\n"
            elif cmd[0] == "fgconsole":
                stdout = "2\n"
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(_relight.subprocess, "run", fake_subproc_run)
        actions = _relight.recover_display_output(
            PORT,
            roundtrip,
            drm_base=str(env.drm),
            link_wedged=True,
            quiescent_seconds=0.0,
            runner=None,
            which=lambda name: f"/usr/bin/{name}",
        )
        assert monitors.read_bytes() == b"<monitors>saved</monitors>"
        assert not new_ks.exists()
        assert "restored_layout:monitors.xml" in actions
        assert "removed_trial_layout:trial-new" in actions
        assert not any(a.startswith(("relight_", "quiescent_", "vt_bounce:")) for a in actions)

        # Force host-DRM path check while mocking read_kms_state to stay inside tmp_path.
        monkeypatch.setattr(_relight, "read_kms_state", lambda _c, drm_base="/sys/class/drm": (
            _relight.ConnectorKmsState(enabled="disabled", dpms="Off", status="connected", link_status="Bad")
        ))
        actions = _relight.recover_display_output(
            PORT,
            roundtrip,
            drm_base="/sys/class/drm",
            link_wedged=True,
            quiescent_seconds=0.0,
            runner=None,
            which=lambda name: f"/usr/bin/{name}",
        )
        assert "relight_gnome_wake" in actions and "relight_gdctl_set" in actions
        assert "relight_hyprland" in actions and "vt_bounce:2->1->2" in actions
        hypr_cmds = [cmd for cmd, _kw in seen_calls if cmd[:2] == ["hyprctl", "keyword"]]
        assert hypr_cmds and hypr_cmds[0][-1] == "HDMI-A-1,preferred,1920x0,1.5"
        # Wayland context (WAYLAND_DISPLAY set) skips XWayland xrandr; X11-only context invokes xrandr with XAUTHORITY.
        assert not [cmd for cmd, _kw in seen_calls if cmd[0] == "xrandr"]
        x11_only_state = _relight.PreTrialDisplayState(
            kms=roundtrip.kms,
            layout_files={},
            layout_dirs=(),
            captured_at=roundtrip.captured_at,
            session_context=_relight.SessionContext(
                uid=1001,
                gid=1001,
                home=fake_home,
                env={
                    "DISPLAY": ":1",
                    "XAUTHORITY": "/run/user/1001/gdm/Xauthority",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1001/bus",
                },
            ),
        )
        _relight.recover_display_output(
            PORT,
            x11_only_state,
            drm_base="/sys/class/drm",
            link_wedged=True,
            quiescent_seconds=0.0,
            runner=None,
            which=lambda name: f"/usr/bin/{name}",
        )
        xrandr_cmds = [cmd for cmd, _kw in seen_calls if cmd[0] == "xrandr"]
        assert xrandr_cmds
        for cmd, kw in seen_calls:
            if cmd[0] in {"fgconsole", "chvt"}:
                assert "user" not in kw
            else:
                assert kw.get("user") == 1001 and kw.get("group") == 1001
                assert kw.get("extra_groups") == []
                env_arg = kw.get("env")
                assert isinstance(env_arg, dict) and env_arg["DISPLAY"] == ":1"
                assert env_arg["XAUTHORITY"] == "/run/user/1001/gdm/Xauthority"
                assert "LD_PRELOAD" not in env_arg
                assert "EVIL_VAR" not in env_arg

        for bad_xauth in ("relative/Xauthority", "./Xauthority", "/run/user/1001/../root/Xauthority"):
            bad_ctx = _relight.capture_session_context({
                "session_env": {"DISPLAY": ":1", "XAUTHORITY": bad_xauth},
            })
            assert bad_ctx is not None
            assert "XAUTHORITY" not in bad_ctx.env
            merged_bad = _relight._merged_session_env(
                _relight.SessionContext(
                    uid=1001,
                    gid=1001,
                    home=fake_home,
                    env={"DISPLAY": ":1", "XAUTHORITY": bad_xauth},
                )
            )
            assert "XAUTHORITY" not in merged_bad
            assert "LD_PRELOAD" not in merged_bad
            assert "EVIL_VAR" not in merged_bad

    def test_relight_runs_after_debugfs_lock_released(self, tmp_path, monkeypatch):
        if os.name != "posix":
            pytest.skip("POSIX flock required")
        import fcntl

        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        lock_was_free: list[bool] = []

        def check_lock_free(connector: str, *_args: object, **_kw: object) -> list[str]:
            fd = os.open(env.connectors[connector]["override"], os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    lock_was_free.append(True)
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except BlockingIOError:
                    lock_was_free.append(False)
            finally:
                os.close(fd)
            return []

        monkeypatch.setattr(_relight, "recover_display_output", check_lock_free)
        with system.write_trial(
            PORT, cand, confirm=True, activate=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pass
        assert lock_was_free == [True]

    def test_live_guard_hardening_trust_hotplug_whitespace_debounce_and_corrupt_edid(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        run_dir = tmp_path / "run"
        rules_dir = tmp_path / "rules"

        # Untrusted boot_python() refuses to write rule (no sys.executable fallback).
        monkeypatch.setattr(
            "edid_wizard.persist._state.boot_python", Mock(side_effect=PersistError("user-writable venv")),
        )
        assert not _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
            reload_rules=False,
        )
        assert not (rules_dir / f"92-edid-wizard-live-{PORT}.rules").exists()

        # Rule includes ENV{HOTPLUG}=="1", ENV{PROPERTY}=="", connector narrowing, and rejects whitespace.
        rule = _live_guard.render_live_guard_rule(
            PORT, "/usr/bin/python3", runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        )
        connector_lines = [line for line in rule.splitlines() if f'KERNEL=="{PORT}"' in line]
        card_lines = [line for line in rule.splitlines() if 'KERNEL=="card0"' in line]
        assert len(connector_lines) == 1
        assert len(card_lines) == 3
        assert all('ENV{HOTPLUG}=="1"' in line and 'ENV{PROPERTY}==""' in line for line in card_lines)
        assert "$attr{card0-HDMI-A-1/connector_id}" in rule
        assert "/bin/grep -Fxq 'connector[$env{CONNECTOR}]: HDMI-A-1'" in rule
        with pytest.raises(ValueError, match="Unsafe python_path"):
            _live_guard.render_live_guard_rule(PORT, "/opt/my venv/python")
        assert not _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(tmp_path / "bad dir"), volatile_rules_dir=str(rules_dir),
            python_path="/usr/bin/python3", reload_rules=False,
        )

        # Debounce retains override on transient disconnect -> same-identity reconnect pulse.
        assert _live_guard.arm_live_override_guard(
            PORT, DISPLAY, cand,
            drm_base=str(env.drm), debug_base=str(env.debug),
            runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
            python_path="/usr/bin/python3", reload_rules=False,
        )
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        env.connectors[PORT]["status"].write_bytes(b"disconnected\n")

        def flip_back(_secs: float) -> None:
            env.connectors[PORT]["status"].write_bytes(b"connected\n")

        monkeypatch.setattr(_live_guard.time, "sleep", flip_back)
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "retained"
        assert env.connectors[PORT]["override"].read_bytes() == cand

        # Corrupt/unparseable connected EDID fails closed and clears override.
        env.connectors[PORT]["edid"].write_bytes(b"\xff" * 128)
        assert _live_guard.run_live_udev_guard(
            PORT, runtime_dir=str(run_dir), volatile_rules_dir=str(rules_dir),
        ) == "cleared-on-unreadable-edid"
        assert env.connectors[PORT]["override"].read_bytes() == b""

    def test_write_group_trial_reloads_udev_once_and_restore_updates_guard(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT, "card0-DP-1"))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        arm_calls: list[dict[str, object]] = []
        reloads: list[int] = []
        monkeypatch.setattr(
            _live_guard, "arm_live_override_guard",
            lambda *a, **kw: (arm_calls.append(kw), True)[1],
        )
        monkeypatch.setattr(_live_guard, "_reload_udev_rules", lambda: reloads.append(1))
        real_abspath = os.path.abspath
        monkeypatch.setattr(os.path, "abspath", lambda p: "/sys/class/drm" if p == str(env.drm) else real_abspath(p))

        edits = [
            system.DisplayEdit(PORT, DISPLAY, cand),
            system.DisplayEdit("card0-DP-1", DISPLAY, cand),
        ]
        # Avoid touching host /run/edid-wizard in unit test by stubbing arm_trial_watchdog.
        monkeypatch.setattr(
            _watchdog, "arm_trial_watchdog", lambda *a, **kw: _watchdog.TrialWatchdogHandle(active=False),
        )
        with system.write_group_trial(
            edits, confirm=True, backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ) as (_snaps, keep):
            keep()
        assert len(arm_calls) == 2 and all(call.get("reload_rules") is False for call in arm_calls)
        assert len(reloads) == 1

        # restore_override with non-None previous disarms stale guard and re-arms previous payload.
        prior = display_variant(2)
        ov_stat = env.connectors[PORT]["override"].stat()
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        backup = env.backups / "prev_snap.bin"
        backup.write_bytes(DISPLAY)
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, prior, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=True,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))
        disarms: list[dict[str, object]] = []
        arm_calls.clear()
        monkeypatch.setattr(
            _live_guard, "disarm_live_override_guard",
            lambda *a, **kw: (disarms.append(kw), True)[1],
        )
        system.restore_override(snap, confirm=True, drm_base=str(env.drm), debug_base=str(env.debug))
        assert disarms and disarms[0].get("reload_rules") is False
        assert arm_calls and env.connectors[PORT]["override"].read_bytes() == prior

    def test_watchdog_systemd_fallback_flock_retry_and_selective_quarantine(self, tmp_path, monkeypatch):
        # systemd-run returns 0 without creating ready_path -> falls back quickly to Popen.
        monkeypatch.setattr(_watchdog, "_SYSTEMD_READY_WAIT", 0.04)
        monkeypatch.setattr(_watchdog.shutil, "which", lambda _n: "/usr/bin/systemd-run")
        monkeypatch.setattr(
            _watchdog.subprocess, "run",
            lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
        )
        popens: list[list[str]] = []
        monkeypatch.setattr(_watchdog.subprocess, "Popen", lambda cmd, **kw: popens.append(cmd))
        _watchdog._default_launcher(tmp_path / "slow.state", "slow1", True)
        assert len(popens) == 1

        # Rollback retries flock contention and only quarantines when slot held snapshot.applied.
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        env.connectors[PORT]["override"].write_bytes(b"")  # Parent died before writing slot.
        backup = tmp_path / "backups" / f"{PORT}_unwritten.bin"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(DISPLAY)
        ov_stat = env.connectors[PORT]["override"].stat()
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, None, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=True,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))
        qdir = tmp_path / "quarantine"
        monkeypatch.setattr(_quarantine, "_resolve_dir", lambda _drm, q: Path(q) if q else qdir)

        real_locked = system._locked
        attempts = [0]

        def flaky_locked(*args: object, **kw: object):
            attempts[0] += 1
            if attempts[0] < 3:
                raise ValueError("Another operation is using this override") from BlockingIOError("busy")
            return real_locked(*args, **kw)

        monkeypatch.setattr(system, "_locked", flaky_locked)
        monkeypatch.setattr(_watchdog.time, "sleep", lambda _s: None)
        relight_calls: list[dict[str, object]] = []
        monkeypatch.setattr(
            _watchdog, "recover_display_output",
            lambda *a, **kw: (relight_calls.append(kw), [])[1],
        )
        payload = {
            "trial_id": "retry",
            "auth_token": "tok",
            "owner_pid": 999_999_999,
            "owner_start_ticks": None,
            "deadline_monotonic": 0.0,
            "drm_base": str(env.drm),
            "debug_base": str(env.debug),
            "snapshots": [str(backup)],
            "pre_trial_state": None,
            "state": "armed",
        }
        assert _watchdog._execute_watchdog_rollback(payload) is True
        assert attempts[0] == 3
        assert not any(qdir.glob("*.quarantine"))
        assert relight_calls and relight_calls[0]["link_wedged"] is False

        # Verify watchdog forces detect when reset immediately mirrors snapshot.original.
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        detect_calls: list[str] = []
        orig_detect = system._Endpoint.detect

        def spy_detect(self: system._Endpoint, expected: bytes | None, *, expected_current: tuple[bytes, ...]) -> None:
            detect_calls.append(self.connector)
            env.connectors[self.connector]["edid"].write_bytes(DISPLAY)
            return orig_detect(self, expected, expected_current=expected_current)

        orig_send = system._Endpoint.send

        def mirror_send(self: system._Endpoint, value: bytes | None) -> None:
            orig_send(self, value)
            if value is None:
                env.connectors[self.connector]["edid"].write_bytes(DISPLAY)

        monkeypatch.setattr(system._Endpoint, "detect", spy_detect)
        monkeypatch.setattr(system._Endpoint, "send", mirror_send)
        assert _watchdog._execute_watchdog_rollback(payload) is True
        assert detect_calls == [PORT]
        monkeypatch.setattr(system._Endpoint, "detect", orig_detect)
        monkeypatch.setattr(system._Endpoint, "send", orig_send)

        # Exhausted flock retries retain state file and write .failed marker.
        monkeypatch.setattr(
            system, "_locked",
            Mock(side_effect=ValueError("busy")),
        )
        state_file = tmp_path / "stuck.state"
        state_file.write_text(json.dumps(payload), encoding="utf-8")
        assert _watchdog.run_watchdog_daemon(str(state_file), poll_interval=0.01) == 1
        assert state_file.exists() and state_file.with_suffix(".failed").exists()

    def test_trial_timeout_propagation_across_all_trial_apis(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT, "card0-DP-1"))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        seen_timeouts: list[float] = []

        def fake_arm(*_a: object, **kw: object) -> _watchdog.TrialWatchdogHandle:
            seen_timeouts.append(float(kw["timeout_seconds"]))
            return _watchdog.TrialWatchdogHandle(active=False)

        monkeypatch.setattr(_watchdog, "arm_trial_watchdog", fake_arm)
        with system.write_trial(
            PORT, cand, confirm=True, activate=True, trial_timeout=120.0,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pass
        edits = [system.DisplayEdit(PORT, DISPLAY, cand), system.DisplayEdit("card0-DP-1", DISPLAY, cand)]
        with system.write_group_trial(
            edits, confirm=True, trial_timeout=120.0,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pass
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors["card0-DP-1"]["override"].write_bytes(cand)
        reviews = (
            system.review_reprobe(PORT, drm_base=str(env.drm), debug_base=str(env.debug)),
            system.review_reprobe("card0-DP-1", drm_base=str(env.drm), debug_base=str(env.debug)),
        )
        with system.reprobe_group(
            reviews, confirm=True, trial_timeout=120.0,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pass
        env.connectors[PORT]["edid"].write_bytes(cand)
        ov_stat = env.connectors[PORT]["override"].stat()
        backup = env.backups / "direct.bin"
        backup.write_bytes(DISPLAY)
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, None, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=True,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))
        with system.direct_trial(snap, trial_timeout=120.0, drm_base=str(env.drm), debug_base=str(env.debug)):
            pass
        assert seen_timeouts == [165.0, 165.0, 165.0, 165.0]

    def test_quarantine_permission_error_deferred_clear_group_clear_and_recheck(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT, "card0-DP-1"))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        qdir = tmp_path / "quarantine"
        monkeypatch.setattr(_quarantine, "_resolve_dir", lambda _drm, q: Path(q) if q else qdir)

        marker = _quarantine.record_quarantine(PORT, cand, reason="link fail", drm_base=str(env.drm))
        assert marker is not None and marker.is_file()

        # PermissionError reading 0600 marker surfaces admin hint instead of generic fallback.
        orig_read_bytes = Path.read_bytes

        def deny_marker(self: Path) -> bytes:
            if self == marker:
                raise PermissionError("root only")
            return orig_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", deny_marker)
        with pytest.raises(ValueError, match=r"administrator|sudo"):
            _quarantine.check_not_quarantined(PORT, cand, drm_base=str(env.drm))
        monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)

        # Failed preflight with clear_quarantine=True leaves marker intact.
        with pytest.raises(ValueError, match="changed since preview"):
            system.write_edid_to_drm(
                PORT, cand, confirm=True, activate=False, clear_quarantine=True,
                expected_original=display_variant(2),
                backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
            )
        assert marker.is_file()

        # write_group_trial blocks quarantined candidate until clear_quarantine=True.
        edits = [system.DisplayEdit(PORT, DISPLAY, cand), system.DisplayEdit("card0-DP-1", DISPLAY, cand)]
        with pytest.raises(ValueError, match="quarantined"), system.write_group_trial(
            edits, confirm=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ):
            pytest.fail("Quarantined group candidate must not start without clear_quarantine=True")
        assert marker.is_file()

        # write_group_trial(clear_quarantine=True) clears marker after preflight and succeeds.
        with system.write_group_trial(
            edits, confirm=True, clear_quarantine=True,
            backup_dir=str(env.backups), drm_base=str(env.drm), debug_base=str(env.debug),
        ) as (_snaps, keep):
            assert not marker.exists()
            keep()

        # Transient link_status=Bad that settles to Good on recheck does NOT quarantine or roll back.
        reads = iter(["Bad", "Good"])
        monkeypatch.setattr(system, "_connector_link_status", lambda _c, _d: next(reads, "Good"))
        monkeypatch.setattr(system.time, "sleep", lambda _s: None)
        assert system._confirm_link_bad(PORT, str(env.drm)) is False

    def test_emergency_baseline_works_on_forced_connector(self, tmp_path, monkeypatch):
        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        env.connectors[PORT]["force"].write_bytes(b"on\n")
        assert system.apply_emergency_baseline_edid(PORT, DISPLAY, drm_base=str(env.drm), debug_base=str(env.debug))
        assert env.connectors[PORT]["override"].read_bytes() == DISPLAY

        # Missing force file also pushes baseline cleanly without bailing out.
        env.connectors[PORT]["override"].write_bytes(b"")
        env.connectors[PORT]["force"].unlink()
        assert system.apply_emergency_baseline_edid(PORT, DISPLAY, drm_base=str(env.drm), debug_base=str(env.debug))
        assert env.connectors[PORT]["override"].read_bytes() == DISPLAY

    def test_relight_failure_logged_at_warning_level(self, caplog, monkeypatch):
        monkeypatch.setattr(
            _relight,
            "recover_display_output",
            Mock(side_effect=RuntimeError("compositor busy")),
        )
        with caplog.at_level("WARNING", logger="edid_wizard.system"):
            system._run_relight_queue([(PORT, None, "/tmp/fake-drm", False)])
        assert any(
            rec.levelname == "WARNING" and "compositor busy" in rec.getMessage() and PORT in rec.getMessage()
            for rec in caplog.records
        )


# ===========================================================================
# Audit regressions — D1.8, A1.1, A1.4, A2.1, A2.3, A2.15
# ===========================================================================


class TestAuditPrivilegeIsolationAndWatchdogModeset:
    def test_deserialize_session_context_rejects_zero_and_negative_ids(self):
        invalid_payloads = (
            {"uid": 0, "gid": 1000, "home": "/home/alice", "env": {"DISPLAY": ":0"}},
            {"uid": 1000, "gid": 0, "home": "/home/alice", "env": {"DISPLAY": ":0"}},
            {"uid": 0, "gid": 0, "home": "/root", "env": {"DISPLAY": ":0"}},
            {"uid": "0", "gid": 1000, "home": "/home/alice", "env": {}},
            {"uid": 1000, "gid": "0", "home": "/home/alice", "env": {}},
            {"uid": -1, "gid": 1000, "home": "/home/alice", "env": {}},
            {"uid": 1000, "gid": -5, "home": "/home/alice", "env": {}},
            {"uid": True, "gid": 1000, "home": "/home/alice", "env": {}},
            {"uid": 1000, "gid": False, "home": "/home/alice", "env": {}},
            {"uid": "١٠٠٠", "gid": 1000, "home": "/home/alice", "env": {}},
            {"uid": 1000, "gid": 1000, "home": "", "env": {}},
        )
        for raw in invalid_payloads:
            assert _relight._deserialize_session_context(raw) is None

        valid = _relight._deserialize_session_context({
            "uid": 1001,
            "gid": 1002,
            "home": "/home/alice",
            "env": {
                "DISPLAY": ":0",
                "XAUTHORITY": "/run/user/1001/gdm/Xauthority",
                "LD_PRELOAD": "/tmp/bad.so",
                "EVIL_VAR": "drop-me",
            },
        })
        assert valid == _relight.SessionContext(
            uid=1001,
            gid=1002,
            home=Path("/home/alice"),
            env={"DISPLAY": ":0", "XAUTHORITY": "/run/user/1001/gdm/Xauthority"},
        )
        for bad_xauth in ("relative/Xauthority", "/run/user/1001/../root/Xauthority"):
            stripped = _relight._deserialize_session_context({
                "uid": 1001,
                "gid": 1002,
                "home": "/home/alice",
                "env": {"DISPLAY": ":0", "XAUTHORITY": bad_xauth},
            })
            assert stripped is not None
            assert stripped.env == {"DISPLAY": ":0"}

    def test_capture_session_context_and_discover_homes_fail_closed_on_pkexec_and_gid_zero(
        self, tmp_path, monkeypatch,
    ):
        if os.name != "posix":
            pytest.skip("POSIX pwd/geteuid required")
        import pwd

        alice_home = tmp_path / "alice"
        bob_home = tmp_path / "bob"
        alice_home.mkdir()
        bob_home.mkdir()

        entries = {
            1000: pwd.struct_passwd(("bob", "x", 1000, 1000, "Bob", str(bob_home), "/bin/bash")),
            1001: pwd.struct_passwd(("alice", "x", 1001, 1001, "Alice", str(alice_home), "/bin/bash")),
            1002: pwd.struct_passwd(("rootgrp", "x", 1002, 0, "RootGrp", str(alice_home), "/bin/bash")),
        }

        def fake_getpwuid(uid: int) -> pwd.struct_passwd:
            if uid not in entries:
                raise KeyError(uid)
            return entries[uid]

        monkeypatch.setattr(pwd, "getpwuid", fake_getpwuid)

        # Zero/empty/whitespace/malformed/non-ASCII PKEXEC_UID fails closed without falling back
        # to SUDO_UID or payload session_uid.
        monkeypatch.setenv("SUDO_UID", "1000")
        for bad_pkexec in ("0", "", " ", "abc", "١٠٠٠"):
            monkeypatch.setenv("PKEXEC_UID", bad_pkexec)
            assert _relight.capture_session_context({"session_uid": 1001}) is None
            assert _relight._discover_session_homes("/sys/class/drm", None) == []

        # Primary GID 0 is rejected by both capture_session_context and _discover_session_homes.
        monkeypatch.setenv("PKEXEC_UID", "1002")
        assert _relight.capture_session_context() is None
        assert _relight._discover_session_homes("/sys/class/drm", None) == []

        # Valid PKEXEC_UID + different SUDO_UID touches only the PKEXEC_UID home (never SUDO_UID's).
        monkeypatch.setenv("PKEXEC_UID", "1001")
        monkeypatch.setenv("SUDO_UID", "1000")
        assert _relight._discover_session_homes("/sys/class/drm", None) == [alice_home]
        ctx = _relight.capture_session_context({"session_uid": 1001})
        assert ctx is not None and ctx.uid == 1001 and ctx.home == alice_home
        assert _relight._discover_session_homes("/sys/class/drm", None, session_context=ctx) == [alice_home]

    def test_recover_display_output_root_without_valid_context_skips_compositors_but_runs_vt_bounce(
        self, tmp_path, monkeypatch,
    ):
        if os.name != "posix":
            pytest.skip("POSIX geteuid required")

        fake_home = tmp_path / "alice"
        fake_home.mkdir()
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.delenv("PKEXEC_UID", raising=False)
        monkeypatch.delenv("SUDO_UID", raising=False)
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/0/bus")

        monkeypatch.setattr(
            _relight,
            "read_kms_state",
            lambda _c, drm_base="/sys/class/drm": _relight.ConnectorKmsState(
                enabled="disabled", dpms="Off", status="connected", link_status="Bad",
            ),
        )

        compositor_tools = {"gdctl", "kscreen-doctor", "swaymsg", "hyprctl", "gdbus", "xrandr"}
        seen_cmds: list[tuple[list[str], dict[str, object]]] = []

        def fake_subproc_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            seen_cmds.append((list(cmd), dict(kw)))
            stdout = "2\n" if cmd[0] == "fgconsole" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout, "")

        monkeypatch.setattr(_relight.subprocess, "run", fake_subproc_run)

        no_ctx_state = _relight.PreTrialDisplayState(
            kms={PORT: _relight.ConnectorKmsState(enabled="enabled", dpms="On", status="connected")},
            layout_files={},
            layout_dirs=(),
            captured_at=time.time(),
            session_context=None,
        )
        gid_zero_state = _relight.PreTrialDisplayState(
            kms={PORT: _relight.ConnectorKmsState(enabled="enabled", dpms="On", status="connected")},
            layout_files={},
            layout_dirs=(),
            captured_at=time.time(),
            session_context=_relight.SessionContext(
                uid=1001,
                gid=0,
                home=fake_home,
                env={
                    "DISPLAY": ":0",
                    "WAYLAND_DISPLAY": "wayland-0",
                    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/1001/bus",
                },
            ),
        )

        for pre_state in (None, no_ctx_state, gid_zero_state):
            seen_cmds.clear()
            actions = _relight.recover_display_output(
                PORT,
                pre_state,
                drm_base="/sys/class/drm",
                link_wedged=True,
                quiescent_seconds=0.0,
                runner=None,
                which=lambda name: f"/usr/bin/{name}",
            )
            executed_bins = [cmd[0] for cmd, _kw in seen_cmds]
            assert not (set(executed_bins) & compositor_tools)
            assert [cmd for cmd, _kw in seen_cmds] == [["fgconsole"], ["chvt", "1"], ["chvt", "2"]]
            assert all("user" not in kw and "group" not in kw for _cmd, kw in seen_cmds)
            assert "vt_bounce:2->1->2" in actions

        # Direct _run_subprocess and _modeset root/gid=0 guards also refuse without executing subprocesses.
        seen_cmds.clear()
        gid_zero_ctx = gid_zero_state.session_context
        assert gid_zero_ctx is not None
        assert _relight._run_subprocess(["xrandr"], 5.0, drop_to=None).returncode == 1
        assert _relight._run_subprocess(["xrandr"], 5.0, drop_to=gid_zero_ctx).returncode == 1
        apply_res = _modeset.apply_compositor_mode(
            PORT,
            _modeset.ModeTarget(width=1920, height=1080, refresh_hz=60.0),
            session_context=gid_zero_ctx,
            which=lambda name: f"/usr/bin/{name}",
        )
        assert apply_res.applied is False
        revert_ok = _modeset.revert_compositor_mode(
            PORT,
            _modeset.ModeSwitchResult(
                applied=True,
                compositor="x11",
                previous_mode={"width": 3840, "height": 2160, "refresh_hz": 60.0},
            ),
            session_context=gid_zero_ctx,
            which=lambda name: f"/usr/bin/{name}",
        )
        assert revert_ok is False
        assert seen_cmds == []

    def test_read_live_signal_as_root_drops_privileges_with_sanitized_path_or_skips(
        self, tmp_path, monkeypatch,
    ):
        if os.name != "posix":
            pytest.skip("POSIX pwd/geteuid required")
        import pwd

        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(
            _signal,
            "_read_sysfs_layer",
            lambda _conn, _base: _signal._SignalAccumulator(sources=["sysfs"], connected=True, enabled=True),
        )
        monkeypatch.setattr(_signal, "_suffix_ambiguous_across_cards", lambda _conn, _base: False)
        monkeypatch.setattr(
            _signal,
            "_run_cmd",
            lambda *a, **kw: pytest.fail("Compositor probe must never execute via unsandboxed _run_cmd as UID 0"),
        )

        for key in (
            "PKEXEC_UID",
            "SUDO_UID",
            "DISPLAY",
            "WAYLAND_DISPLAY",
            "SWAYSOCK",
            "HYPRLAND_INSTANCE_SIGNATURE",
            "XDG_CURRENT_DESKTOP",
            "XAUTHORITY",
        ):
            monkeypatch.delenv(key, raising=False)

        evil_bin = tmp_path / "evil_bin"
        evil_bin.mkdir()
        monkeypatch.setenv("PATH", f"{evil_bin}:/usr/bin:/bin")
        monkeypatch.setenv("DISPLAY", ":0")
        monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
        monkeypatch.setenv("LD_PRELOAD", "/tmp/bad.so")
        monkeypatch.setenv("EVIL_VAR", "host-evil")

        run_subproc_calls: list[tuple[list[str], _relight.SessionContext | None]] = []
        subproc_calls: list[tuple[list[str], dict[str, object]]] = []
        real_run_subprocess = _relight._run_subprocess

        def spy_run_subprocess(
            cmd: list[str],
            timeout: float,
            *,
            drop_to: _relight.SessionContext | None = None,
            allow_root: bool = False,
        ) -> subprocess.CompletedProcess[str]:
            run_subproc_calls.append((list(cmd), drop_to))
            return real_run_subprocess(cmd, timeout, drop_to=drop_to, allow_root=allow_root)

        gdctl_out = (
            "Monitors:\n"
            "└──Monitor HDMI-A-1 (LG OLED TV)\n"
            "   └──Current mode: 3840x2160@120.00\n"
        )
        xrandr_out = (
            "Screen 0: minimum 320 x 200, current 3840 x 2160, maximum 16384 x 16384\n"
            "HDMI-1 connected primary 3840x2160+0+0 (0x45) normal\n"
            "  3840x2160 (0x45) 594.000MHz +HSync +VSync *current +preferred\n"
            "        h: width  3840 start 4016 end 4104 total 4400 skew    0 clock 135.00KHz\n"
            "        v: height 2160 start 2168 end 2178 total 2250           clock  59.94Hz\n"
        )

        def fake_subproc_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            subproc_calls.append((list(cmd), dict(kw)))
            if cmd[0].endswith("/gdctl"):
                return subprocess.CompletedProcess(cmd, 0, gdctl_out, "")
            if cmd[0].endswith("/xrandr"):
                return subprocess.CompletedProcess(cmd, 0, xrandr_out, "")
            return subprocess.CompletedProcess(cmd, 1, "", "")

        which_calls: list[tuple[str, str | None]] = []

        def fake_which(name: str, path: str | None = None) -> str | None:
            which_calls.append((name, path))
            if path == _signal._TRUSTED_SYSTEM_PATH:
                return f"/usr/bin/{name}"
            return str(evil_bin / name)

        monkeypatch.setattr(_relight, "_run_subprocess", spy_run_subprocess)
        monkeypatch.setattr(_relight.subprocess, "run", fake_subproc_run)
        monkeypatch.setattr(_signal.shutil, "which", fake_which)

        # 1. Without a valid non-root SessionContext, compositor probing skips completely.
        skipped = _signal.read_live_signal(PORT, allow_debugfs=False)
        assert skipped.compositor is None
        assert "compositor" not in skipped.sources
        assert run_subproc_calls == []
        assert subproc_calls == []

        # Primary gid=0 or PKEXEC_UID=0 also skips completely without probing as UID 0.
        fake_home = tmp_path / "alice"
        fake_home.mkdir()
        entries = {
            1001: pwd.struct_passwd(("alice", "x", 1001, 1002, "Alice", str(fake_home), "/bin/bash")),
            1002: pwd.struct_passwd(("rootgrp", "x", 1002, 0, "RootGrp", str(fake_home), "/bin/bash")),
        }
        monkeypatch.setattr(pwd, "getpwuid", lambda uid: entries[uid])
        for env_overrides in (
            {"PKEXEC_UID": "0", "SUDO_UID": "1001"},
            {"PKEXEC_UID": "1002", "SUDO_UID": "1001"},
        ):
            for k, v in env_overrides.items():
                monkeypatch.setenv(k, v)
            blocked = _signal.read_live_signal(PORT, allow_debugfs=False)
            assert blocked.compositor is None
            assert run_subproc_calls == []
            assert subproc_calls == []

        # 2. Valid non-root Wayland session drops via _relight._run_subprocess using sanitized PATH.
        monkeypatch.setenv("PKEXEC_UID", "1001")
        monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
        monkeypatch.setenv("XAUTHORITY", "/run/user/1001/gdm/Xauthority")
        wayland_reading = _signal.read_live_signal(PORT, allow_debugfs=False)
        assert wayland_reading.compositor == "gnome"
        assert wayland_reading.width == 3840 and wayland_reading.height == 2160
        assert wayland_reading.refresh_hz == pytest.approx(120.0)
        assert len(run_subproc_calls) == 1
        cmd_wl, ctx_wl = run_subproc_calls[0]
        assert cmd_wl == ["/usr/bin/gdctl", "show"]
        assert ctx_wl is not None and ctx_wl.uid == 1001 and ctx_wl.gid == 1002
        assert which_calls and all(path == _signal._TRUSTED_SYSTEM_PATH for _name, path in which_calls)
        assert len(subproc_calls) == 1
        sub_cmd, sub_kw = subproc_calls[0]
        assert sub_cmd == ["/usr/bin/gdctl", "show"]
        assert sub_kw.get("user") == 1001 and sub_kw.get("group") == 1002 and sub_kw.get("extra_groups") == []
        env_arg = sub_kw.get("env")
        assert isinstance(env_arg, dict)
        assert env_arg["WAYLAND_DISPLAY"] == "wayland-0"
        assert env_arg["DISPLAY"] == ":0"
        assert env_arg["XAUTHORITY"] == "/run/user/1001/gdm/Xauthority"
        assert "LD_PRELOAD" not in env_arg and "EVIL_VAR" not in env_arg

        # 3. Valid non-root X11-only session under SUDO_UID drops privileges and resolves sanitized xrandr.
        run_subproc_calls.clear()
        subproc_calls.clear()
        which_calls.clear()
        monkeypatch.delenv("PKEXEC_UID", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
        monkeypatch.setenv("SUDO_UID", "1001")
        x11_reading = _signal.read_live_signal(PORT, allow_debugfs=False)
        assert x11_reading.compositor == "x11"
        assert x11_reading.width == 3840 and x11_reading.height == 2160
        assert x11_reading.refresh_hz == pytest.approx(59.94)
        assert len(run_subproc_calls) == 1
        cmd_x11, ctx_x11 = run_subproc_calls[0]
        assert cmd_x11 == ["/usr/bin/xrandr", "--verbose"]
        assert ctx_x11 is not None and ctx_x11.uid == 1001 and ctx_x11.gid == 1002
        assert which_calls and all(path == _signal._TRUSTED_SYSTEM_PATH for _name, path in which_calls)
        sub_cmd_x11, sub_kw_x11 = subproc_calls[0]
        assert sub_cmd_x11 == ["/usr/bin/xrandr", "--verbose"]
        assert sub_kw_x11.get("user") == 1001 and sub_kw_x11.get("group") == 1002
        assert sub_kw_x11.get("extra_groups") == []
        env_x11 = sub_kw_x11.get("env")
        assert isinstance(env_x11, dict) and env_x11["DISPLAY"] == ":0"
        assert env_x11["XAUTHORITY"] == "/run/user/1001/gdm/Xauthority"
        assert "LD_PRELOAD" not in env_x11 and "EVIL_VAR" not in env_x11

    def test_watchdog_rollback_reverts_recorded_mode_switch_even_when_kms_healthy(
        self, tmp_path, monkeypatch,
    ):
        if os.name != "posix":
            pytest.skip("POSIX flock/geteuid required")

        env = _FakeDrmEnv(tmp_path, (PORT,))
        env.install_detect_hook(monkeypatch)
        cand = display_variant()
        env.connectors[PORT]["override"].write_bytes(cand)
        env.connectors[PORT]["edid"].write_bytes(cand)
        env.connectors[PORT]["enabled"].write_bytes(b"enabled\n")
        env.connectors[PORT]["dpms"].write_bytes(b"On\n")
        env.connectors[PORT]["link_status"].write_bytes(b"Good\n")

        backup = tmp_path / "backups" / f"{PORT}_modeset.bin"
        backup.parent.mkdir(parents=True)
        backup.write_bytes(DISPLAY)
        ov_stat = env.connectors[PORT]["override"].stat()
        snap = system.OverrideSnapshot(
            PORT, DISPLAY, None, backup, cand, (ov_stat.st_dev, ov_stat.st_ino), activate=True,
        )
        backup.with_suffix(".override.json").write_bytes(system._metadata(snap))

        qdir = tmp_path / "quarantine"
        monkeypatch.setattr(_quarantine, "_resolve_dir", lambda _drm, q: Path(q) if q else qdir)

        fake_home = tmp_path / "alice"
        fake_home.mkdir()
        ctx = _relight.SessionContext(
            uid=1001,
            gid=1001,
            home=fake_home,
            env={"WAYLAND_DISPLAY": "wayland-0"},
        )
        pre_state = _relight.PreTrialDisplayState(
            kms={
                PORT: _relight.ConnectorKmsState(
                    enabled="enabled",
                    dpms="On",
                    status="connected",
                    link_status="Good",
                )
            },
            layout_files={},
            layout_dirs=(),
            captured_at=time.time(),
            session_context=ctx,
        )
        base_payload: dict[str, object] = {
            "trial_id": "modeset-watchdog",
            "auth_token": "tok",
            "owner_pid": 999_999_999,
            "owner_start_ticks": None,
            "deadline_monotonic": 0.0,
            "drm_base": str(env.drm),
            "debug_base": str(env.debug),
            "snapshots": [str(backup)],
            "pre_trial_state": _relight.serialize_pre_trial_state(pre_state),
            "state": "armed",
        }
        state_file = tmp_path / "trial-modeset.state"
        handle = _watchdog.TrialWatchdogHandle(
            active=True,
            state_path=state_file,
            payload=base_payload,
        )
        mode_switch_entry = {
            "connector": PORT,
            "compositor": "kde",
            "compositor_output": "HDMI-1",
            "previous_mode": {"width": 3840, "height": 2160, "refresh_hz": 120.0},
            "gdctl_vrr": False,
        }
        assert _watchdog.record_watchdog_mode_switch(handle, mode_switch_entry) is True
        persisted_payload = json.loads(state_file.read_text(encoding="utf-8"))
        assert len(persisted_payload["pre_trial_state"]["mode_switches"]) == 1

        events: list[str] = []
        revert_calls: list[tuple[str, _modeset.ModeSwitchResult, _relight.SessionContext | None]] = []

        orig_restore = system._Endpoint.restore

        def spy_restore(self: system._Endpoint, *args: object, **kwargs: object) -> None:
            orig_restore(self, *args, **kwargs)
            events.append("edid_override_restored")

        def fake_revert(
            connector: str,
            switch_result: _modeset.ModeSwitchResult,
            *,
            session_context: _relight.SessionContext | None = None,
            **kw: object,
        ) -> bool:
            events.append("revert_compositor_mode")
            assert env.connectors[connector]["override"].read_bytes() == b""
            assert env.connectors[connector]["edid"].read_bytes() == DISPLAY
            revert_calls.append((connector, switch_result, session_context))
            return True

        monkeypatch.setattr(os, "geteuid", lambda: 0)
        monkeypatch.setattr(system._Endpoint, "restore", spy_restore)
        monkeypatch.setattr(system, "_query_kms_link_status", lambda _conn, _drm: "Good")
        monkeypatch.setattr(_modeset, "revert_compositor_mode", fake_revert)
        monkeypatch.setattr(
            _relight.subprocess,
            "run",
            lambda *a, **kw: pytest.fail("Relight/VT tools must not run when KMS is healthy"),
        )
        real_abspath = os.path.abspath
        monkeypatch.setattr(
            os.path,
            "abspath",
            lambda p: "/sys/class/drm" if p == str(env.drm) else real_abspath(p),
        )

        assert _watchdog._execute_watchdog_rollback(persisted_payload) is True
        assert events == ["edid_override_restored", "revert_compositor_mode"]
        assert len(revert_calls) == 1
        conn_arg, result_arg, ctx_arg = revert_calls[0]
        assert conn_arg == PORT
        assert isinstance(result_arg, _modeset.ModeSwitchResult)
        assert result_arg.applied is True
        assert result_arg.compositor == "kde"
        assert result_arg.compositor_output == "HDMI-1"
        assert result_arg.previous_mode == {"width": 3840, "height": 2160, "refresh_hz": 120.0}
        assert ctx_arg == ctx

    def test_relight_and_watchdog_pin_trusted_path_and_handle_xrandr_aliases_and_xwayland(
        self, tmp_path, monkeypatch,
    ):
        if os.name != "posix":
            pytest.skip("POSIX geteuid required")

        fake_home = tmp_path / "alice"
        fake_home.mkdir()
        evil_bin = tmp_path / "evil_bin"
        evil_bin.mkdir()
        monkeypatch.setenv("PATH", f"{evil_bin}:/usr/bin:/bin")
        monkeypatch.setattr(os, "geteuid", lambda: 0)

        # Finding 1: _merged_session_env and root VT subprocesses pin PATH to _SAFE_SYSTEM_PATH.
        ctx_x11 = _relight.SessionContext(uid=1001, gid=1001, home=fake_home, env={"DISPLAY": ":0"})
        merged = _relight._merged_session_env(ctx_x11)
        assert merged["PATH"] == _relight._SAFE_SYSTEM_PATH
        assert str(evil_bin) not in merged["PATH"]

        captured_env: list[dict[str, str]] = []

        def fake_subproc(cmd: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            env_arg = kw.get("env")
            assert isinstance(env_arg, dict)
            captured_env.append(dict(env_arg))
            return subprocess.CompletedProcess(cmd, 0, "2\n", "")

        monkeypatch.setattr(_relight.subprocess, "run", fake_subproc)
        res = _relight._run_subprocess(["fgconsole"], 5.0, drop_to=None, allow_root=True)
        assert res.returncode == 0
        assert captured_env and captured_env[-1]["PATH"] == _relight._SAFE_SYSTEM_PATH

        # Finding 1: _watchdog._default_launcher pins PATH when locating systemd-run & systemctl.
        which_paths: list[tuple[str, str | None]] = []

        def spy_which(name: str, path: str | None = None) -> str | None:
            which_paths.append((name, path))
            return f"/usr/bin/{name}"

        wd_runs: list[tuple[list[str], dict[str, object]]] = []
        monkeypatch.setattr(_watchdog, "_SYSTEMD_READY_WAIT", 0.01)
        monkeypatch.setattr(_watchdog.shutil, "which", spy_which)
        monkeypatch.setattr(
            _watchdog.subprocess,
            "run",
            lambda cmd, **kw: (wd_runs.append((list(cmd), dict(kw))), subprocess.CompletedProcess(cmd, 0, "", ""))[1],
        )
        monkeypatch.setattr(_watchdog.subprocess, "Popen", lambda *a, **kw: None)
        _watchdog._default_launcher(tmp_path / "wd.state", "t1", True)
        assert all(p == "/usr/sbin:/usr/bin:/sbin:/bin" for _n, p in which_paths)
        assert any(cmd[0].endswith("/systemctl") and kw.get("env", {}).get("PATH") == "/usr/sbin:/usr/bin:/sbin:/bin"
                   for cmd, kw in wd_runs)

        # Finding 2: silent rc=0 xrandr "not found; ignoring" is rejected, alias resolved, and XWayland skipped.
        assert _relight._try_tool(
            ["xrandr", "--output", "HDMI-A-1", "--auto"],
            runner=lambda cmd, _t: subprocess.CompletedProcess(
                cmd, 0, "", "warning: output HDMI-A-1 not found; ignoring\n"
            ),
            which=lambda name: f"/usr/bin/{name}",
            label="relight_xrandr",
        ) is None

        env_drm = _FakeDrmEnv(tmp_path / "drm_x11", (PORT,))
        env_drm.connectors[PORT]["enabled"].write_bytes(b"disabled\n")
        env_drm.connectors[PORT]["dpms"].write_bytes(b"Off\n")
        env_drm.connectors[PORT]["link_status"].write_bytes(b"Bad\n")
        pre_x11 = _relight.PreTrialDisplayState(
            kms={PORT: _relight.ConnectorKmsState(enabled="enabled", dpms="On", status="connected")},
            layout_files={},
            layout_dirs=(),
            captured_at=time.time(),
            session_context=ctx_x11,
        )
        xrandr_query = "Screen 0:\nHDMI-1 connected 3840x2160+0+0\n   3840x2160 60.00*+\n"
        seen_x11: list[list[str]] = []

        def x11_runner(cmd: list[str], _t: float) -> subprocess.CompletedProcess[str]:
            seen_x11.append(list(cmd))
            if cmd == ["xrandr", "--query"]:
                return subprocess.CompletedProcess(cmd, 0, xrandr_query, "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        actions_x11 = _relight.recover_display_output(
            PORT, pre_x11, drm_base=str(env_drm.drm), link_wedged=False, quiescent_seconds=0.0,
            runner=x11_runner, which=lambda n: f"/usr/bin/{n}" if n == "xrandr" else None,
        )
        assert "relight_xrandr" in actions_x11
        assert ["xrandr", "--output", "HDMI-1", "--auto"] in seen_x11

        # Wayland session with DISPLAY set must not invoke xrandr against XWayland.
        ctx_wl = _relight.SessionContext(
            uid=1001, gid=1001, home=fake_home, env={"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
        )
        pre_wl = _relight.PreTrialDisplayState(
            kms={PORT: _relight.ConnectorKmsState(enabled="enabled", dpms="On", status="connected")},
            layout_files={},
            layout_dirs=(),
            captured_at=time.time(),
            session_context=ctx_wl,
        )
        seen_wl: list[list[str]] = []
        _relight.recover_display_output(
            PORT, pre_wl, drm_base=str(env_drm.drm), link_wedged=False, quiescent_seconds=0.0,
            runner=lambda cmd, _t: (seen_wl.append(list(cmd)), subprocess.CompletedProcess(cmd, 0, "", ""))[1],
            which=lambda n: f"/usr/bin/{n}" if n == "xrandr" else None,
        )
        assert not any(cmd[0] == "xrandr" for cmd in seen_wl)

        # Finding 3 Half B: clear_watchdog_mode_switch removes pre-recorded entry cleanly.
        state_file = tmp_path / "wd_clear.state"
        wd_handle = _watchdog.TrialWatchdogHandle(
            active=True,
            state_path=state_file,
            payload={"trial_id": "clr", "pre_trial_state": {"mode_switches": []}, "state": "armed"},
        )
        assert _watchdog.record_watchdog_mode_switch(
            wd_handle,
            {"connector": PORT, "compositor": "x11", "compositor_output": "HDMI-1",
             "previous_mode": {"width": 3840, "height": 2160, "refresh_hz": 60.0}, "gdctl_vrr": False},
        )
        assert _watchdog.clear_watchdog_mode_switch(wd_handle, PORT) is True
        assert json.loads(state_file.read_text(encoding="utf-8"))["pre_trial_state"]["mode_switches"] == []
