"""Offline persistence and compensation checks. All writers and service calls use the temporary lab."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, PersistenceRollbackError, PersistError
from edid_wizard.persist import _manage, _state, apply

from .persist_lab import DISPLAY, PORT, Lab, display_variant

OTHER = "card1-DP-2"
EDIT = display_variant(1)
NEXT = display_variant(2)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    model = Lab(tmp_path, monkeypatch)
    monkeypatch.setattr(persist, "detect_desktop_environment", lambda: "test")
    return model


def install(lab, port=PORT, data=EDIT, *, grace=False, oneshot=False):
    # Supply all directories, including directories used only for competing writer checks.
    return _manage.install(
        port, data, "udev" if oneshot else "systemd", lab.roots,
        confirm=True, grace=grace, oneshot=oneshot, expected_original=lab.active,
    )


def state(lab):
    root = Path(lab.roots.state).parent
    files = {
        str(p.relative_to(root)): (p.stat().st_mode, p.read_bytes())
        for p in root.rglob("*") if p.is_file() and not p.name.startswith(".install-")
    }
    return files, frozenset(lab.services.enabled), lab.active, lab.override


def service_apply(lab, identifier, monkeypatch, capsys, error):
    monkeypatch.setattr(sys, "argv", [
        "apply", PORT, "--state-dir", lab.roots.state, "--installation-id", identifier,
    ])
    assert apply.main() == 75
    captured = capsys.readouterr()
    assert not captured.out and captured.err.startswith("EDID apply failed: ") and error in captured.err


def test_late_service_event_and_old_removal_cannot_revive_retired_owner(lab, monkeypatch, capsys):
    owner = install(lab)
    assert _manage.remove(
        PORT, "systemd", lab.roots, confirm=True, expected_installation_id=owner.installation_id,
    )
    before = state(lab)
    service_apply(lab, owner.installation_id, monkeypatch, capsys, "requires a current installation ID")
    with pytest.raises(ConfirmGateError, match="no longer present"):
        _manage.remove(PORT, "systemd", lab.roots, confirm=True, expected_installation_id=owner.installation_id)
    assert owner.backup_path.is_file()
    assert state(lab) == before and not lab.writes


def test_service_does_not_repeat_claimed_oneshot(lab, monkeypatch, capsys):
    owner = install(lab, oneshot=True)
    assert owner.apply_verified and lab.writes == [(PORT, EDIT)]
    _, _, applied, _, claim = lab.roots.trial_files(PORT)
    claim.write_bytes(applied.read_bytes())
    before = state(lab)
    service_apply(lab, owner.installation_id, monkeypatch, capsys, "interrupted one-shot claim")
    assert state(lab) == before and lab.writes == [(PORT, EDIT)] and not lab.restores


@pytest.mark.parametrize(("change", "error"), [
    ("new_boot", "does not match the installation and boot"),
    ("new_owner", "separate override appeared"),
])
def test_oneshot_rechecks_boot_and_override_after_rules_reload(lab, change, error):
    before, enabled, visible, _ = state(lab)

    def dispatch(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["udevadm", "control", "--reload-rules"]:
            if change == "new_boot":
                lab.boot = "b456eee9-4561-48c5-98d6-762c160ed98e"
            else:
                lab.override = NEXT
        return result

    lab.services.run.side_effect = dispatch
    with pytest.raises(ConfirmGateError, match=error):
        install(lab, oneshot=True)
    assert state(lab) == (before, enabled, visible, NEXT if change == "new_owner" else None)
    assert not lab.writes and not lab.restores


@pytest.mark.parametrize("operation", ["one-shot", "confirm-grace"])
def test_final_display_read_cannot_commit_a_competing_writer(lab, monkeypatch, operation):
    roots = lab.roots
    rule = roots.primary(PORT, "udev")[1]
    rule.parent.mkdir(exist_ok=True)
    if operation == "confirm-grace":
        trial = install(lab, grace=True)
        assert lab.reboot(trial) == "record-test-boot"
        assert apply.apply_installed(PORT, trial.installation_id, state_dir=roots.state)
    before = state(lab)
    observe = system.override_status

    def introduce_writer(port):
        current = observe(port)
        owner = _state.read_installation(port, roots.state)
        if owner and owner.activation == ("applied" if operation == "one-shot" else "confirmed"):
            rule.write_bytes(b"competing rule")
            monkeypatch.setattr(system, "override_status", observe)
        return current

    monkeypatch.setattr(system, "override_status", introduce_writer)
    with pytest.raises(ConfirmGateError, match="unmanaged file"):
        if operation == "one-shot":
            install(lab, oneshot=True)
        else:
            persist.confirm_grace(
                PORT, confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id,
            )
    after = state(lab)
    key = str(rule.relative_to(Path(roots.state).parent))
    assert after[0].pop(key)[1] == b"competing rule"
    assert after == before and not roots.journal(PORT).exists()
    assert lab.writes == [(PORT, EDIT)] and len(lab.restores) == (1 if operation == "one-shot" else 0)


def test_grace_confirmation_preserves_a_writer_edited_during_recovery_reload(lab):
    roots = lab.roots
    previous = install(lab)
    trial = install(lab, data=NEXT, grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    assert apply.apply_installed(PORT, trial.installation_id, state_dir=roots.state)
    writer = roots.primary(PORT, "systemd")[1]
    recovery = roots.grace_files(PORT)
    changed = writer.read_bytes() + b"# local change\n"
    saved = {p: p.read_bytes() for p in [*recovery, roots.record(PORT), previous.backup_path, trial.backup_path]}

    def change_writer(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "daemon-reload"] and not recovery[-1].exists():
            writer.write_bytes(changed)
        return result

    lab.services.run.side_effect = change_writer
    with pytest.raises(PersistenceRollbackError, match="Installed file changed during confirmation") as failure:
        persist.confirm_grace(
            PORT, confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id,
        )
    assert isinstance(failure.value.__cause__, ConfirmGateError)
    journal = json.loads(roots.journal(PORT).read_bytes())
    assert str(writer) in journal["failure"] and writer.read_bytes() == changed
    assert all(p.read_bytes() == content for p, content in saved.items())
    assert all(str(p) not in journal["files"] for p in (trial.backup_path, previous.backup_path))
    # Recovery files are restored, but the changed writer prevents automatic re-enablement.
    assert lab.services.enabled == {writer.name}
    assert lab.writes == [(PORT, NEXT)] and not lab.restores


@pytest.mark.parametrize("reenable", [False, True], ids=["disable-writer", "reenable-recovery"])
def test_grace_confirmation_rechecks_services_after_the_final_display_read(lab, monkeypatch, reenable):
    roots = lab.roots
    previous = install(lab)
    trial = install(lab, data=NEXT, grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    assert apply.apply_installed(PORT, trial.installation_id, state_dir=roots.state)
    assert lab.status()["apply_verified"] and previous.backup_path.is_file() and trial.backup_path.is_file()
    writer = roots.primary(PORT, "systemd")[1]
    recovery = roots.grace_files(PORT)[-1]
    files, enabled, active, slot = state(lab)
    assert enabled == {writer.name, recovery.name}
    observe = system.override_status

    def change_service(port):
        current = observe(port)
        if not recovery.exists():
            assert _state.read_installation(port, roots.state).activation == "confirmed"
            assert roots.journal(PORT).is_file() and recovery.name not in lab.services.enabled
            if reenable:
                lab.services.enabled.add(recovery.name)
            else:
                lab.services.enabled.remove(writer.name)
            monkeypatch.setattr(system, "override_status", observe)
        return current

    monkeypatch.setattr(system, "override_status", change_service)
    options = dict(confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id)
    error = PersistError if reenable else ConfirmGateError
    reason = "Activation changed before commit" if reenable else "The installed systemd override is no longer enabled"
    with pytest.raises(error, match=reason) as caught:
        persist.confirm_grace(PORT, **options)
    if reenable:
        assert recovery.name in str(caught.value)
    assert state(lab) == (files, enabled if reenable else enabled - {writer.name}, active, slot)
    assert not roots.journal(PORT).exists()
    status = lab.status()
    assert status["pending_confirmation"] and status["trial_boot_id"] == lab.boot
    assert status["apply_verified"] is reenable

    if not reenable:
        lab.services.enabled.add(writer.name)
    assert persist.confirm_grace(PORT, **options)
    assert lab.services.enabled == {writer.name} and lab.writes == [(PORT, NEXT)] and not lab.restores


@pytest.mark.parametrize("when", ["read", "commit", "repeat"])
@pytest.mark.parametrize("change", ["exchange", "missing", "claim", "backup"])
def test_oneshot_confirmation_holds_the_witnesses_and_backup_through_display_reads(lab, monkeypatch, when, change):
    roots = lab.roots
    owner = _kept_oneshot(lab) if when == "repeat" else install(lab, oneshot=True)
    keep = dict(confirm=True, expected_installation_id=owner.installation_id, state_dir=roots.state)
    before = roots.record(PORT).read_bytes()
    _, installed, applied, permanent, claim = roots.trial_files(PORT)
    new_rule = roots.primary(PORT, "udev", oneshot=False)[1]
    observe = system.override_status

    def interrupt(port):
        current = observe(port)
        trigger = (
            (not permanent.exists() and not new_rule.exists())
            if when == "read"
            else (new_rule.exists() if when == "commit" else permanent.exists())
        )
        if trigger:
            monkeypatch.setattr(system, "override_status", observe)
            if when == "commit" and change == "exchange":
                original = new_rule.rename(new_rule.with_suffix(".original"))
                new_rule.write_bytes(original.read_bytes())
            elif when == "commit" and change == "missing":
                new_rule.unlink()
            elif change == "exchange":
                original = applied.rename(applied.with_suffix(".original"))
                applied.write_bytes(original.read_bytes())
            elif change == "missing":
                installed.unlink()
            elif change == "claim":
                claim.write_bytes(b"interrupted claim" if when == "commit" else applied.read_bytes())
            else:
                owner.backup_path.unlink()
        return current

    monkeypatch.setattr(system, "override_status", interrupt)
    with pytest.raises(PersistenceRollbackError if when == "commit" else PersistError):
        persist.confirm_oneshot(PORT, **keep)
    assert roots.record(PORT).read_bytes() == before
    assert permanent.exists() == (when == "repeat")
    assert not new_rule.exists() or (when == "commit" and change == "exchange")
    assert roots.journal(PORT).exists() == (when == "commit")
    assert lab.writes == [(PORT, EDIT)] and not lab.restores


def _kept_oneshot(lab):
    """Create a legacy confirmed 91- one-shot installation for backward-compat migration tests."""
    from edid_wizard.persist import _io, oneshot

    prior = install(lab, oneshot=True)
    roots = lab.roots
    record = _state.read_installation(PORT, roots.state)
    assert record is not None
    permanent = roots.trial_files(PORT)[3]
    backup_digest = record.artifacts.get(str(record.backup))
    with _io.Transaction(roots, PORT, record.files, "udev").protect() as tx:
        tx.retain_backup(PORT, record.installation_id)
        tx.publish(permanent, oneshot.witness(record, record.boot))
        record.activation = "confirmed"
        record.publish(tx, backup_digest=backup_digest)
    return prior


def _replace_oneshot(lab, prior, *, grace=True):
    return _manage.install(
        PORT, NEXT, "udev", lab.roots, confirm=True, grace=grace, expected_original=EDIT,
        expected_previous_installation_id=prior.installation_id,
    )


def test_oneshot_confirmation_rechecks_the_owner_after_reading_the_backup(lab, monkeypatch):
    trial = install(lab, oneshot=True)
    record = lab.roots.record(PORT)
    owner = json.loads(record.read_bytes())
    owner["installation_id"] = "f" * 32
    replacement = json.dumps(owner).encode()
    retain = _manage.Transaction.retain_backup

    def change_owner(tx, connector, identifier):
        retain(tx, connector, identifier)
        record.write_bytes(replacement)

    monkeypatch.setattr(_manage.Transaction, "retain_backup", change_owner)
    with pytest.raises(ConfirmGateError, match="one-shot .* changed"):
        persist.confirm_oneshot(
            PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=trial.installation_id,
        )
    assert record.read_bytes() == replacement and not lab.roots.trial_files(PORT)[3].exists()
    assert not lab.roots.journal(PORT).exists() and lab.writes == [(PORT, EDIT)] and not lab.restores


def test_confirmed_oneshot_without_a_pinned_archive_cannot_be_replaced(lab):
    trial = _kept_oneshot(lab)
    record = lab.roots.record(PORT)
    owner = json.loads(record.read_bytes())
    del owner["artifacts"][str(trial.backup_path)]
    record.write_bytes(json.dumps(owner).encode())
    before = state(lab)
    lab.services.run.reset_mock()
    with pytest.raises(ConfirmGateError, match="no verified backup"):
        _replace_oneshot(lab, trial)
    assert state(lab) == before and not lab.services.run.called
    assert lab.writes == [(PORT, EDIT)] and not lab.restores


@pytest.mark.parametrize("changed", [False, True], ids=["removed", "replaced"])
def test_reset_refuses_firmware_changed_during_registration_lookup(lab, monkeypatch, changed):
    saved = lab.install("firmware", EDIT)
    is_registered = lab.image.is_firmware_file_registered
    before = lab.roots.record(PORT).read_bytes()
    mapping = lab.loader.args.copy()

    def change_file(path):
        registered = is_registered(path)
        if changed:
            saved.path.write_bytes(NEXT)
        else:
            saved.path.unlink()
        return registered

    monkeypatch.setattr(lab.image, "is_firmware_file_registered", change_file)
    plan = persist.preflight_reset_all(roots=lab.roots)
    entry, = plan.installations
    assert not plan.ok and plan.review_sha256 is None
    assert entry.outcome == "blocked" and "Cannot verify the installed firmware" in entry.issue
    assert lab.loader.args == mapping and not lab.loader.remove_calls and lab.image.regenerate_calls == 1
    assert lab.roots.record(PORT).read_bytes() == before and saved.backup_path.is_file()
    assert not lab.roots.journal(PORT).exists() and not lab.writes


@pytest.mark.parametrize("dispatcher", [False, True])
@pytest.mark.parametrize("outcome", ["ordinary", "keep", "recover"])
def test_confirmed_oneshot_conversion_saves_and_restores_the_exact_generation(lab, monkeypatch, dispatcher, outcome):
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: dispatcher)
    roots = lab.roots
    prior = _kept_oneshot(lab)
    saved = {p: (p.read_bytes(), p.stat().st_mode) for p in [*prior.paths, roots.trial_files(PORT)[3],
                                                            roots.record(PORT), prior.backup_path]}
    # A permanent writer stays valid beyond the boot that recorded the trial.
    lab.boot = "5c3785e7-cb64-4681-acd3-7355ae783e33"
    assert lab.status()["apply_verified"]
    current = _replace_oneshot(lab, prior, grace=outcome != "ordinary")
    plain = roots.primary(PORT, "udev")[1]
    assert plain.is_file() and not prior.paths[1].exists() and all(not p.exists() for p in roots.trial_files(PORT))
    archive = json.loads(current.backup_path.read_bytes())
    assert bytes.fromhex(archive["original"]) == DISPLAY and archive["files"][str(plain)] is None
    assert str(prior.backup_path) not in archive["files"]
    for path, (content, mode) in saved.items():
        if path != prior.backup_path:
            assert archive["files"][str(path)] == {"data": content.hex(), "mode": mode & 0o777}
    assert lab.writes == [(PORT, EDIT)] and lab.override == EDIT
    with pytest.raises(ConfirmGateError, match="changed"):
        apply.apply_installed(PORT, prior.installation_id, state_dir=roots.state)
    if outcome != "ordinary":
        lab.active, lab.override = DISPLAY, None
        assert lab.reboot(current) == "record-test-boot"
    assert apply.apply_installed(PORT, current.installation_id, state_dir=roots.state)
    assert lab.active == NEXT and lab.status()["apply_verified"]
    if outcome == "keep":
        assert persist.confirm_grace(
            PORT, confirm=True, state_dir=roots.state, expected_installation_id=current.installation_id,
        )
    if outcome == "recover":
        lab.active, lab.override = DISPLAY, None
        assert lab.reboot(current) == "reverted"
        assert not plain.exists() and all(not p.exists() for p in roots.grace_files(PORT))
        assert {p: (p.read_bytes(), p.stat().st_mode) for p in saved} == saved
        assert apply.apply_installed(PORT, prior.installation_id, state_dir=roots.state)
        assert lab.active == EDIT and lab.status()["udev_oneshot"]
        current = prior
    report = lab.status()
    assert report["installation_id"] == current.installation_id and report["apply_verified"]
    assert not report["pending_confirmation"] and not report["issues"]
    assert _manage.remove(PORT, "udev", roots, confirm=True, expected_installation_id=current.installation_id)
    assert not roots.record(PORT).exists() and all(not path.exists() for path in roots.trial_files(PORT))
    assert prior.backup_path.read_bytes() == saved[prior.backup_path][0]
    assert len(list(prior.backup_path.parent.glob("*.json"))) == 2 and not lab.restores


@pytest.mark.parametrize("when", ["replace", "recover"])
def test_oneshot_rule_reload_failure_restores_all_files_and_allows_retry(lab, when):
    prior = _kept_oneshot(lab)
    if when == "recover":
        current = _replace_oneshot(lab, prior)
        assert lab.reboot(current) == "record-test-boot"
    before = state(lab)
    lab.services.failures["udevadm", "control", "--reload-rules"] = 1
    with pytest.raises(PersistError, match="udevadm"):
        if when == "replace":
            _replace_oneshot(lab, prior)
        else:
            lab.reboot(current)
    assert state(lab) == before and lab.writes == [(PORT, EDIT)] and not lab.restores
    if when == "replace":
        assert _replace_oneshot(lab, prior).success
    else:
        assert lab.reboot(current) == "reverted"
        assert lab.status()["installation_id"] == prior.installation_id


@pytest.mark.parametrize("damage", ["rule", "marker", "claim", "witness", "foreign", "missing-backup", "unbound"])
def test_recovery_cannot_reinstate_an_unverified_or_occupied_permanent_rule(lab, damage):
    prior = _kept_oneshot(lab)
    trial = _replace_oneshot(lab, prior)
    roots = lab.roots
    assert lab.reboot(trial) == "record-test-boot"
    record = roots.record(PORT)
    owner = json.loads(record.read_bytes())
    _, installed, applied, permanent, claim = roots.trial_files(PORT)
    if damage == "foreign":
        prior.paths[1].write_bytes(b"another writer")
    elif damage == "missing-backup":
        prior.backup_path.unlink()
    elif damage == "unbound":
        del owner["artifacts"][str(trial.backup_path)]
        record.write_text(json.dumps(owner))
    else:
        # Keep the outer digest current to exercise validation of the saved files themselves.
        archive = json.loads(trial.backup_path.read_bytes())
        files = archive["files"]
        if damage == "claim":
            files[str(claim)] = files[str(installed)]
        else:
            path = {"rule": prior.paths[1], "marker": permanent, "witness": applied}[damage]
            files[str(path)]["data"] = b"changed".hex()
        trial.backup_path.write_text(json.dumps(archive))
        owner["artifacts"][str(trial.backup_path)] = _state.digest(trial.backup_path.read_bytes())
        record.write_text(json.dumps(owner))
    before = state(lab)
    with pytest.raises(PersistError):
        lab.reboot(trial)
    assert state(lab) == before and lab.writes == [(PORT, EDIT)] and not lab.restores
    assert lab.status()["installation_id"] == trial.installation_id and not lab.status()["apply_verified"]


@pytest.mark.parametrize("failed_restore", [False, True])
def test_bad_live_receipt_undo_or_retained_recovery_record(lab, monkeypatch, failed_restore):
    before = state(lab)

    def mismatched_receipt(*args, **kwargs):
        receipt = lab.write(*args, **kwargs)
        receipt.applied = NEXT
        return receipt

    def unavailable(snapshot, *, confirm):
        assert confirm and snapshot.original == DISPLAY
        raise OSError("simulated lost display")

    monkeypatch.setattr(system, "write_edid_to_drm", mismatched_receipt)
    if failed_restore:
        monkeypatch.setattr(system, "restore_override", unavailable)
    with pytest.raises(PersistError, match="readback did not match") as problem:
        install(lab, oneshot=True)
    assert lab.writes == [(PORT, EDIT)]
    journal = lab.roots.journal(PORT)
    if failed_restore:
        assert isinstance(problem.value, PersistenceRollbackError)
        assert "simulated lost display" in str(problem.value) and str(journal) in str(problem.value)
        detail = json.loads(journal.read_bytes())["failure"]
        assert "simulated lost display" in detail and "readback did not match" in detail
        assert lab.active == lab.override == EDIT
        blocked = state(lab)
        with pytest.raises(PersistError, match="Incomplete persistence transaction"):
            install(lab)
        assert state(lab) == blocked and lab.writes == [(PORT, EDIT)]
    else:
        assert state(lab) == before and not journal.exists() and len(lab.restores) == 1


@pytest.mark.parametrize("drift", ["unavailable", "changed", "stale_property"])
def test_replacement_requires_verified_active_owner(lab, monkeypatch, drift):
    previous = install(lab)
    assert apply.apply_installed(PORT, previous.installation_id, state_dir=lab.roots.state)
    assert lab.active == lab.override == EDIT
    if drift == "unavailable":
        def denied(connector):
            raise PermissionError("cannot read override slot")
        monkeypatch.setattr(system, "override_status", denied)
        expected, reason = PermissionError, "cannot read override slot"
    elif drift == "changed":
        monkeypatch.setattr(system, "override_status", lambda port: system.OverrideStatus(True, DISPLAY, EDIT))
        expected, reason = ConfirmGateError, "changed during the installation check"
    else:
        lab.override = None
        expected, reason = ConfirmGateError, "installed override is no longer active"
    before = state(lab)
    with pytest.raises(expected, match=reason):
        install(lab, data=NEXT, grace=True)
    assert state(lab) == before and lab.writes == [(PORT, EDIT)]


def test_backup_permission_loss_is_not_reported_as_corruption(lab, monkeypatch):
    previous = install(lab)
    trial = install(lab, data=NEXT, grace=True)
    before = state(lab)
    read = Path.read_bytes

    def restricted(path):
        if path == previous.backup_path:
            raise PermissionError("prior generation needs administrator access")
        return read(path)

    with monkeypatch.context() as denied:
        denied.setattr(Path, "read_bytes", restricted)
        report = lab.status()
        assert report["backup_verified"] is None and not report["apply_verified"]
        assert report["installation_id"] == trial.installation_id
        assert report["issues"] == []
        assert report["verification_access_limited"] is True
        assert report["state_label"] == "access_limited"
        assert report["grace_deadline_seconds"] == 300
        assert any("as administrator" in note for note in report["access_notes"])
    assert lab.status()["backup_verified"] is True and state(lab) == before
    assert not lab.writes


def test_status_separates_debugfs_journal_and_boot_config_permission_errors(lab, monkeypatch):
    trial = install(lab, data=NEXT, grace=True)
    assert lab.reboot(trial) == "record-test-boot"
    assert apply.apply_installed(PORT, trial.installation_id, state_dir=lab.roots.state)

    def denied_override(connector):
        raise PermissionError("debugfs denied")

    with monkeypatch.context() as denied:
        denied.setattr(system, "override_status", denied_override)
        report = lab.status()
        assert report["issues"] == []
        assert report["verification_access_limited"] is True
        assert report["state_label"] == "access_limited"
        assert report["grace_deadline_seconds"] == 300
        assert any("debugfs" in note for note in report["access_notes"])

    journal = lab.roots.journal(PORT)
    journal.write_bytes(b"{}")
    real_open = Path.open

    def denied_open(path, *args, **kwargs):
        if path == journal:
            raise PermissionError("journal denied")
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as denied:
        denied.setattr(Path, "open", denied_open)
        report = lab.status()
        assert report["issues"] == []
        assert report["verification_access_limited"] is True
        assert report["state_label"] == "access_limited"
        assert report["transaction_pending"] is True
        assert any("transaction journal" in note for note in report["access_notes"])
    journal.unlink()
    lab.override = None
    lab.active = DISPLAY

    fw_trial = lab.install("firmware", NEXT, connector="card1-DP-2", install_grace=True)
    assert fw_trial.success
    real_has_arg = lab.loader.has_kernel_arg

    def denied_arg(arg):
        raise PermissionError("boot entry denied")

    with monkeypatch.context() as denied:
        denied.setattr(lab.loader, "has_kernel_arg", denied_arg)
        monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: lab.loader)
        report = lab.status(connector="card1-DP-2")
        assert report["issues"] == []
        assert report["verification_access_limited"] is True
        assert report["state_label"] == "access_limited"
        assert any("next-boot mapping" in note.lower() for note in report["access_notes"])
    lab.loader.has_kernel_arg = real_has_arg


def test_status_keeps_real_integrity_issue_over_access_notes(lab, monkeypatch):
    previous = install(lab)
    trial = install(lab, data=NEXT, grace=True)
    trial.path.write_bytes(EDIT)
    read = Path.read_bytes

    def restricted(path):
        if path == previous.backup_path:
            raise PermissionError("prior generation denied")
        return read(path)

    with monkeypatch.context() as denied:
        denied.setattr(Path, "read_bytes", restricted)
        report = lab.status()
        assert report["issues"]
        assert report["access_notes"]
        assert report["verification_access_limited"] is False
        assert report["state_label"] == "mismatch_needs_investigation"


def test_validate_delivery_propagates_permission_error_directly(lab, monkeypatch):
    owner = install(lab)
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    record = _state.read_installation(PORT, lab.roots.state)
    assert record is not None
    monkeypatch.setattr(_state, "read_installation", lambda connector, *a, **kw: record)

    def fail_validate(active, candidate):
        raise ValueError("masked capability")

    monkeypatch.setattr("edid_wizard.validation.validate_candidate", fail_validate)
    monkeypatch.setattr(record, "check_live_writer", lambda: None)

    def wrapped_backup():
        raise PersistError("backup unavailable") from PermissionError("backup denied")

    monkeypatch.setattr(record, "baseline", wrapped_backup)
    with pytest.raises(PermissionError, match="backup denied"):
        _state.validate_delivery(PORT, EDIT, DISPLAY)

    monkeypatch.setattr(record, "baseline", lambda: DISPLAY)

    def denied_matches(reported, *, baseline):
        raise PermissionError("debugfs denied")

    monkeypatch.setattr(record, "matches_active", denied_matches)
    with pytest.raises(PermissionError, match="debugfs denied"):
        _state.validate_delivery(PORT, EDIT, DISPLAY)


def test_has_live_trial_witness_propagates_permission_error(tmp_path, monkeypatch):
    from edid_wizard.persist import _trial_witness

    boot = "a8540803-2f2f-4db2-b63d-6104d7fe8b40"
    state_dir = str(tmp_path / "state")
    assert _trial_witness.record_live_trial_witness(
        PORT, DISPLAY, EDIT, state_dir=state_dir, current_boot=boot,
    )
    wpath = _trial_witness.witness_path(PORT, state_dir=state_dir)
    real_read = Path.read_bytes

    def denied_read(path):
        if path == wpath:
            raise PermissionError("witness denied")
        return real_read(path)

    with monkeypatch.context() as denied:
        denied.setattr(Path, "read_bytes", denied_read)
        with pytest.raises(PermissionError, match="witness denied"):
            _trial_witness.has_live_trial_witness(PORT, DISPLAY, EDIT, state_dir=state_dir, current_boot=boot)

    wpath.write_text("{corrupt", encoding="utf-8")
    assert not _trial_witness.has_live_trial_witness(PORT, DISPLAY, EDIT, state_dir=state_dir, current_boot=boot)
    wpath.unlink()
    assert not _trial_witness.has_live_trial_witness(PORT, DISPLAY, EDIT, state_dir=state_dir, current_boot=boot)


def test_oneshot_live_witness_only_recorded_on_confirm_and_cleaned_on_remove(lab):
    from edid_wizard.persist import _trial_witness

    trial = install(lab, oneshot=True)
    wpath = _trial_witness.witness_path(PORT, state_dir=lab.roots.state)
    assert not wpath.exists()
    assert not _trial_witness.has_live_trial_witness(
        PORT, DISPLAY, EDIT, state_dir=lab.roots.state, current_boot=lab.boot,
    )

    assert _trial_witness.record_live_trial_witness(
        PORT, DISPLAY, EDIT, state_dir=lab.roots.state, current_boot=lab.boot,
    )
    assert wpath.exists()
    assert _manage.remove(PORT, "udev", lab.roots, confirm=True, expected_installation_id=trial.installation_id)
    assert not wpath.exists()
    lab.override = None
    lab.active = DISPLAY

    confirmed_trial = install(lab, oneshot=True)
    assert not wpath.exists()
    assert persist.confirm_oneshot(
        PORT, confirm=True, state_dir=lab.roots.state, expected_installation_id=confirmed_trial.installation_id,
    )
    assert wpath.exists()
    assert _trial_witness.has_live_trial_witness(
        PORT, DISPLAY, EDIT, state_dir=lab.roots.state, current_boot=lab.boot,
    )


@pytest.fixture
def pair(lab):
    return [(port, install(lab, port).installation_id) for port in (PORT, OTHER)]


def test_group_removal_cannot_refresh_a_retained_backup_after_replacement(lab, pair):
    tx, records, _ = _manage._prepare_removal(pair, lab.roots)
    first = records[0]
    for owner in records:
        _manage._retain_removal(tx, owner)
    # Keep the old inode alive. A restored copy can have identical contents and permissions.
    original = first.backup.rename(first.backup.with_suffix(".saved"))
    first.backup.write_bytes(original.read_bytes())
    first.backup.chmod(original.stat().st_mode & 0o777)
    before = state(lab)
    with pytest.raises(RuntimeError, match="Invalid retained backup"):
        tx.retain_backup(first.connector, first.installation_id)
    with pytest.raises(PersistError, match="Reviewed installation changed") as failure:
        tx.check_owner()
    assert str(first.backup) in str(failure.value)
    journal_files = tx.serialize()["files"]
    assert all(str(r.backup) not in journal_files for r in records)
    assert state(lab) == before and not tx.journal.exists() and not lab.writes


def test_inventory_distinguishes_a_saved_grace_marker_from_an_orphan(lab):
    roots = lab.roots
    trial = install(lab, grace=True)
    marker = roots.grace_files(PORT)[0]
    saved = marker.with_name(f"pending-backup-{PORT}")
    saved.write_bytes(marker.read_bytes())
    assert _manage.remove(PORT, "systemd", roots, confirm=True, expected_installation_id=trial.installation_id)
    assert persist.list_installations(state_dir=roots.state) == []
    saved.rename(marker)
    assert persist.list_installations(state_dir=roots.state) == [PORT]
    assert trial.backup_path.is_file() and not lab.writes


def test_missing_trial_markers_cannot_hide_a_prior_owner_after_service_directory_change(lab, tmp_path):
    roots = lab.roots
    trial = install(lab, grace=True)
    pending, installed, _, recovery = roots.grace_files(PORT)
    pending.unlink()
    installed.unlink()
    # The old service is still installed even when the caller selects a new unit directory.
    elsewhere = replace(roots, services=str(tmp_path / "new-services"))
    before = state(lab)
    lab.services.run.reset_mock()
    with pytest.raises(ValueError, match="Prior recovery state is incomplete"):
        _manage.install(
            PORT, NEXT, "systemd", elsewhere, confirm=True, grace=False, expected_original=lab.active,
            expected_previous_installation_id=trial.installation_id,
        )
    assert recovery.is_file() and recovery.name in lab.services.enabled
    assert state(lab) == before and not lab.services.run.called and not lab.writes


def test_removal_with_different_directories_cannot_retire_owners(lab, pair, tmp_path):
    elsewhere = replace(lab.roots, overrides=str(tmp_path / "other"))
    before = state(lab)
    with pytest.raises(ConfirmGateError, match="Removal directories differ"):
        persist.preflight_removal(pair, roots=elsewhere)
    with pytest.raises(ConfirmGateError, match="Removal directory differs"):
        _manage.remove(PORT, "systemd", elsewhere, confirm=True, expected_installation_id=pair[0][1])
    assert state(lab) == before and not lab.writes


@pytest.mark.parametrize("marker", ["unexpected", "missing", "malformed", "install_boot", "trial_boot"])
def test_trial_boot_status_and_removal_preserve_recovery_evidence(lab, marker):
    grace = marker != "unexpected"
    owner = install(lab, grace=grace)
    other = install(lab, OTHER)
    owners = [(PORT, owner.installation_id), (OTHER, other.installation_id)]
    review = persist.preflight_removal(owners, roots=lab.roots)
    trial = lab.roots.grace_files(PORT)[2]
    assert not trial.exists()
    if marker == "trial_boot":
        assert lab.reboot(owner) == "record-test-boot"
        assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    elif marker != "missing":
        value = "not-a-boot-id" if marker == "malformed" else lab.boot
        trial.write_text(value + "\n", encoding="ascii")
    before = state(lab)
    report = lab.status()
    assert report["installation_id"] == owner.installation_id
    assert report["pending_confirmation"] is grace
    assert report["apply_verified"] is (marker == "trial_boot")
    assert report["trial_boot_id"] == (lab.boot if marker == "trial_boot" else None)
    if marker in ("missing", "trial_boot"):
        assert not report["issues"] and report["activation"] == "enabled"
        assert persist.preflight_removal(owners, roots=lab.roots)
    else:
        assert report["issues"] and report["activation"] == "incomplete"
        if grace:
            assert any("boot" in issue.lower() for issue in report["issues"])
        with pytest.raises(ConfirmGateError, match="Recovery state retained"):
            persist.remove_group(owners, confirm=True, review_sha256=review, roots=lab.roots)
    assert state(lab) == before
    assert lab.writes == ([(PORT, EDIT)] if marker == "trial_boot" else [])


@pytest.mark.parametrize("case", ["damaged-group", "late-group", "late-single"])
def test_status_keeps_known_owner_and_blocks_interrupted_operations(lab, pair, case):
    assert apply.apply_installed(PORT, pair[0][1], state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    journal = lab.roots.journal(PORT if case == "late-single" else "group")
    if case == "damaged-group":
        journal.write_bytes(b'{"connector":"group"')
    else:
        tx, _, _ = _manage._prepare_removal(tuple(pair), lab.roots)
        data = json.dumps(tx.serialize()).encode() if case == "late-group" else b"{}"

        def interrupt(args, **kwargs):
            result = lab.services.dispatch(args, **kwargs)
            if args == ["systemctl", "is-enabled", lab.roots.primary(PORT, "systemd")[1].name]:
                journal.write_bytes(data)
            return result

        lab.services.run.side_effect = interrupt

    report = lab.status()
    assert report["installed_method"] == "systemd" and report["installation_id"] == pair[0][1]
    assert report["transaction_pending"] and report["activation"] == "incomplete"
    assert report["group_recovery_path"] == (None if case == "late-single" else str(journal))
    assert any(str(journal) in issue for issue in report["issues"])
    assert not any("unmanaged" in issue.lower() for issue in report["issues"])
    assert not report["apply_verified"] and lab.writes == [(PORT, EDIT)]


def test_status_rechecks_competing_writers_after_the_service_query(lab):
    owner = install(lab)
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    rule = lab.roots.primary(PORT, "udev")[1]
    rule.parent.mkdir(exist_ok=True)

    def introduce_writer(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", owner.paths[1].name]:
            rule.write_bytes(b"a competing rule")
        return result

    lab.services.run.side_effect = introduce_writer
    report = lab.status()
    assert report["effective_hex"] == report["persisted_hex"] == EDIT.hex()
    assert not report["apply_verified"] and report["activation"] == "incomplete"
    assert any(str(rule) in issue for issue in report["issues"])
    assert rule.read_bytes() == b"a competing rule" and lab.writes == [(PORT, EDIT)]


def test_status_cannot_verify_superseded_installation_with_identical_edid(lab):
    original = install(lab)
    assert apply.apply_installed(PORT, original.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    replacements = []

    def replace_while_reading(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", original.paths[1].name]:
            lab.services.run.side_effect = lab.services.dispatch
            replacements.append(install(lab))
        return result

    lab.services.run.side_effect = replace_while_reading
    stale = lab.status()
    assert stale["effective_hex"] == stale["persisted_hex"] == EDIT.hex()
    assert not stale["apply_verified"] and stale["activation"] == "incomplete"
    assert any("changed" in issue for issue in stale["issues"])
    current = lab.status()
    assert current["installation_id"] == replacements[0].installation_id != original.installation_id
    assert current["apply_verified"] and lab.writes == [(PORT, EDIT)]


def test_status_cannot_verify_a_trial_if_previous_backup_disappears_during_service_check(lab):
    previous = install(lab)
    owner = install(lab, data=NEXT, grace=True)
    assert lab.reboot(owner) == "record-test-boot"
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    recovery = lab.roots.grace_files(PORT)[-1]

    def lose_backup(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", recovery.name]:
            previous.backup_path.unlink()
        return result

    lab.services.run.side_effect = lose_backup
    report = lab.status()
    assert report["installation_id"] == owner.installation_id and report["pending_confirmation"]
    assert report["backup_verified"] is False and not report["apply_verified"]
    assert any("prior installation backup" in issue.lower() for issue in report["issues"])
    assert owner.backup_path.exists() and lab.writes == [(PORT, NEXT)]


@pytest.mark.parametrize("lost", ["backup", "prior-backup", "pending", "trial-boot"])
def test_status_rechecks_recovery_evidence_after_the_last_display_read(lab, monkeypatch, lost):
    first = install(lab)
    owner = first
    if lost != "backup":
        owner = install(lab, data=NEXT, grace=True)
        assert lab.reboot(owner) == "record-test-boot"
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    before = lab.status(include_pre_install=True)
    assert before["apply_verified"] and before["backup_verified"]
    if lost == "backup":
        assert before["pre_install_hex"] == DISPLAY.hex()
    pending, _, trial, _ = lab.roots.grace_files(PORT)
    target = {"pending": pending, "trial-boot": trial}.get(lost, first.backup_path)
    observe = system.override_status

    def interrupt(port):
        current = observe(port)
        monkeypatch.setattr(system, "override_status", observe)
        target.unlink()
        return current

    monkeypatch.setattr(system, "override_status", interrupt)
    result = lab.status(include_pre_install=True)
    assert not target.exists() and result["activation"] == "incomplete" and not result["apply_verified"]
    assert result["issues"] and result["pre_install_sha256"] is None and "pre_install_hex" not in result
    if lost in ("backup", "prior-backup"):
        assert result["backup_verified"] is False
    else:
        assert result["pending_confirmation"] and result["trial_boot_id"] is None
    assert len(lab.writes) == 1 and not lab.restores


def test_status_reports_overdue_trial_when_automatic_recovery_failed(lab):
    owner = install(lab, grace=True)
    assert lab.reboot(owner) == "record-test-boot"
    trial_boot = lab.boot
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)
    assert lab.status()["apply_verified"]
    lab.services.failures["systemctl", "disable", owner.paths[1].name] = 1
    with pytest.raises(PersistError, match="injected failure"):
        lab.reboot(owner)
    before = state(lab)
    report = lab.status()
    assert report["trial_boot_id"] == trial_boot != lab.boot
    assert report["pending_confirmation"] and not report["apply_verified"]
    assert report["activation"] == "incomplete" and not report["transaction_pending"]
    assert any("recovery has not completed" in issue for issue in report["issues"])
    assert state(lab) == before
    assert persist.run_grace_revert(
        PORT, state_dir=lab.roots.state, installation_id=owner.installation_id,
    ) == "reverted"
    assert lab.status()["installation_id"] is None and owner.backup_path.exists()


def test_removal_resamples_files_after_asking_the_service_manager(lab, pair):
    service = lab.roots.primary(OTHER, "systemd")[1]
    changed = service.read_bytes() + b"# concurrently updated\n"
    expected, enabled, active, slot = state(lab)
    key = str(service.relative_to(Path(lab.roots.state).parent))
    expected[key] = expected[key][0], changed

    def update(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", service.name]:
            service.write_bytes(changed)
        return result

    lab.services.run.side_effect = update
    with pytest.raises(ConfirmGateError, match="files changed during the service checks"):
        persist.preflight_removal(pair, roots=lab.roots)
    assert state(lab) == (expected, enabled, active, slot)
    assert not lab.writes


def test_group_rollback_when_service_returns_before_unlink(lab, pair):
    review = persist.preflight_removal(pair, roots=lab.roots)
    unit = lab.roots.primary(PORT, "systemd")[1].name
    before = state(lab)
    disabled = False
    checks = 0

    def reenabling(args, **kwargs):
        nonlocal disabled, checks
        if args == ["systemctl", "disable", unit]:
            disabled = True
        if disabled and args == ["systemctl", "is-enabled", unit]:
            checks += 1
            if checks == 2:
                lab.services.enabled.add(unit)
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = reenabling
    with pytest.raises(PersistError, match="group service remains enabled"):
        persist.remove_group(pair, confirm=True, review_sha256=review, roots=lab.roots)
    assert checks >= 2 and state(lab) == before
    assert not lab.writes and not lab.roots.journal("group").exists()


def test_stale_payload_between_writer_check_and_apply_is_never_sent(lab, monkeypatch, capsys):
    owner = install(lab)
    payload = owner.path
    original = Path.read_bytes
    replaced = False

    def replace_after_check(path):
        nonlocal replaced
        data = original(path)
        if path == payload and not replaced:
            replaced = True
            path.write_bytes(NEXT)
        return data

    with monkeypatch.context() as racing:
        racing.setattr(Path, "read_bytes", replace_after_check)
        service_apply(lab, owner.installation_id, racing, capsys, "payload changed before activation")
    assert replaced and payload.read_bytes() == NEXT and not lab.writes
    assert not lab.roots.journal(PORT).exists()
    report = lab.status()
    assert report["installation_id"] == owner.installation_id and not report["apply_verified"]
    assert any("file changed" in issue for issue in report["issues"])


def test_legacy_baseline_without_owner_cannot_displace_a_live_override(lab, monkeypatch, capsys):
    original = install(lab)
    assert apply.apply_installed(PORT, original.installation_id, state_dir=lab.roots.state)
    replacement = install(lab, data=NEXT)
    owner = lab.roots.record(PORT)
    data = json.loads(owner.read_bytes())
    # Early records bound only the display baseline, not the previous owner and service.
    del data["artifacts"][str(replacement.backup_path)]
    owner.write_text(json.dumps(data))
    replacement.backup_path.write_text(json.dumps({"original": DISPLAY.hex()}))
    before = state(lab)
    service_apply(lab, replacement.installation_id, monkeypatch, capsys, "Cannot verify the replaced installation")
    assert state(lab) == before and lab.writes == [(PORT, EDIT)]
    assert lab.active == lab.override == EDIT and not lab.restores


@pytest.mark.parametrize("oneshot", [False, True])
def test_concurrent_update_during_publication_is_preserved_for_recovery(lab, monkeypatch, oneshot):
    if oneshot:
        # The file changes after the live write, during the final readback.
        path = lab.roots.primary(PORT, "udev", oneshot=True)[1]
        applied = lab.roots.trial_files(PORT)[2]
        observe = system.override_status

        def competing_rule(port):
            status = observe(port)
            if applied.exists():
                path.write_bytes(b"# new rule\n")
            return status

        monkeypatch.setattr(system, "override_status", competing_rule)
        # The post-read writer check now detects the changed rule before publication.
        message = "Installed file changed since this operation:"
        expected = b"# new rule\n"
    else:
        # Another installer updates the EDID while the new service is enabling.
        path = lab.roots.primary(PORT, "systemd")[0]

        def competing_payload(args, **kwargs):
            result = lab.services.dispatch(args, **kwargs)
            if args[:2] == ["systemctl", "enable"]:
                path.write_bytes(NEXT)
            return result

        lab.services.run.side_effect = competing_payload
        message = "installed EDID changed before publication"
        expected = NEXT
    with pytest.raises(PersistenceRollbackError, match=message) as failure:
        install(lab, oneshot=oneshot)
    journal = lab.roots.journal(PORT)
    detail = json.loads(journal.read_bytes())["failure"]
    assert str(journal) in str(failure.value) and message in detail and str(path) in detail
    if oneshot:
        assert f"{message} {path}" in detail
    assert path.read_bytes() == expected and not lab.roots.record(PORT).exists()
    assert not lab.services.enabled and lab.active == DISPLAY and lab.override is None
    assert len(lab.restores) == len(lab.writes) == int(oneshot)


def test_confirm_oneshot_promotes_atomically_to_permanent_90_rule_and_rolls_back(lab):
    roots = lab.roots
    trial = install(lab, oneshot=True)
    old_rule = roots.primary(PORT, "udev", oneshot=True)[1]
    new_rule = roots.primary(PORT, "udev", oneshot=False)[1]
    assert old_rule.is_file() and not new_rule.exists()
    assert persist.is_oneshot_install_pending(PORT, state_dir=roots.state) is True

    # Reload failure rolls back promotion cleanly, leaving 91- rule and markers intact.
    before = state(lab)
    lab.services.failures["udevadm", "control", "--reload-rules"] = 1
    with pytest.raises(PersistError, match="udevadm"):
        persist.confirm_oneshot(
            PORT, confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id,
        )
    assert state(lab) == before and old_rule.is_file() and not new_rule.exists()

    # Retry succeeds and promotes atomically to 90- permanent udev rule.
    assert persist.confirm_oneshot(
        PORT, confirm=True, state_dir=roots.state, expected_installation_id=trial.installation_id,
    )
    assert new_rule.is_file() and not old_rule.exists()
    assert all(not p.exists() for p in roots.trial_files(PORT))
    assert not roots.journal(PORT).exists()
    assert persist.is_oneshot_install_pending(PORT, state_dir=roots.state) is False
    record = _state.read_installation(PORT, roots.state)
    assert record is not None and not record.oneshot and record.activation == "confirmed"
    report = lab.status()
    assert report["udev_oneshot"] is False
    assert report["udev_rule_path"] == str(new_rule)
    assert report["pending_confirmation"] is False
    assert report["apply_verified"] is True
    assert report["display_state_label"] == "Active"


def test_status_isolates_unrelated_boot_probe_errors_for_local_installs(lab, monkeypatch):
    owner = install(lab)
    assert apply.apply_installed(PORT, owner.installation_id, state_dir=lab.roots.state)

    class _DeniedLoader:
        supports_recovery_entry = True

        def has_kernel_arg(self, _arg):
            raise PermissionError("grub.cfg denied")

        def has_recovery_entry(self):
            raise RuntimeError("entry parse failed")

    class _DeniedBuilder:
        def is_firmware_file_registered(self, _path):
            raise PermissionError("initrd denied")

    monkeypatch.setattr(persist, "_resolve_status_bootloader_backend", lambda: _DeniedLoader())
    monkeypatch.setattr(persist, "_resolve_status_initramfs_backend", lambda: _DeniedBuilder())
    report = lab.status()
    assert report["issues"] == []
    assert report["access_notes"] == []
    assert report["boot_probe_notes"]
    assert report["apply_verified"] is True
    assert report["state_label"] == "active_matches_persisted"
    assert report["display_state_label"] == "Active"
    assert report["firmware_kernel_arg_next_boot"] is None
    assert report["firmware_recovery_entry"] is None
    assert report["firmware_initramfs_snippet"] is None


def test_status_reports_oneshot_consumed_after_reboot_without_confirm(lab):
    install(lab, oneshot=True)
    # Simulate rebooting back to native EDID without confirming.
    lab.boot = "5c3785e7-cb64-4681-acd3-7355ae783e33"
    lab.active = DISPLAY
    lab.override = None
    report = lab.status()
    assert report["issues"] == []
    assert report["state_label"] == "oneshot_consumed"
    assert "ended" in report["display_state_label"].lower()
    assert report["apply_verified"] is False


def test_status_surfaces_quarantine_witnesses_temp_override_and_edid_error(lab, monkeypatch):
    qdir = Path(lab.roots.state) / f"quarantined-{PORT}-{'a' * 32}"
    qdir.mkdir(parents=True)
    (qdir / "reason.txt").write_text(
        f"connector={PORT}\ninstallation_id={'a' * 32}\nmethod=systemd\nreason=tier1 failed\n",
        encoding="utf-8",
    )
    witness_file = Path(lab.roots.state) / f"deadline-reboot-{PORT}-{'b' * 32}.witness"
    witness_file.write_text(json.dumps({"connector": PORT, "installation_id": "b" * 32, "boot": lab.boot}))
    lab.override = EDIT
    lab.active = EDIT

    report = lab.status()
    assert report["issues"] == []
    assert report["temporary_override_active"] is True
    assert report["temporary_override_sha256"] == _state.digest(EDIT)
    assert "Temporary override active" in report["display_state_label"]
    assert report["quarantined_trials"] == [{
        "installation_id": "a" * 32,
        "path": str(qdir),
        "reason": "tier1 failed",
        "method": "systemd",
        "access_limited": False,
    }]
    assert report["reboot_witnesses"] == [{
        "kind": "deadline",
        "installation_id": "b" * 32,
        "boot": lab.boot,
        "path": str(witness_file),
    }]

    # PermissionError reading quarantine reason.txt never poisons status.
    real_read_text = Path.read_text

    def deny_reason(path, *args, **kwargs):
        if path == qdir / "reason.txt":
            raise PermissionError("0600 root only")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", deny_reason)
    monkeypatch.setattr(system, "override_status", lambda _c: system.OverrideStatus(True, DISPLAY, None))
    monkeypatch.setattr(persist, "read_edid_from_drm", lambda _c: (_ for _ in ()).throw(PermissionError("denied")))
    report2 = lab.status()
    assert report2["issues"] == []
    assert report2["quarantined_trials"][0]["access_limited"] is True
    assert report2["quarantined_trials"][0]["reason"] is None
    assert report2["connected"] is True
    assert report2["edid_read_error"] is not None and "Permission denied" in report2["edid_read_error"]


def test_status_and_firmware_pass_pinned_expectations_when_supported(lab, monkeypatch):
    from edid_wizard.persist import firmware

    calls = []

    class _PinAwareImage:
        def verify_firmware_file(self, path, *, expected_bytes=None, expected_sha256=None):
            calls.append((path, expected_bytes, expected_sha256))
            return True

    assert firmware._verify_image_file(
        _PinAwareImage(), "/lib/firmware/edid/card0-HDMI-A-1.bin", lambda _p: False,
        expected_bytes=EDIT, expected_sha256=_state.digest(EDIT),
    ) is True
    assert calls == [("/lib/firmware/edid/card0-HDMI-A-1.bin", EDIT, _state.digest(EDIT))]


def test_record_live_trial_witness_logs_warning_on_failure(tmp_path, caplog):
    from edid_wizard.persist import _trial_witness

    with caplog.at_level("WARNING"):
        assert _trial_witness.record_live_trial_witness(
            PORT, DISPLAY, EDIT, state_dir=str(tmp_path), current_boot="invalid",
        ) is False
    assert any("invalid or unreadable boot ID" in rec.getMessage() for rec in caplog.records)
