"""Offline persistence and compensation checks. All writers and service calls use the temporary lab."""

import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, PersistenceRollbackError, PersistError
from edid_wizard.persist import _manage, apply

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
        assert any("as administrator" in issue for issue in report["issues"])
    assert lab.status()["backup_verified"] is True and state(lab) == before
    assert not lab.writes


@pytest.fixture
def pair(lab):
    return [(port, install(lab, port).installation_id) for port in (PORT, OTHER)]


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
        message = "Installed file changed during confirmation"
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
    assert path.read_bytes() == expected and not lab.roots.record(PORT).exists()
    assert not lab.services.enabled and lab.active == DISPLAY and lab.override is None
    assert len(lab.restores) == len(lab.writes) == int(oneshot)
