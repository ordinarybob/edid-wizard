"""Grace confirmation cannot disarm or restore a trial whose dependencies were lost."""

import hashlib
import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from edid_wizard import persist
from edid_wizard._errors import ConfirmGateError, PersistenceRollbackError, PersistError
from edid_wizard.persist import _manage, firmware
from edid_wizard.persist._io import Transaction, advisory_lock, encode_json
from edid_wizard.persist._state import read_installation

from .persist_lab import DISPLAY, PORT, Lab, display_variant
from .test_reload_backups import _interrupt


def _trial(lab, method):
    trial = lab.install(method, display_variant(), install_grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    lab.active = display_variant()
    if method != "firmware":
        lab.override = lab.active
    lab.services.run.reset_mock()
    return trial, dict(confirm=True, state_dir=lab.roots.state, expected_installation_id=trial.installation_id)


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.parametrize("lost", ["trial", "predecessor"])
@pytest.mark.parametrize("when", ["failed-disable", "commit"])
def test_confirmation_retains_journal_without_rearming_damaged_trial(tmp_path, monkeypatch, method, lost, when):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    previous = lab.install(method, display_variant(3)) if lost == "predecessor" else None
    trial, options = _trial(lab, method)
    archive = previous.backup_path if previous else trial.backup_path
    owner = read_installation(PORT, roots.state)
    unit = roots.grace_files(PORT)[-1]
    before = {path: path.read_bytes() for path in owner.files}
    enabled = lab.services.enabled.copy()
    images = lab.image.images.copy()

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if when == "failed-disable" and args == ["systemctl", "disable", unit.name]:
            # A command can change registration before reporting failure.
            archive.unlink()
            result.returncode = 1
        elif when == "commit" and args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            # The owner now says confirmed. Rollback still needs the original trial.
            assert not read_installation(PORT, roots.state).grace
            archive.unlink()
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(PersistenceRollbackError, match="Rollback incomplete"):
        persist.confirm_grace(PORT, **options)

    journal = json.loads(roots.journal(PORT).read_bytes())
    assert str(archive) in journal["failure"] and str(archive) not in journal["files"]
    assert str(trial.backup_path) not in journal["files"] and not archive.exists()
    assert persist.service_reload_id(PORT, state_dir=roots.state) is None
    assert lab.services.enabled == enabled - {unit.name}
    assert not any(call.args[0][:2] == ["systemctl", "enable"] for call in lab.services.run.call_args_list)
    assert {path: path.read_bytes() for path in before} == before
    assert lab.image.images == images and not lab.writes and not lab.restores
    with pytest.raises(PersistError, match="Incomplete persistence transaction"):
        persist.confirm_grace(PORT, **options)


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware", "rehearsal"])
@pytest.mark.parametrize("change", ["lost-boot", "new-owner"])
def test_confirmation_checks_trial_during_first_service_query(tmp_path, monkeypatch, method, change):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    if method == "rehearsal":
        trial = lab.rehearse()
        assert lab.reboot(trial, rehearse=True) == "record-test-boot"
        options = dict(confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id)
        lab.services.run.reset_mock()
    else:
        trial, options = _trial(lab, method)
    owner = read_installation(PORT, roots.state)
    _, _, boot, unit = roots.grace_files(PORT)
    saved = {path: path.read_bytes() for path in owner.files}
    enabled = lab.services.enabled.copy()
    changed = boot if change == "lost-boot" else owner.record

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name]:
            if change == "lost-boot":
                boot.unlink()
            else:
                newer = json.loads(saved[owner.record])
                newer["installation_id"] = "f" * 32
                owner.record.write_bytes(json.dumps(newer).encode())
        return result

    lab.services.run.side_effect = interfere
    with pytest.raises(ConfirmGateError, match="trial boot or installation changed"):
        persist.confirm_grace(PORT, **options)
    assert not roots.journal(PORT).exists() and lab.services.enabled == enabled
    assert all(call.args[0][1] == "is-enabled" for call in lab.services.run.call_args_list)
    assert all(path.read_bytes() == data for path, data in saved.items() if path != changed)
    if change == "lost-boot":
        assert not boot.exists()
    else:
        assert read_installation(PORT, roots.state).installation_id == "f" * 32

    changed.write_bytes(saved[changed])
    lab.services.run.side_effect = lab.services.dispatch
    assert persist.confirm_grace(PORT, **options)
    assert lab.services.enabled == enabled - {unit.name}


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.parametrize("when", ["before", "commit"])
def test_grace_restore_refuses_a_competing_writer(tmp_path, monkeypatch, method, when):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    options = dict(confirm=True, expected_original=DISPLAY)
    previous = _manage.install(PORT, display_variant(3), method, roots, grace=False, **options)
    trial = _manage.install(PORT, display_variant(), method, roots, grace=True, **options)
    assert lab.reboot(trial) == "record-test-boot"
    owner = read_installation(PORT, roots.state)
    unit = roots.grace_files(PORT)[-1]
    saved = {p: p.read_bytes() for p in [*owner.files, previous.backup_path, trial.backup_path]}
    enabled = lab.services.enabled.copy()
    images = lab.image.images.copy()
    lab.services.run.reset_mock()
    conflict = roots.primary(PORT, "systemd" if method == "udev" else "udev")[1]
    conflict.parent.mkdir(parents=True, exist_ok=True)

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            assert read_installation(PORT, roots.state).installation_id == previous.installation_id
            conflict.write_bytes(b"competing writer")
        return result

    if when == "before":
        conflict.write_bytes(b"competing writer")
    else:
        lab.services.run.side_effect = interfere
    with pytest.raises(PersistError, match="unmanaged file"):
        lab.reboot(trial)
    if when == "before":
        assert all(call.args[0][1] == "is-enabled" for call in lab.services.run.call_args_list)
    assert not roots.journal(PORT).exists() and lab.services.enabled == enabled
    assert conflict.read_bytes() == b"competing writer"
    assert all(path.read_bytes() == data for path, data in saved.items())
    assert lab.image.images == images and not lab.writes and not lab.restores

    lab.services.run.side_effect = lab.services.dispatch
    conflict.unlink()
    assert persist.run_grace_revert(PORT, state_dir=roots.state, installation_id=trial.installation_id) == "reverted"
    assert read_installation(PORT, roots.state).installation_id == previous.installation_id


@pytest.mark.parametrize("change", ["unchanged", "method", "roots", "backups"])
def test_rehearsal_reload_retry_requires_the_same_owner_without_archives(tmp_path, monkeypatch, change):
    lab = Lab(tmp_path, monkeypatch)
    trial = lab.rehearse()
    assert lab.reboot(trial, rehearse=True) == "record-test-boot"
    roots = lab.roots
    options = dict(confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id)
    unit = roots.grace_files(PORT)[-1]
    verify = Transaction._verify

    # A transient read error before disable leaves the unit unchanged. Only
    # the compensating daemon-reload fails, so retry must not retire the trial.
    def fail_unit_read(tx, path):
        if path == unit and tx.reload_systemd:
            monkeypatch.setattr(Transaction, "_verify", verify)
            raise OSError("temporary unit read failure")
        verify(tx, path)

    monkeypatch.setattr(Transaction, "_verify", fail_unit_read)
    lab.services.failures[("systemctl", "daemon-reload")] = 1
    with pytest.raises(PersistenceRollbackError, match="temporary unit read failure.*service reload ID"):
        persist.confirm_grace(PORT, **options)
    journal = roots.journal(PORT)
    saved = json.loads(journal.read_bytes())
    identifier = saved.pop("reload_id")
    assert "reload_backups" not in saved and unit.name in lab.services.enabled
    assert persist.service_reload_id(PORT, state_dir=roots.state) == identifier
    lab.services.run.reset_mock()
    if change == "unchanged":
        assert persist.retry_service_reload(PORT, state_dir=roots.state, expected_recovery_id=identifier, confirm=True)
        assert [call.args[0][1] for call in lab.services.run.call_args_list] == ["daemon-reload", "is-enabled"]
        assert not journal.exists() and unit.name in lab.services.enabled
        assert persist.confirm_grace(PORT, **options)
        assert unit.name not in lab.services.enabled
        return

    if change == "method":
        saved["method"] = "udev"
    elif change == "roots":
        saved["reload_roots"]["rehearsal"] = str(tmp_path / "other-markers")
    else:
        saved["reload_backups"] = {}
    # Keep the journal internally consistent to exercise owner validation.
    identifier = hashlib.sha256(encode_json(saved)).hexdigest()
    changed = encode_json({**saved, "reload_id": identifier})
    journal.write_bytes(changed)
    assert persist.service_reload_id(PORT, state_dir=roots.state) is None
    with pytest.raises(ConfirmGateError, match="No matching"):
        persist.retry_service_reload(PORT, state_dir=roots.state, expected_recovery_id=identifier, confirm=True)
    assert journal.read_bytes() == changed and not lab.services.run.called
    assert unit.name in lab.services.enabled


def test_reload_retry_refuses_predecessor_lost_after_archive_read(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    previous, _, journal, identifier = _interrupt(lab, monkeypatch, "systemd", recovery=True)
    original = journal.read_bytes()
    read = Path.read_bytes

    def lose_archive(path):
        data = read(path)
        if path == previous.backup_path:
            path.unlink()
        return data

    monkeypatch.setattr(Path, "read_bytes", lose_archive)
    with pytest.raises(ConfirmGateError, match="No matching"):
        persist.retry_service_reload(PORT, state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    assert not previous.backup_path.exists() and not lab.services.run.called
    assert journal.read_bytes() == original


def test_failed_disable_with_intact_archives_restores_recovery_and_allows_retry(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    previous = lab.install("systemd", display_variant(3))
    trial, options = _trial(lab, "systemd")
    unit = lab.roots.grace_files(PORT)[-1]
    before = {item.backup_path: item.backup_path.read_bytes() for item in (trial, previous)}

    def fail_disable(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", unit.name]:
            result.returncode = 1
        return result

    lab.services.run.side_effect = fail_disable
    with pytest.raises(PersistError, match="disable"):
        persist.confirm_grace(PORT, **options)
    assert not lab.roots.journal(PORT).exists() and unit.name in lab.services.enabled
    assert read_installation(PORT, lab.roots.state).grace
    lab.services.run.side_effect = lab.services.dispatch
    assert persist.confirm_grace(PORT, **options)
    assert unit.name not in lab.services.enabled and not lab.roots.journal(PORT).exists()
    assert {path: path.read_bytes() for path in before} == before
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("change", [
    "mapping", "registration", "missing-image", "wrong-image", "recovery", "target-kernel", "running-kernel",
])
def test_confirmation_rechecks_firmware_after_final_service_query(tmp_path, monkeypatch, change):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    trial, options = _trial(lab, "firmware")
    owner = read_installation(PORT, roots.state)
    unit = roots.grace_files(PORT)[-1]
    saved = {path: path.read_bytes() for path in [*owner.files, trial.backup_path]}
    enabled = lab.services.enabled.copy()
    observed = []

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            observed.append(read_installation(PORT, roots.state).activation)
            if change == "mapping":
                drift.setattr(lab.loader, "args", set())
            elif change == "registration":
                drift.setattr(lab.image, "registered", set())
            elif change == "missing-image":
                drift.setattr(lab.image, "images", {})
            elif change == "wrong-image":
                drift.setattr(lab.image, "images", {str(trial.path): DISPLAY})
            elif change == "recovery":
                drift.setattr(lab.loader, "recovery", False)
            elif change == "target-kernel":
                drift.setattr(lab.image, "releases", ("6.19-unknown",))
            else:
                drift.setattr("edid_wizard.persist._kernel._running_release", lambda: "6.19-unknown")
        return result

    with monkeypatch.context() as drift:
        drift.setattr(lab.services.run, "side_effect", interfere)
        with pytest.raises(ConfirmGateError):
            persist.confirm_grace(PORT, **options)
    assert observed == ["confirmed"]
    assert all(path.read_bytes() == data for path, data in saved.items())
    assert lab.services.enabled == enabled and not roots.journal(PORT).exists()
    assert persist.confirm_grace(PORT, **options)
    assert lab.services.enabled == enabled - {unit.name}
    assert lab.image.regenerate_calls == 1 and not lab.writes and not lab.restores


def test_firmware_confirmation_accepts_loader_without_optional_recovery(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    lab.loader.supports_recovery_entry = False
    _, options = _trial(lab, "firmware")
    assert persist.confirm_grace(PORT, **options)
    assert not lab.loader.installed_with and not lab.loader.has_recovery_entry()
    assert not lab.roots.journal(PORT).exists() and lab.image.regenerate_calls == 1


def test_firmware_confirmation_accepts_local_transaction_finishing_during_scan(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    _, options = _trial(lab, "firmware")
    peer = "card1-DP-2"
    local = Transaction(lab.roots, peer, lab.roots.primary(peer, "systemd"), "systemd")
    read = firmware._read_file

    with ExitStack() as pending:
        pending.enter_context(local.protect())

        def finish_before_read(path, limit):
            if path == local.journal:
                pending.close()
            return read(path, limit)

        monkeypatch.setattr(firmware, "_read_file", finish_before_read)
        assert persist.confirm_grace(PORT, **options)
        assert not local.journal.exists()
    assert not lab.roots.journal(PORT).exists() and lab.image.regenerate_calls == 1


def test_firmware_confirmation_uses_shared_lock_through_rediscovery(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    _, options = _trial(lab, "firmware")
    lock = Path(roots.state) / ".firmware-lock"
    with advisory_lock(lock), pytest.raises(ValueError, match="concurrent"):
        persist.confirm_grace(PORT, **options)
    peer = "card1-DP-2"
    journal = roots.journal(peer)
    saved = json.dumps(Transaction(roots, peer, [], "firmware").serialize()).encode()
    journal.write_bytes(saved)
    with pytest.raises(PersistError, match="Incomplete firmware transaction"):
        persist.confirm_grace(PORT, **options)
    assert journal.read_bytes() == saved and not roots.journal(PORT).exists()
    assert not lab.services.run.called
    journal.unlink()
    phases = set()

    def resolve(**names):
        assert names == {"bootloader_name": "Loader", "initramfs_name": "Image"}
        with pytest.raises(ValueError, match="concurrent"), advisory_lock(lock):
            pytest.fail("Firmware discovery ran without the shared lock")
        phases.add(roots.journal(PORT).exists())
        return lab.resolve(**names)

    monkeypatch.setattr(persist, "firmware_backends", resolve)
    assert persist.confirm_grace(PORT, **options)
    assert phases == {False, True}
    assert not roots.journal(PORT).exists() and lab.image.regenerate_calls == 1


@pytest.mark.parametrize(("method", "lost"), [
    ("systemd", "writer"), ("systemd", "display"), ("udev", "display"), ("firmware", "display"),
])
def test_confirmation_rechecks_trial_after_final_service_query(tmp_path, monkeypatch, method, lost):
    lab = Lab(tmp_path, monkeypatch)
    roots = lab.roots
    trial, options = _trial(lab, method)
    owner = read_installation(PORT, roots.state)
    unit = roots.grace_files(PORT)[-1]
    before = {path: path.read_bytes() for path in [*owner.files, trial.backup_path]}
    enabled = lab.services.enabled.copy()

    def interfere(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name] and not unit.exists():
            assert not read_installation(PORT, roots.state).grace
            if lost == "writer":
                lab.services.enabled.remove(owner.primary[1].name)
            else:
                lab.connected = False
        return result

    lab.services.run.side_effect = interfere
    reason = "no longer enabled" if lost == "writer" else "exact installed EDID"
    with pytest.raises(ConfirmGateError, match=reason):
        persist.confirm_grace(PORT, **options)
    assert {path: path.read_bytes() for path in before} == before
    assert not roots.journal(PORT).exists()
    assert lab.services.enabled == (enabled - {owner.primary[1].name} if lost == "writer" else enabled)

    lab.services.run.side_effect = lab.services.dispatch
    if lost == "writer":
        lab.services.enabled.add(owner.primary[1].name)
    else:
        lab.connected = True
    assert persist.confirm_grace(PORT, **options)
    assert lab.services.enabled == enabled - {unit.name}
    assert not lab.writes and not lab.restores
