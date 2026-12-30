"""A commit includes its final directory sync and its recoverable display generation."""

import json
from pathlib import Path

import pytest

from edid_wizard._errors import PersistError
from edid_wizard.persist import _io
from tests import test_audit_lens_5, test_delivery_integrity
from tests.persist_lab import DISPLAY, PORT, display_variant

lab = test_audit_lens_5.lab
discover = test_audit_lens_5.discover
live = test_delivery_integrity.live
delivery = test_delivery_integrity.delivery


def _fail_finish(monkeypatch, roots, *, after=False, recurring=False):
    journal = roots.journal(PORT)
    remove = _io.remove_file
    attempts = []

    def denied(path):
        if path == journal and (recurring or not attempts):
            attempts.append(True)
            if after:
                remove(path)
            raise PermissionError("Injected final journal failure")
        remove(path)

    monkeypatch.setattr(_io, "remove_file", denied)
    return journal


@pytest.mark.parametrize("after", [False, True])
def test_late_one_shot_failure_restores_display_and_all_services(delivery, monkeypatch, after):
    journal = _fail_finish(monkeypatch, delivery.roots, after=after)
    with pytest.raises(PermissionError, match="final journal"):
        delivery.install("udev", display_variant(), oneshot=True)
    assert not journal.exists()
    assert not delivery.node.read_bytes() and delivery.edid_path.read_bytes() == DISPLAY
    assert not delivery.services.enabled and not delivery.roots.record(PORT).exists()
    assert not any(path.exists() for path in delivery.roots.trial_files(PORT))
    assert not any(path.exists() for path in delivery.roots.primary(PORT, "udev", oneshot=True))
    assert delivery.install("udev", display_variant(), oneshot=True).apply_verified


def test_persistent_cleanup_denial_still_rolls_back_and_retains_recovery(delivery, monkeypatch):
    journal = _fail_finish(monkeypatch, delivery.roots, recurring=True)
    with pytest.raises(PersistError, match="cleanup failed") as exc:
        delivery.install("udev", display_variant(), oneshot=True)
    assert str(journal) in str(exc.value)
    assert json.loads(journal.read_bytes())["connector"] == PORT
    assert not delivery.node.read_bytes() and delivery.edid_path.read_bytes() == DISPLAY
    assert not delivery.roots.record(PORT).exists()
    assert not delivery.status()["apply_verified"] and delivery.status()["issues"]
    with pytest.raises(PersistError, match="Incomplete persistence transaction"):
        delivery.install("udev", display_variant(), oneshot=True)


@pytest.mark.parametrize("operation", ["install", "remove", "replace"])
@pytest.mark.parametrize("after", [False, True])
def test_boot_snapshots_stay_armed_through_commit(discover, monkeypatch, tmp_path, operation, after):
    if operation != "install":
        discover.install("firmware", display_variant())

    def entries():
        directories = (
            discover.regular.parent, tmp_path / "plugins", tmp_path / "dracut.conf.d", Path(discover.roots.firmware),
        )
        return {p: p.read_bytes() for folder in directories for p in folder.rglob("*") if p.is_file()}

    original = entries()
    images = discover.image.images.copy()
    registered = discover.image.registered.copy()
    builds = discover.image.regenerate_calls
    record = discover.roots.record(PORT)
    before = record.read_bytes() if record.exists() else None
    journal = _fail_finish(monkeypatch, discover.roots, after=after)
    with pytest.raises(PermissionError, match="final journal"):
        if operation == "remove":
            discover.remove("firmware")
        else:
            discover.install("firmware", display_variant(2))
    assert not journal.exists()
    assert discover.image.regenerate_calls == builds + 1
    assert entries() == original
    assert discover.image.images == images and discover.image.registered == registered
    assert (record.read_bytes() if record.exists() else None) == before


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
@pytest.mark.parametrize("damage", ["missing", "changed", "denied"])
def test_status_distinguishes_access_from_missing_recovery(delivery, monkeypatch, method, damage):
    result = delivery.install(method, display_variant())
    if method != "firmware":
        assert delivery.apply(result)
    else:
        delivery.edid_path.write_bytes(display_variant())
    assert delivery.status()["backup_verified"] is True
    path = result.backup_path
    if damage == "missing":
        path.unlink()
    elif damage == "changed":
        path.write_bytes(path.read_bytes() + b" ")
    else:
        read = Path.read_bytes

        def restricted(self):
            if self == path:
                raise PermissionError("private backup")
            return read(self)

        monkeypatch.setattr(Path, "read_bytes", restricted)
    status = delivery.status()
    assert status["backup_verified"] is (None if damage == "denied" else False)
    assert status["installation_id"] == result.installation_id and status["backup_path"] == str(path)
    assert status["persisted_hex"] == display_variant().hex()
    assert not status["apply_verified"]
    if damage == "denied":
        assert status["state_label"] == "access_limited"
        assert status["verification_access_limited"] is True
        assert not status["issues"]
        assert any("backup" in message.lower() for message in status["access_notes"])
    else:
        assert status["state_label"] == "mismatch_needs_investigation"
        assert any("backup" in message.lower() for message in status["issues"])
