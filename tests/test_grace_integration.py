"""Exercise the generated trial command, activation, confirmation and rollback with isolated paths."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from contextlib import suppress
from pathlib import Path

import pytest

from edid_wizard import cli as cli_mod
from edid_wizard import persist as _persist
from edid_wizard import system
from edid_wizard._bootloader_backends import SystemdBootBackend
from edid_wizard._errors import PersistError
from edid_wizard.persist import render_grace_unit
from edid_wizard.persist.apply import apply_installed
from tests.persist_lab import DISPLAY, PORT, Lab, display_variant


@pytest.fixture()
def lab(tmp_path, tmp_path_factory, monkeypatch):
    device = Lab(tmp_path, monkeypatch, kernel_root=tmp_path_factory.mktemp("kernel"))
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: device.active)
    return device


def _assert_no_historical_bug_literals(body: str, where: str) -> None:
    for literal in ("grubby --update-kernel", "dracut --regenerate-all"):
        assert literal not in body, f"{where} contains a hard-coded boot adapter: {literal}"


def _systemd_analyze_usable() -> bool:
    """Return True iff `systemd-analyze verify` can actually run."""
    if os.name != "posix" or shutil.which("systemd-analyze") is None:
        return False
    try:
        r = subprocess.run(
            ["systemd-analyze", "--version"],
            capture_output=True, text=True, timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    if r.returncode != 0:
        return False
    import tempfile
    with tempfile.NamedTemporaryFile(
        "w", suffix=".service", delete=False,
    ) as fh:
        fh.write(
            "[Unit]\n[Service]\nExecStart=/bin/true\n"
            "[Install]\nWantedBy=multi-user.target\n"
        )
        probe_path = fh.name
    try:
        r = subprocess.run(
            ["systemd-analyze", "verify", probe_path],
            capture_output=True, text=True, timeout=10,
        )
        if "Failed to setup working directory" in r.stderr:
            return False
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    finally:
        with suppress(OSError):
            os.unlink(probe_path)
    return True


@pytest.mark.skipif(
    not _systemd_analyze_usable(),
    reason="systemd-analyze not installed or sandboxed",
)
def test_grace_unit_passes_systemd_analyze(tmp_path):
    """W8.F: the rendered grace-revert unit must pass `systemd-analyze
    verify` — catches malformed syntax, invalid directive names, bad
    dependency ordering, and condition typos at test time."""
    stub_binary = tmp_path / "edid-wizard"
    stub_binary.write_text("#!/bin/sh\nexit 0\n")
    stub_binary.chmod(0o755)

    unit_text = render_grace_unit(
        "card0-HDMI-A-1",
        state_dir=str(tmp_path),
        service_dir=str(tmp_path),
        rehearsal_marker_dir=str(tmp_path),
        binary=str(stub_binary),
    )
    unit_path = (
        tmp_path / "edid-wizard-grace-revert-card0-HDMI-A-1.service"
    )
    unit_path.write_text(unit_text)

    _assert_no_historical_bug_literals(unit_text, "render_grace_unit body")

    result = subprocess.run(
        ["systemd-analyze", "verify", str(unit_path)],
        capture_output=True, text=True, timeout=30,
    )

    benign_substrings = (
        "is not installed",
        "Cannot add dependency",
        "Failed to add dependency",
    )
    host_unit_prefixes = (
        "/usr/lib/systemd/",
        "/lib/systemd/",
        "/etc/systemd/",
        "/run/systemd/",
    )
    tmp_dir = str(tmp_path)
    stderr_lines = [
        line for line in result.stderr.splitlines()
        if line.strip()
        and not any(b in line for b in benign_substrings)
        and not (
            line.lstrip().startswith(host_unit_prefixes)
            and unit_path.name not in line
            and tmp_dir not in line
        )
    ]
    assert result.returncode == 0, (
        f"systemd-analyze verify failed (rc={result.returncode}):\n"
        f"stdout: {result.stdout}\nstderr: {result.stderr}"
    )
    assert stderr_lines == [], (
        "systemd-analyze verify produced warnings:\n"
        + "\n".join(stderr_lines)
    )


def _persist_args(
    tmp_path: Path, *, rehearse: bool = False, dry_run: bool = False,
    grace: bool = False, confirm: bool = True,
) -> argparse.Namespace:
    edid_file = tmp_path / "edid.bin"
    edid_file.write_bytes(DISPLAY)
    return argparse.Namespace(
        command="persist",
        connector="card0-HDMI-A-1",
        edid_file=None if rehearse else str(edid_file),
        method="systemd",
        confirm=confirm,
        dry_run=dry_run,
        rehearse=rehearse,
        grace=grace,
        oneshot=False,
    )


@pytest.mark.parametrize("confirm", [True, False])
def test_persist_rehearsal_only_arms_recovery(tmp_path, monkeypatch, capsys, lab, confirm):
    real_install = _persist.install_grace_rehearsal_unit

    def install(connector, *, confirm, method, **kwargs):
        return real_install(
            connector, confirm=confirm, method=method, service_dir=lab.roots.services,
            state_dir=lab.roots.state, rehearsal_marker_dir=lab.roots.rehearsal,
        )

    monkeypatch.setattr(_persist, "install_grace_rehearsal_unit", install)
    for name in ("install_firmware_edid", "install_systemd_override", "install_udev_override"):
        monkeypatch.setattr(_persist, name, forbid_install)
    args = _persist_args(tmp_path, rehearse=True, grace=True, confirm=confirm)
    if not confirm:
        assert cli_mod.cmd_persist(args) != 0
        assert not any(p.exists() for p in lab.roots.grace_files(PORT))
        return
    assert cli_mod.cmd_persist(args) == 0, capsys.readouterr().err
    marker, boot, trial, unit = lab.roots.grace_files(PORT)
    assert marker.exists() and boot.exists() and not trial.exists()
    body = unit.read_text()
    assert "ExecStart=" in body and f"grace-revert {PORT}" in body and "--rehearse" in body
    assert f"--rehearsal-marker-dir={lab.roots.rehearsal}" in body
    _assert_no_historical_bug_literals(body, "installed rehearsal unit")
    assert not lab.writes and not lab.loader.args and not lab.image.registered
    for method in ("firmware", "systemd", "udev"):
        assert not any(path.exists() for path in lab.roots.primary(PORT, method))


def forbid_install(*args, **kwargs):
    pytest.fail("preview or rehearsal attempted to write an override")


def test_persist_rehearse_requires_grace(tmp_path, capsys, lab):
    """--rehearse implies --grace by default and rejects disabling it."""
    no_grace_args = _persist_args(tmp_path, rehearse=True, grace=False)
    no_grace_args.no_grace = True
    assert cli_mod.cmd_persist(no_grace_args) == 64
    assert "--no-grace cannot be combined with --rehearse" in capsys.readouterr().err

    oneshot_args = _persist_args(tmp_path, rehearse=True, grace=False)
    oneshot_args.oneshot = True
    assert cli_mod.cmd_persist(oneshot_args) == 64
    err = capsys.readouterr().err
    assert "--rehearse requires --grace" in err

    implicit_args = _persist_args(tmp_path, rehearse=True, grace=False, dry_run=True, confirm=False)
    assert cli_mod.cmd_persist(implicit_args) == 0
    assert "Recovery rehearsal" in capsys.readouterr().out


def test_persist_rehearse_and_dry_run_are_mutually_exclusive(
    tmp_path, capsys, lab,
):
    args = _persist_args(
        tmp_path, rehearse=True, dry_run=True, grace=True,
    )
    rc = cli_mod.cmd_persist(args)
    assert rc == 64
    err = capsys.readouterr().err
    assert "mutually exclusive" in err


# ---------------------------------------------------------------------------
@pytest.mark.parametrize("keep", [False, True])
def test_rehearsal_logs_in_override_directory(lab, keep):
    result = lab.rehearse()
    unit = result.path.read_text()
    _assert_no_historical_bug_literals(unit, "installed rehearsal unit")
    assert lab.reboot(result, rehearse=True) == "record-test-boot"
    if keep:
        assert _persist.confirm_grace(
            PORT, state_dir=lab.roots.state, confirm=True, expected_installation_id=result.installation_id,
        )
        outcome = "committed"
    else:
        assert lab.reboot(result, rehearse=True) == "reverted-rehearse"
        outcome = "reverted"
    logs = list(Path(lab.roots.rehearsal).glob(f"rehearsal-{outcome}-{PORT}-*.log"))
    assert len(logs) == 1 and f"outcome=would-{outcome}" in logs[0].read_text()
    assert not result.path.exists() and not lab.writes


def test_persist_dry_run_prints_unit_content(tmp_path, capsys, lab):
    args = _persist_args(tmp_path, dry_run=True, confirm=False, grace=True)
    args.verbose = True
    assert cli_mod.cmd_persist(args) == 0
    out = capsys.readouterr().out
    assert "Dry run" in out and "ExecStart=" in out
    assert f"-I -m edid_wizard grace-revert {PORT}" in out
    assert f"pending-{PORT}" in out and f"install-bootid-{PORT}" in out
    for forbidden in ("TTYPath=", "StandardInput=tty", "_grace-confirm"):
        assert forbidden not in out
    _assert_no_historical_bug_literals(out, "dry run")


def test_persist_dry_run_writes_no_files(tmp_path, monkeypatch, lab):
    for name in (
        "install_firmware_edid", "install_systemd_override", "install_udev_override", "install_grace_rehearsal_unit",
    ):
        monkeypatch.setattr(_persist, name, forbid_install)
    args = _persist_args(tmp_path, dry_run=True, confirm=False, grace=True)
    args.verbose = True
    assert cli_mod.cmd_persist(args) == 0
    assert list(tmp_path.iterdir()) == [tmp_path / "edid.bin"]
    assert not lab.writes


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("keep", [True, False])
def test_install_trial_keep_or_revert(lab, method, keep):
    result = lab.install(method, display_variant(), install_grace=True)
    marker, boot, trial, unit = lab.roots.grace_files(PORT)
    _assert_no_historical_bug_literals(unit.read_text(), "installed grace unit")
    assert result.path.exists() and marker.exists() and boot.exists()
    assert lab.reboot(result) == "record-test-boot"
    assert trial.read_text().strip() == lab.boot
    assert apply_installed(PORT, result.installation_id, state_dir=lab.roots.state)
    if keep:
        assert _persist.confirm_grace(
            PORT, state_dir=lab.roots.state, confirm=True, expected_installation_id=result.installation_id,
        )
        assert lab.reboot(result) == "not-installed"
        assert result.path.read_bytes() == display_variant() and result.paths[1].exists()
    else:
        assert lab.reboot(result) == "reverted"
        assert not result.path.exists() and not result.paths[1].exists()
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))


@pytest.mark.parametrize(("change", "reason"), [
    ("other-mapping", "^The kernel-install hook .*and current BLS entries disagree"),
    ("absent-mapping", "^The kernel-install hook .*and current BLS entries disagree"),
    ("absent-registration", "ownership"),
    ("second-card", "Ambiguous firmware selector"),
    ("prefix", "Ambiguous firmware selector"),
    ("absent-connector", "not present"),
    ("kernel", "CONFIG_DRM_LOAD_EDID_FIRMWARE"),
])
def test_replacing_firmware_trial_rechecks_ownership_before_replay(lab, tmp_path, change, reason):
    entry = tmp_path / "entries" / "local.conf"
    entry.parent.mkdir()
    entry.write_bytes(b"linux /vmlinuz\noptions ro quiet\n")
    lab.loader = SystemdBootBackend(
        entries_dir=str(entry.parent), kernel_install_dir=str(tmp_path / "plugins"), selected_entry=entry.name,
    )
    first = lab.install("firmware")
    saved = lab.roots.record(PORT).read_bytes()
    trial = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    arg = _persist.get_firmware_kernel_param(PORT)
    owned = entry.read_bytes()
    connectors = lab.connectors.copy()
    releases = lab.image.releases
    if change == "other-mapping":
        entry.write_bytes(owned.replace(b"edid/card0-HDMI-A-1.bin", b"edid/other.bin"))
    elif change == "absent-mapping":
        entry.write_bytes(owned.replace(arg.encode(), b""))
    elif change == "absent-registration":
        lab.image.registered.clear()
    elif change == "second-card":
        lab.connectors.append("card1-HDMI-A-1")
    elif change == "prefix":
        lab.connectors.append("card0-HDMI-A-10")
    elif change == "absent-connector":
        lab.connectors.remove(PORT)
    else:
        lab.image.releases = ("6.19.0-unverified",)

    # Neither the outside change nor the unconfirmed installation belongs to the old generation.
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    enabled = lab.services.enabled.copy()
    registrations = lab.image.registered.copy()
    calls = lab.image.regenerate_calls
    with pytest.raises(PersistError, match=reason):
        lab.reboot(trial)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert lab.services.enabled == enabled
    assert lab.image.registered == registrations and lab.image.regenerate_calls == calls
    assert lab.image.images == {str(trial.path): display_variant()}

    entry.write_bytes(owned)
    lab.image.registered.add(str(trial.path))
    lab.image.releases = releases
    lab.connectors = connectors
    assert lab.reboot(trial) == "reverted"
    assert lab.roots.record(PORT).read_bytes() == saved
    assert lab.image.images == {str(first.path): DISPLAY}
    assert lab.loader.has_kernel_arg(arg)
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))


def test_first_firmware_trial_can_be_removed_when_a_new_connector_aliases_it(lab):
    trial = lab.install("firmware", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    lab.connectors.append("card1-HDMI-A-1")
    assert lab.reboot(trial) == "reverted"
    assert not lab.loader.args and not lab.image.registered and not lab.image.images
    assert not trial.path.exists() and not lab.roots.record(PORT).exists()
    assert all(not p.exists() for p in lab.roots.grace_files(PORT))


def test_grace_deadline_default_warning_and_recheck(lab, monkeypatch, caplog):
    from edid_wizard.persist import grace

    assert grace.GRACE_CONFIRM_DEADLINE_SECONDS == 300
    trial = lab.install("systemd", display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    reboots: list[str] = []
    sleeps: list[float] = []
    monkeypatch.setattr(grace.shutil, "which", lambda _name: None)

    assert grace.run_grace_deadline(
        PORT,
        installation_id=trial.installation_id,
        state_dir=lab.roots.state,
        reboot_runner=lambda: reboots.append("now"),
        sleep_fn=sleeps.append,
    ) == "reboot-triggered"
    assert sleeps == [] and reboots == ["now"]

    # Fresh trial: warning fires, user confirms during warning window -> no reboot.
    witness = Path(lab.roots.state) / f"deadline-reboot-{PORT}-{trial.installation_id}.witness"
    witness.unlink()
    reboots.clear()

    def confirm_during_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        lab.roots.record(PORT).unlink()

    with caplog.at_level("WARNING"):
        outcome = grace.run_grace_deadline(
            PORT,
            installation_id=trial.installation_id,
            state_dir=lab.roots.state,
            reboot_runner=lambda: reboots.append("late"),
            warn_seconds=60,
            sleep_fn=confirm_during_sleep,
        )
    assert outcome == "already-resolved"
    assert sleeps == [60] and reboots == [] and not witness.exists()
    assert any("60 seconds" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("failure_mode", ["regenerate", "arg_unknown"])
def test_emergency_quarantine_preserves_firmware_state_on_failure(lab, monkeypatch, failure_mode):
    from edid_wizard.persist import _manage, _state, grace

    lab.install("firmware", display_variant(), install_grace=True)
    record = _state.read_installation(PORT, lab.roots.state)
    assert record is not None
    lock_acquired: list[bool] = []
    real_lock = _manage._firmware_lock

    def spy_lock(roots, *, wait=False):
        assert wait is True
        lock_acquired.append(True)
        return real_lock(roots, wait=wait)

    remembered: list[tuple[str, ...]] = []
    monkeypatch.setattr(_manage, "_firmware_lock", spy_lock)
    monkeypatch.setattr(
        grace, "remember_firmware_registrations",
        lambda _image, paths: remembered.append(tuple(paths)),
    )
    if failure_mode == "regenerate":
        lab.image.fail = RuntimeError("initramfs boom")
    else:
        monkeypatch.setattr(grace, "has_stored_kernel_arg", lambda _loader, _arg: None)

    outcome = grace.emergency_quarantine_to_native(
        PORT, lab.roots, record, reason="tier-1 failed",
    )
    assert outcome == "quarantined-incomplete"
    assert lock_acquired == [True]
    assert remembered
    assert record.record.exists()
    assert all(p.exists() for p in lab.roots.grace_files(PORT) if p.name != f"test-bootid-{PORT}")
    reason = (Path(lab.roots.state) / f"quarantined-{PORT}-{record.installation_id}" / "reason.txt").read_text()
    expected_msg = "initramfs boom" if failure_mode == "regenerate" else "Cannot determine stored kernel arg"
    assert expected_msg in reason


def test_finish_boot2_firmware_recovery_fails_safe_on_probe_error(lab, monkeypatch, caplog):
    from edid_wizard.persist import _state, grace

    lab.install("firmware", display_variant(), install_grace=True)
    record = _state.read_installation(PORT, lab.roots.state)
    assert record is not None
    reboots: list[str] = []
    monkeypatch.setattr(system, "apply_emergency_baseline_edid", lambda *a, **kw: False)

    def broken_probe(_arg):
        raise RuntimeError("sysfs unreadable")

    monkeypatch.setattr("edid_wizard.persist._kernel.running_firmware_mapping", broken_probe)
    with caplog.at_level("ERROR"):
        grace._finish_boot2_firmware_recovery(
            PORT,
            record,
            DISPLAY,
            drm_base=str(lab.kernel_root),
            debug_base=str(lab.kernel_root),
            reboot_runner=lambda: reboots.append("reboot"),
        )
    assert reboots == ["reboot"]
    assert any("assuming mapping is still active" in rec.getMessage() for rec in caplog.records)


def test_deadline_timer_and_unwind_log_warnings_on_failure(lab, caplog):
    from edid_wizard.persist import grace

    def fail_runner(cmd):
        return subprocess.CompletedProcess(cmd, 1, "", "unit busy")

    with caplog.at_level("WARNING"):
        assert not grace._arm_grace_deadline_timer(
            PORT, "a" * 32, lab.roots.state, runner=fail_runner,
        )
        assert not grace._cancel_grace_deadline_timer(
            PORT, state_dir=lab.roots.state, runner=fail_runner,
        )
        journal = lab.roots.journal(PORT)
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text("{corrupt", encoding="utf-8")
        assert not grace.unwind_interrupted_journal(PORT, lab.roots)

    messages = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "unit busy" in messages
    assert "systemd-run exited 1" in messages
    assert "systemctl stop exited 1" in messages
    assert "Cannot unwind interrupted journal" in messages
