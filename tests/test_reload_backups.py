"""A failed service reload must retain every rollback archive across a delayed retry."""

import hashlib
import json
import os
import stat
from pathlib import Path

import pytest

from edid_wizard import persist
from edid_wizard._errors import ConfirmGateError, PersistenceRollbackError
from edid_wizard.persist._io import Snapshot, encode_json
from edid_wizard.persist._state import read_installation

from . import test_delivery_integrity
from .persist_lab import PORT, display_variant

live = test_delivery_integrity.live
delivery = test_delivery_integrity.delivery


def _interrupt(lab, monkeypatch, method, *, recovery=False):
    owner = lab.install(method, display_variant())
    trial = None
    if recovery:
        trial = lab.install(method, display_variant(2), install_grace=True)
        assert lab.reboot(trial) == "record-test-boot"
    calls = 0

    def fail_reload(args, **kwargs):
        nonlocal calls
        if args == ["systemctl", "daemon-reload"]:
            calls += 1
            lab.services.failures[tuple(args)] = 1
        return lab.services.dispatch(args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(persist, "_run", fail_reload)
        with pytest.raises(PersistenceRollbackError, match="service reload ID"):
            if recovery:
                lab.reboot(trial)
            else:
                lab.install(method, display_variant(2))
    assert calls == 2
    journal = lab.roots.journal(PORT)
    saved = json.loads(journal.read_bytes())
    protected = [owner.backup_path] + ([trial.backup_path] if trial else [])
    assert saved["reload_backups"] == {str(path): Snapshot.capture(path).fingerprint() for path in protected}
    assert all(str(path) not in saved["files"] for path in protected)
    identifier = persist.service_reload_id(PORT, state_dir=lab.roots.state)
    assert identifier and identifier == saved["reload_id"]
    lab.services.run.reset_mock()
    return owner, trial, journal, identifier


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("change", ["lost", "replaced", "mode", "during-reload"])
def test_reload_retry_binds_the_replaced_owners_archive(delivery, monkeypatch, method, change):
    lab = delivery
    owner, _, journal, identifier = _interrupt(lab, monkeypatch, method)
    original = journal.read_bytes()
    archive = owner.backup_path
    if change == "lost":
        archive.unlink()
    elif change == "replaced":
        replacement = archive.with_suffix(".copy")
        replacement.write_bytes(archive.read_bytes())
        replacement.chmod(stat.S_IMODE(archive.stat().st_mode))
        replacement.replace(archive)
    elif change == "mode":
        archive.chmod(0o400)
    else:
        def lose_archive(args, **kwargs):
            if args == ["systemctl", "daemon-reload"]:
                archive.unlink()
            return lab.services.dispatch(args, **kwargs)

        lab.services.run.side_effect = lose_archive

    with pytest.raises(ConfirmGateError, match="Files changed" if change == "during-reload" else "No matching"):
        persist.retry_service_reload(PORT, state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    assert lab.services.run.called == (change == "during-reload")
    assert journal.read_bytes() == original
    assert persist.service_reload_id(PORT, state_dir=lab.roots.state) is None


@pytest.mark.parametrize("method", ["systemd", "udev"])
@pytest.mark.parametrize("change", ["uid", "gid", "inode"])
@pytest.mark.parametrize("during", [False, True])
def test_reload_retry_requires_restored_writer_identity(delivery, monkeypatch, method, change, during):
    lab = delivery
    owner, _, journal, identifier = _interrupt(lab, monkeypatch, method)
    original = journal.read_bytes()
    writer = owner.paths[1 if method == "systemd" else 2]
    assert json.loads(original)["files"][str(writer)]["fingerprint"] == Snapshot.capture(writer).fingerprint()

    def change_identity():
        if change == "inode":
            replacement = writer.with_suffix(".copy")
            replacement.write_bytes(writer.read_bytes())
            replacement.chmod(stat.S_IMODE(writer.stat().st_mode))
            replacement.replace(writer)
            return
        # Model chown without privileges. Contents, inode and permissions stay fixed.
        lstat = Path.lstat

        def changed_owner(path):
            info = lstat(path)
            if path != writer:
                return info
            fields = list(info)
            fields[stat.ST_UID if change == "uid" else stat.ST_GID] += 1
            return os.stat_result(fields)

        monkeypatch.setattr(Path, "lstat", changed_owner)

    def interfere(args, **kwargs):
        if args == ["systemctl", "daemon-reload"]:
            change_identity()
        return lab.services.dispatch(args, **kwargs)

    if during:
        lab.services.run.side_effect = interfere
    else:
        change_identity()
    with pytest.raises(ConfirmGateError, match="Files changed" if during else "No matching"):
        persist.retry_service_reload(PORT, state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    assert lab.services.run.called is during
    assert journal.read_bytes() == original
    assert persist.service_reload_id(PORT, state_dir=lab.roots.state) is None


def test_reload_preserves_older_journal_without_file_ownership(delivery, monkeypatch):
    lab = delivery
    _, _, journal, _ = _interrupt(lab, monkeypatch, "systemd")
    saved = json.loads(journal.read_bytes())
    del saved["reload_id"]
    for entry in saved["files"].values():
        if entry is not None:
            del entry["fingerprint"]
    identifier = hashlib.sha256(encode_json(saved)).hexdigest()
    original = encode_json({**saved, "reload_id": identifier})
    journal.write_bytes(original)
    assert persist.service_reload_id(PORT, state_dir=lab.roots.state) is None
    with pytest.raises(ConfirmGateError, match="verify file ownership"):
        persist.retry_service_reload(PORT, state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    assert journal.read_bytes() == original and not lab.services.run.called


@pytest.mark.parametrize("change", ["trial", "predecessor", "unchanged"])
def test_interrupted_grace_restore_needs_both_archives(delivery, monkeypatch, change):
    lab = delivery
    owner, trial, journal, identifier = _interrupt(lab, monkeypatch, "systemd", recovery=True)
    original = journal.read_bytes()
    options = dict(state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    if change == "unchanged":
        assert persist.retry_service_reload(PORT, **options)
        assert not journal.exists()
        assert lab.reboot(trial) == "reverted"
        assert read_installation(PORT, lab.roots.state).installation_id == owner.installation_id
    else:
        (trial if change == "trial" else owner).backup_path.unlink()
        assert persist.service_reload_id(PORT, state_dir=lab.roots.state) is None
        with pytest.raises(ConfirmGateError, match="No matching"):
            persist.retry_service_reload(PORT, **options)
        assert journal.read_bytes() == original and not lab.services.run.called


def test_older_retry_journal_requires_the_owners_verified_archive(delivery, monkeypatch):
    lab = delivery
    owner, _, journal, _ = _interrupt(lab, monkeypatch, "systemd")
    saved = json.loads(journal.read_bytes())
    del saved["reload_backups"], saved["reload_id"]
    identifier = hashlib.sha256(encode_json(saved)).hexdigest()
    journal.write_bytes(encode_json({**saved, "reload_id": identifier}))
    assert persist.service_reload_id(PORT, state_dir=lab.roots.state) == identifier
    owner.backup_path.write_bytes(owner.backup_path.read_bytes() + b"\n")
    assert persist.service_reload_id(PORT, state_dir=lab.roots.state) is None
    with pytest.raises(ConfirmGateError, match="No matching"):
        persist.retry_service_reload(PORT, state_dir=lab.roots.state, expected_recovery_id=identifier, confirm=True)
    assert journal.exists() and not lab.services.run.called
