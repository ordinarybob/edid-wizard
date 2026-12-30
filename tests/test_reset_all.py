"""Reset saved Linux installations in private directories with an inert service and boot model."""

import json
from pathlib import Path

import pytest

from edid_wizard import persist, system
from edid_wizard._errors import ConfirmGateError, PersistError
from edid_wizard.cli import build_parser, main
from edid_wizard.persist import reset
from edid_wizard.persist._state import read_installation

from .persist_lab import PORT, Lab, display_variant

FIRST = "card0-DP-1"
SECOND = "card1-DP-2"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    room = Lab(tmp_path, monkeypatch)
    monkeypatch.setattr(reset, "Paths", lambda: room.roots)
    return room


def _preview(capsys, *, code=0):
    assert main(["reset-all", "--dry-run", "--json"]) == code
    return json.loads(capsys.readouterr().out)


def _commit(capsys, preview, *, code=0):
    assert main(["reset-all", "--review-sha256", preview["review_sha256"], "--confirm", "--json"]) == code
    return json.loads(capsys.readouterr().out)


def _files(lab):
    return {p: (p.read_bytes(), p.stat().st_mode) for p in Path(lab.roots.state).parent.rglob("*") if p.is_file()}


def test_empty_reset_does_not_create_state_or_touch_unmanaged_files(lab, capsys):
    stray = lab.roots.primary(FIRST, "systemd")[0]
    stray.parent.mkdir()
    stray.write_bytes(b"unmanaged")
    before = _files(lab)
    preview = _preview(capsys)
    assert preview["ok"] and preview["dry_run"] and not preview["installations"]
    assert len(preview["review_sha256"]) == 64
    assert _preview(capsys) == preview and _commit(capsys, preview)["removed"] == 0
    assert main(["reset-all", "--dry-run"]) == 0
    assert "Nothing to remove" in capsys.readouterr().out
    assert not Path(lab.roots.state).exists() and _files(lab) == before
    assert not lab.services.run.called and not lab.writes


@pytest.mark.parametrize("method", ["systemd", "udev"])
def test_reset_blocks_an_installed_writer_after_owner_loss(lab, capsys, method):
    item = lab.install(method, connector=FIRST)
    lab.roots.record(FIRST).unlink()
    before = _files(lab)
    lab.services.run.reset_mock()
    preview = _preview(capsys, code=1)
    blocked, = preview["installations"]
    assert not preview["ok"] and preview["review_sha256"] is None
    assert blocked["connector"] == FIRST and blocked["outcome"] == "blocked"
    assert "No installation owner" in blocked["issue"] and any(str(p) in blocked["issue"] for p in item.paths)
    assert _files(lab) == before and not lab.services.run.called and not lab.writes


@pytest.mark.parametrize("writer", ["grace", "dispatcher", "one-shot"])
def test_reset_discovers_exact_orphan_writer_names_without_creating_state(lab, capsys, writer):
    roots = lab.roots
    path = {
        "grace": roots.grace_files(FIRST)[-1],
        "dispatcher": roots.primary(FIRST, "udev")[-1],
        "one-shot": roots.primary(FIRST, "udev", oneshot=True)[1],
    }[writer]
    path.parent.mkdir()
    path.with_name("vendor.service").write_bytes(b"unrelated")
    path.with_name("edid-wizard-card0-DP-0.service").write_bytes(b"invalid connector")
    path.with_name("copy-" + path.name).write_bytes(b"private copy")
    path.with_name(path.name + ".old").write_bytes(b"retired")
    assert not _preview(capsys)["installations"]
    path.write_bytes(b"unknown owner")
    preview = _preview(capsys, code=1)
    row, = preview["installations"]
    assert row["connector"] == FIRST and row["outcome"] == "blocked" and str(path) in row["issue"]
    assert preview["review_sha256"] is None and not Path(roots.state).exists()
    assert path.read_bytes() == b"unknown owner" and not lab.services.run.called and not lab.writes


def test_reset_limits_orphan_writers_across_directories(lab, monkeypatch):
    monkeypatch.setattr(reset, "_MAX_STATE_ENTRIES", 1)
    for path in (lab.roots.primary(FIRST, "systemd")[1], lab.roots.primary(SECOND, "udev")[1]):
        path.parent.mkdir()
        path.write_bytes(b"unowned")
    before = _files(lab)
    with pytest.raises(PersistError, match="Too many saved"):
        persist.preflight_reset_all()
    assert _files(lab) == before and not lab.services.run.called and not lab.writes


def test_reset_requires_explicit_confirmation_and_one_review_digest(lab, monkeypatch):
    key = ["--review-sha256", "a" * 64]

    def forbidden(*args, **kwargs):
        pytest.fail("Checked a device or owner before validating the request")

    monkeypatch.setattr(reset, "_inventory", forbidden)
    monkeypatch.setattr(persist, "require_root", forbidden)
    for flags in ([], ["--confirm"], key, [*key, "--dry-run"], ["--confirm", "--dry-run"],
                  ["--review-sha256", "A" * 64, "--confirm"]):
        assert main(["reset-all", *flags]) == 64
    for flags in (["--yes"], ["--conf"], [*key, *key, "--confirm"]):
        with pytest.raises(SystemExit):
            build_parser().parse_args(["reset-all", *flags])
    with pytest.raises(ConfirmGateError):
        persist.reset_all(review_sha256=key[1])
    assert not Path(lab.roots.state).exists()


@pytest.mark.parametrize("confirmed", [False, True])
def test_reset_all_reviews_disconnected_mixed_owners_and_keeps_backups(lab, monkeypatch, capsys, confirmed):
    firmware = lab.install("firmware", display_variant(2))
    service = lab.install("systemd", display_variant(3), connector=FIRST)
    trial = lab.install("systemd", display_variant(4), connector=FIRST, install_grace=True)
    lab.services.enabled.discard(trial.paths[1].name)  # Inactive, still installed.
    rehearsal = "card4-DP-4"
    persist.install_grace_rehearsal_unit(
        rehearsal, confirm=True, state_dir=lab.roots.state, service_dir=lab.roots.services,
        rehearsal_marker_dir=lab.roots.rehearsal,
    )
    ordinary = lab.install("udev", display_variant(5), connector=SECOND)
    monkeypatch.setattr("edid_wizard.persist._paths.uses_systemd_udev", lambda: False)
    port = "card3-DP-7"
    once = lab.install("udev", display_variant(6), connector=port, oneshot=True)
    if confirmed:
        assert persist.confirm_oneshot(
            port, confirm=True, state_dir=lab.roots.state, expected_installation_id=once.installation_id,
        )
    lab.boot = "82331f3c-a1b2-493a-976d-8257c7f73a8e"
    lab.connected = False
    live = (lab.active, lab.override, list(lab.writes))
    records = [firmware, service, trial, ordinary, once]
    archives = {item.backup_path: item.backup_path.read_bytes() for item in records}

    def forbidden(*args, **kwargs):
        pytest.fail("Reset needs only the stored installation, including for removed GPUs")

    for name in ("connector_connected", "override_status", "read_edid_from_drm", "write_edid_to_drm"):
        monkeypatch.setattr(system, name, forbidden)
    for name in ("read_edid_from_drm", "list_drm_connectors"):
        monkeypatch.setattr(persist, name, forbidden)
    before = _files(lab)
    lab.services.run.reset_mock()
    preview = _preview(capsys)
    assert preview == _preview(capsys)
    assert _files(lab) == before and lab.image.regenerate_calls == 1
    assert all(call.args[0][:2] == ["systemctl", "is-enabled"] for call in lab.services.run.call_args_list)
    entries = {item["connector"]: item for item in preview["installations"]}
    assert list(entries) == sorted([PORT, FIRST, SECOND, port, rehearsal])
    assert entries[port]["mode"] == ("ordinary" if confirmed else "one-shot trial")
    if confirmed:
        assert lab.roots.primary(port, "udev", oneshot=False)[1].exists()
        assert not lab.roots.primary(port, "udev", oneshot=True)[1].exists()
    assert entries[rehearsal]["mode"] == "rehearsal" and not entries[rehearsal]["backups"]
    assert set(entries[FIRST]["backups"]) == {str(service.backup_path), str(trial.backup_path)}
    assert entries[PORT]["method"] == "firmware" and entries[SECOND]["method"] == "udev"
    report = _commit(capsys, preview)
    assert report["ok"] and report["removed"] == len(entries) and not report["dry_run"]
    assert all(row["outcome"] == "removed" for row in report["installations"])
    assert persist.list_installations(state_dir=lab.roots.state) == []
    assert not lab.services.enabled and not lab.loader.args and not lab.loader.recovery
    assert not lab.image.registered and not lab.image.images and lab.image.regenerate_calls == 2
    assert all(not p.exists() for item in records for p in item.paths)
    assert all(not p.exists() for p in lab.roots.trial_files(port))
    assert {p: p.read_bytes() for p in archives} == archives
    assert (lab.active, lab.override, lab.writes) == live and not lab.restores


@pytest.mark.parametrize("change", ["added", "removed", "generation", "identical-file", "disabled", "new-boot"])
def test_reset_rejects_a_changed_set_before_any_removal(lab, capsys, change):
    lab.install("systemd", display_variant(2), connector=FIRST)
    prior = lab.install("systemd", display_variant(3), connector=SECOND, install_grace=change == "new-boot")
    preview = _preview(capsys)
    if change == "added":
        lab.install("udev")
    elif change == "removed":
        assert lab.remove("systemd", connector=SECOND, expected_installation_id=prior.installation_id)
    elif change == "generation":
        lab.install("systemd", display_variant(3), connector=SECOND)
    elif change == "identical-file":
        previous = prior.path.rename(prior.path.with_suffix(".old"))
        prior.path.write_bytes(previous.read_bytes())
    elif change == "disabled":
        lab.services.enabled.discard(prior.paths[1].name)
    else:
        lab.boot = "56593f3a-cc90-4ccb-a91a-d685e64cd6fb"
        assert persist.run_grace_revert(
            SECOND, state_dir=lab.roots.state, installation_id=prior.installation_id,
        ) == "record-test-boot"
    before = _files(lab)
    lab.services.run.reset_mock()
    assert "changed" in _commit(capsys, preview, code=64)["error"]
    assert all(call.args[0][1] == "is-enabled" for call in lab.services.run.call_args_list)
    assert read_installation(FIRST, lab.roots.state) is not None and not lab.writes
    after = _files(lab)
    assert {p: after[p] for p in before} == before


@pytest.mark.parametrize("problem", [
    "directory", "link", "redirect", "changed", "missing-backup", "damaged-backup", "pending", "wrong-claim",
    "rules-root", "writable-record",
])
def test_reset_blocks_unowned_or_unrecoverable_paths_without_offering_approval(lab, tmp_path, capsys, problem):
    item = lab.install("udev", display_variant(1), oneshot=problem == "wrong-claim")
    record = lab.roots.record(PORT)
    if problem == "directory":
        directory = item.path.parent
        relocated = directory.rename(tmp_path / "moved")
        directory.symlink_to(relocated, target_is_directory=True)
    elif problem == "link":
        elsewhere = item.path.rename(tmp_path / "other")
        item.path.symlink_to(elsewhere)
    elif problem == "redirect":
        owner = json.loads(record.read_bytes())
        owner["roots"]["overrides"] = str(tmp_path)
        record.write_text(json.dumps(owner))
    elif problem == "rules-root":
        owner = json.loads(record.read_bytes())
        owner["roots"]["rules"] = str(tmp_path / "alternate")
        record.write_text(json.dumps(owner))
    elif problem == "writable-record":
        record.chmod(0o666)
    elif problem == "changed":
        item.paths[1].write_bytes(b"other rule")
    elif problem == "missing-backup":
        item.backup_path.unlink()
    elif problem == "damaged-backup":
        item.backup_path.write_bytes(item.backup_path.read_bytes() + b" ")
    elif problem == "pending":
        lab.roots.journal(SECOND).write_bytes(b"{")
    else:
        lab.roots.trial_files(PORT)[4].write_bytes(b"foreign claim")
    before = _files(lab)
    report = _preview(capsys, code=1)
    assert not report["ok"] and report["review_sha256"] is None
    blocked, = [entry for entry in report["installations"] if entry["outcome"] == "blocked"]
    assert blocked["issue"] and blocked["connector"] == (SECOND if problem == "pending" else PORT)
    if problem == "rules-root":
        assert "directories do not match" in blocked["issue"]
    if problem == "writable-record":
        assert f"Untrusted installation file: {record}" in blocked["issue"]
    if problem == "pending":
        assert blocked["recovery_record"] == str(lab.roots.journal(SECOND))
    assert _files(lab) == before and record.exists()


@pytest.mark.parametrize("rehearsal", [False, True])
def test_reset_refuses_a_valid_owner_outside_configured_locations(lab, tmp_path, capsys, rehearsal):
    first = lab.install("systemd", connector=FIRST)
    preview = _preview(capsys)
    other = tmp_path / "alternate"
    if rehearsal:
        extra = persist.install_grace_rehearsal_unit(
            SECOND, confirm=True, state_dir=lab.roots.state, service_dir=lab.roots.services,
            rehearsal_marker_dir=str(other),
        )
    else:
        extra = lab.install("systemd", display_variant(2), connector=SECOND, edid_dir=str(other))
    before, enabled = _files(lab), lab.services.enabled.copy()
    report = _preview(capsys, code=1)
    reviewed, blocked = report["installations"]
    assert not report["ok"] and report["review_sha256"] is None
    assert reviewed["installation_id"] == first.installation_id and reviewed["outcome"] == "reviewed"
    assert blocked["connector"] == SECOND and blocked["outcome"] == "blocked"
    assert f"directories do not match the configured locations for {SECOND}" in blocked["issue"]
    assert _files(lab) == before
    assert "changed" in _commit(capsys, preview, code=64)["error"]
    assert read_installation(SECOND, lab.roots.state).installation_id == extra.installation_id
    assert first.path.exists() and extra.path.exists() and lab.services.enabled == enabled
    assert not lab.writes and not lab.restores
    if rehearsal:
        assert not other.exists()


def test_reset_protects_the_previous_backup_of_an_unconfirmed_trial(lab, capsys):
    prior = lab.install("systemd", display_variant())
    trial = lab.install("systemd", display_variant(2), install_grace=True)
    preview = _preview(capsys)
    archives = {item.backup_path: item.backup_path.read_bytes() for item in (prior, trial)}
    recovery = {path: path.read_bytes() for path in lab.roots.grace_files(PORT) if path.is_file()}
    prior.backup_path.chmod(0o620)
    report = _preview(capsys, code=1)
    blocked, = report["installations"]
    assert report["review_sha256"] is None and blocked["outcome"] == "blocked"
    assert f"Untrusted installation file: {prior.backup_path}" in blocked["issue"]
    assert "changed" in _commit(capsys, preview, code=64)["error"]
    assert lab.status()["pending_confirmation"] and trial.path.read_bytes() == display_variant(2)
    assert {path: path.read_bytes() for path in recovery} == recovery

    prior.backup_path.chmod(0o600)
    fresh = _preview(capsys)
    assert set(fresh["installations"][0]["backups"]) == {str(path) for path in archives}
    assert _commit(capsys, fresh)["removed"] == 1
    assert not trial.path.exists() and not lab.services.enabled and not lab.writes
    assert {path: path.read_bytes() for path in archives} == archives


@pytest.mark.parametrize("rollback_failure", [False, True])
def test_reset_reports_independent_results_and_preserves_recovery_evidence(lab, capsys, rollback_failure):
    first = lab.install("systemd", display_variant(), connector=FIRST)
    second = lab.install("udev", display_variant(2), connector=SECOND)
    preview = _preview(capsys)
    unit = first.paths[1].name

    def fail_after_disable(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", unit]:
            result.returncode = 1
        return result

    lab.services.run.side_effect = fail_after_disable
    if rollback_failure:
        lab.services.failures["systemctl", "enable", unit] = 1
    result = _commit(capsys, preview, code=1)
    failed, removed = result["installations"]
    assert not result["ok"] and result["removed"] == 1
    assert failed["outcome"] == "failed" and failed["installation_id"] == first.installation_id
    assert "disable" in failed["issue"] and (unit in lab.services.enabled) != rollback_failure
    assert failed["recovery_record"] == (str(lab.roots.journal(FIRST)) if rollback_failure else "")
    assert lab.roots.journal(FIRST).exists() is rollback_failure
    assert removed["outcome"] == "removed" and removed["installation_id"] == second.installation_id
    assert first.path.read_bytes() == display_variant() and not second.path.exists()
    assert first.backup_path.exists() and second.backup_path.exists() and not lab.writes and not lab.restores


def test_reset_rechecks_the_next_owner_after_an_earlier_service_operation(lab, capsys):
    first = lab.install("systemd", connector=FIRST)
    second = lab.install("systemd", connector=SECOND)
    preview = _preview(capsys)

    def exchange_payload(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", first.paths[1].name]:
            old = second.path.rename(second.path.with_suffix(".old"))
            second.path.write_bytes(old.read_bytes())
        return result

    lab.services.run.side_effect = exchange_payload
    result = _commit(capsys, preview, code=1)
    removed, failed = result["installations"]
    assert removed["outcome"] == "removed" and "changed" in failed["issue"]
    assert second.path.exists() and second.paths[1].name in lab.services.enabled
    assert not lab.roots.journal(SECOND).exists() and not lab.writes


@pytest.mark.parametrize("index", range(8))
def test_reset_discovers_pending_recovery_without_an_owner_and_ignores_unrelated_names(lab, capsys, index):
    roots = lab.roots
    path = [*roots.grace_files(FIRST)[:3], *roots.trial_files(FIRST)][index]
    path.parent.mkdir()
    sibling = path.with_name(path.name + ".old")
    sibling.write_bytes(b"private copy")
    assert not _preview(capsys)["installations"]
    path.write_bytes(b"interrupted")
    assert persist.list_installations(state_dir=roots.state) == [FIRST]
    report = _preview(capsys, code=1)
    row, = report["installations"]
    assert row["connector"] == FIRST and row["outcome"] == "blocked" and report["review_sha256"] is None
    assert path.read_bytes() == b"interrupted" and sibling.read_bytes() == b"private copy" and not lab.writes


@pytest.mark.parametrize("when", ["preview", "before-journal", "after-disable"])
@pytest.mark.parametrize("change", ["writer", "marker"])
def test_reset_preserves_unreviewed_writers_and_recovery_evidence_during_service_calls(lab, capsys, when, change):
    owner = lab.install("systemd", connector=FIRST)
    unit = owner.paths[1]
    extra = lab.roots.primary(FIRST, "udev")[1] if change == "writer" else lab.roots.grace_files(FIRST)[0]
    extra.parent.mkdir(exist_ok=True)
    preview = None if when == "preview" else _preview(capsys)
    queries = 0

    def introduce_file(args, **kwargs):
        nonlocal queries
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name]:
            queries += 1
            if when == "preview" or (when == "before-journal" and queries == 2) or not unit.exists():
                extra.write_bytes(b"not reviewed")
                lab.services.run.side_effect = lab.services.dispatch
        return result

    lab.services.run.side_effect = introduce_file
    report = _preview(capsys, code=1) if preview is None else _commit(capsys, preview, code=1)
    row, = report["installations"]
    assert not report["ok"] and not report["removed"] and str(extra) in row["issue"]
    assert owner.path.is_file() and unit.exists() and unit.name in lab.services.enabled
    assert extra.read_bytes() == b"not reviewed" and not lab.roots.journal(FIRST).exists()
    assert owner.backup_path.exists() and not lab.writes


def test_reset_rehearsal_checks_reviewed_writer_directories_before_opening_journal(lab, capsys):
    unit = lab.rehearse().path
    rule = lab.roots.primary(PORT, "udev")[1]
    rule.parent.mkdir(exist_ok=True)
    preview = _preview(capsys)
    queries = 0

    def intervene(args, **kwargs):
        nonlocal queries
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", unit.name]:
            queries += 1
            if queries == 2:
                rule.write_bytes(b"new writer")
        return result

    lab.services.run.side_effect = intervene
    result = _commit(capsys, preview, code=1)
    row, = result["installations"]
    assert row["outcome"] == "failed" and str(rule) in row["issue"]
    assert rule.read_bytes() == b"new writer" and unit.exists() and unit.name in lab.services.enabled
    assert lab.roots.record(PORT).exists() and not lab.roots.journal(PORT).exists() and not lab.writes


@pytest.mark.parametrize("change", ["owner", "identical-file", "backup", "writer", "service"])
@pytest.mark.parametrize("stage", ["preview", "commit"])
def test_reset_rechecks_earlier_generations_before_removing_the_first_display(lab, capsys, change, stage):
    first = lab.install("systemd", connector=FIRST)
    second = lab.install("systemd", connector=SECOND)
    preview = _preview(capsys) if stage == "commit" else None
    lab.services.run.reset_mock()

    def change_earlier_owner(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "is-enabled", second.paths[1].name]:
            lab.services.run.side_effect = lab.services.dispatch
            if change == "owner":
                path = lab.roots.record(FIRST)
                owner = json.loads(path.read_bytes())
                owner["installation_id"] = "a" * 32
                path.write_text(json.dumps(owner))
            elif change == "identical-file":
                old = first.path.rename(first.path.with_suffix(".old"))
                first.path.write_bytes(old.read_bytes())
            elif change == "backup":
                first.backup_path.write_bytes(first.backup_path.read_bytes() + b" ")
            elif change == "writer":
                rule = lab.roots.primary(FIRST, "udev")[1]
                rule.parent.mkdir(exist_ok=True)
                rule.write_bytes(b"unreviewed")
            else:
                lab.services.enabled.discard(first.paths[1].name)
        return result

    lab.services.run.side_effect = change_earlier_owner
    result = _preview(capsys, code=64) if preview is None else _commit(capsys, preview, code=64)
    assert "changed" in result["error"] and not result.get("review_sha256")
    assert all(call.args[0][1] == "is-enabled" for call in lab.services.run.call_args_list)
    assert first.path.exists() and second.path.exists() and not lab.writes
    expected = {second.paths[1].name}
    if change != "service":
        expected.add(first.paths[1].name)
    assert lab.services.enabled == expected


def test_reset_only_reports_group_recovery_for_its_members(lab, capsys):
    item = lab.install("systemd")
    roots = lab.roots
    path = roots.record(PORT)
    owner = json.loads(path.read_bytes())
    del owner["artifacts"][str(item.backup_path)]
    path.write_text(json.dumps(owner))
    group = reset.Transaction.systemd_group(roots, {c: [roots.record(c)] for c in (FIRST, SECOND)})
    with group.protect():
        before = _files(lab)
        report = _preview(capsys, code=1)
        rows = {r["connector"]: r for r in report["installations"]}
        assert report["review_sha256"] is None
        assert "No verified backup" in rows[PORT]["issue"] and not rows[PORT]["recovery_record"]
        assert all(rows[c]["recovery_record"] == str(group.journal) for c in (FIRST, SECOND))
        assert main(["reset-all", "--dry-run"]) == 1
        text = capsys.readouterr().out
        assert text.count(str(group.journal)) == 2
        for connector in (FIRST, SECOND):
            assert f"Incomplete group operation for {connector}. Recovery record: {group.journal}\n" in text
            assert f"persist-status {connector}\n" in text
        assert f"persist-status {PORT}\n  Recovery record " not in text
        assert "Resolve the blocked entries" in text and "--review-sha256" not in text
        assert _files(lab) == before and not lab.writes


def test_reset_keeps_the_service_error_when_the_group_journal_is_unreadable(lab, capsys):
    item = lab.install("systemd")
    preview = _preview(capsys)
    journal = lab.roots.journal("group")
    unit = item.paths[1].name

    def interrupt(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", unit]:
            journal.write_bytes(b"{")
            result.returncode = 1
        return result

    lab.services.run.side_effect = interrupt
    report = _commit(capsys, preview, code=1)
    row, = report["installations"]
    assert row["outcome"] == "failed" and "disable" in row["issue"] and not row["recovery_record"]
    assert "Unreadable group recovery record" in report["issue"] and journal.read_bytes() == b"{"
    assert unit in lab.services.enabled and item.path.exists() and item.backup_path.exists() and not lab.writes


def test_reset_refuses_owner_replaced_during_capture(lab, monkeypatch, capsys):
    prior = lab.install("systemd")

    def replace_after_read(connector, state_dir):
        owner = read_installation(connector, state_dir)
        monkeypatch.setattr(reset, "read_installation", read_installation)
        lab.install("systemd", display_variant(2))
        return owner

    monkeypatch.setattr(reset, "read_installation", replace_after_read)
    report = _preview(capsys, code=1)
    row, = report["installations"]
    assert "installation changed during review" in row["issue"] and report["review_sha256"] is None
    assert read_installation(PORT, lab.roots.state).installation_id != prior.installation_id
    assert prior.path.read_bytes() == display_variant(2) and prior.backup_path.exists() and not lab.writes


def test_reset_stops_if_a_new_writer_appears_during_review(lab, capsys):
    first = lab.install("systemd", connector=FIRST)
    preview = _preview(capsys)
    extra = lab.roots.primary(SECOND, "systemd")[1]

    def arrive(args, **kwargs):
        if args == ["systemctl", "is-enabled", first.paths[1].name]:
            extra.write_bytes(b"unreviewed")
        return lab.services.dispatch(args, **kwargs)

    lab.services.run.side_effect = arrive
    assert "installation list changed" in _commit(capsys, preview, code=64)["error"]
    assert first.path.exists() and first.paths[1].name in lab.services.enabled
    assert extra.read_bytes() == b"unreviewed" and not lab.writes


@pytest.mark.parametrize("late", ["journal", "unsafe-directory", "none"])
def test_reset_text_distinguishes_completed_removal_from_final_inventory(lab, capsys, late):
    first = lab.install("systemd", connector=FIRST)
    preview = _preview(capsys)
    journal = lab.roots.journal(SECOND)

    def arrive(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", first.paths[1].name]:
            if late == "journal":
                journal.write_bytes(b"interrupted")
            elif late == "unsafe-directory":
                lab.services.run.side_effect = lab.services.dispatch
                lab.install("systemd", display_variant(2), connector=SECOND)
                Path(lab.roots.rules).symlink_to(lab.roots.overrides, target_is_directory=True)
        return result

    lab.services.run.side_effect = arrive
    args = ["reset-all", "--review-sha256", preview["review_sha256"], "--confirm"]
    assert main(args) == (0 if late == "none" else 1)
    text = capsys.readouterr().out
    assert "Removed 1 installation" in text and not first.path.exists()
    assert first.backup_path.exists() and not lab.writes and not lab.restores
    assert ("Reboot and check each display" in text) == (late == "none")
    assert ("Reset incomplete" in text) == (late != "none")
    if late == "journal":
        assert f"{SECOND}  unreviewed" in text and f"Recovery record: {journal}" in text
        assert f"persist-status {SECOND}\n" in text
        assert text.count(str(journal)) == 1
        assert journal.read_bytes() == b"interrupted"
    elif late == "unsafe-directory":
        assert "Cannot verify the final inventory" in text and lab.roots.rules in text
        assert f"{SECOND}  removed" not in text
        Path(lab.roots.rules).unlink()
        new = read_installation(SECOND, lab.roots.state)
        assert "changed" in _commit(capsys, preview, code=64)["error"]
        assert new.primary[0].read_bytes() == display_variant(2) and new.primary[1].name in lab.services.enabled
        retry = _preview(capsys)
        remaining, = retry["installations"]
        assert remaining["connector"] == SECOND and remaining["installation_id"] == new.installation_id
        assert _commit(capsys, retry)["removed"] == 1
        assert first.backup_path.exists() and new.backup.exists() and not lab.services.enabled


def test_reset_cli_batch_follows_printed_approval_and_keeps_live_edid_and_backups(lab, capsys):
    service = lab.install("systemd", display_variant(2), connector=FIRST)
    trial = lab.install("udev", display_variant(3), connector=SECOND, oneshot=True)
    archives = {item.backup_path: item.backup_path.read_bytes() for item in (service, trial)}
    live = lab.active, lab.override, list(lab.writes)
    before = _files(lab)
    assert main(["reset-all", "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert "Each installation is removed separately. Backups and live EDIDs are left in place." in preview
    assert _files(lab) == before
    flags = preview.split("replace --dry-run with ", 1)[1].splitlines()[0].split()
    assert flags[::2] == ["--review-sha256", "--confirm"]
    assert main(["reset-all", *flags]) == 0
    text = capsys.readouterr().out
    assert f"{FIRST}  removed  systemd  ordinary  {service.installation_id}" in text
    assert f"{SECOND}  removed  udev  one-shot trial  {trial.installation_id}" in text
    assert "Removed 2 installation(s). Existing backups and live EDIDs were left in place." in text
    assert "Reboot and check each display." in text and "Reset incomplete" not in text
    for path, data in archives.items():
        assert f"Keep backup {path}" in preview and f"Keep backup {path}" in text and path.read_bytes() == data
    assert not persist.list_installations(state_dir=lab.roots.state) and not lab.services.enabled
    assert (lab.active, lab.override, lab.writes) == live and not lab.restores


def test_reset_never_expands_approval_to_a_new_installation_during_removal(lab, capsys):
    first = lab.install("systemd", connector=FIRST)
    preview = _preview(capsys)

    def add_owner(args, **kwargs):
        result = lab.services.dispatch(args, **kwargs)
        if args == ["systemctl", "disable", first.paths[1].name]:
            lab.services.run.side_effect = lab.services.dispatch
            lab.install("udev", connector=SECOND)
        return result

    lab.services.run.side_effect = add_owner
    result = _commit(capsys, preview, code=1)
    removed, new = result["installations"]
    assert removed["outcome"] == "removed" and new["outcome"] == "unreviewed" and new["connector"] == SECOND
    late = read_installation(SECOND, lab.roots.state)
    assert new["method"] == late.method == "udev" and new["installation_id"] == late.installation_id
    assert late.primary[0].is_file() and not lab.writes


@pytest.mark.parametrize("drift", ["kernel", "registration", "mapping"])
def test_reset_binds_detached_firmware_targets_before_any_removal(lab, capsys, drift):
    other = lab.install("systemd", display_variant(2), connector=FIRST)
    firmware = lab.install("firmware", display_variant())
    lab.connected = False
    lab.connectors.clear()
    preview = _preview(capsys)
    entry = next(row for row in preview["installations"] if row["connector"] == PORT)
    assert entry["boot_targets"] == ["Linux release 6.18.0-lab"]
    assert entry["kernel_parameter"] == persist.get_firmware_kernel_param(PORT)
    assert len(entry["plan_sha256"]) == 64
    assert main(["reset-all", "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert entry["kernel_parameter"] in text and entry["boot_targets"][0] in text
    if drift == "kernel":
        lab.image.releases = ("6.18.1-lab",)
        assert _preview(capsys)["review_sha256"] != preview["review_sha256"]
    else:
        if drift == "mapping":
            lab.loader.args.clear()
        else:
            lab.image.registered.clear()
        blocked = _preview(capsys, code=1)
        assert blocked["review_sha256"] is None and "firmware" in blocked["installations"][1]["issue"]
    assert "changed" in _commit(capsys, preview, code=64)["error"]
    assert firmware.path.exists() and other.path.exists()
    assert lab.loader.remove_calls == 0 and lab.image.regenerate_calls == 1 and not lab.writes


def test_reset_reports_failed_firmware_rebuild_and_keeps_the_original_boot_mapping(lab, capsys):
    owner = lab.install("firmware", display_variant())
    before = lab.loader.args.copy(), lab.image.images.copy(), lab.image.registered.copy()
    preview = _preview(capsys)
    lab.image.fail = OSError("image rebuild failed")
    assert main(["reset-all", "--review-sha256", preview["review_sha256"], "--confirm"]) == 1
    text = capsys.readouterr().out
    assert PORT in text and owner.installation_id in text and "image rebuild failed" in text
    assert "Reset incomplete" in text and f"persist-status {PORT}" in text
    assert (lab.loader.args, lab.image.images, lab.image.registered) == before
    assert owner.path.read_bytes() == display_variant() and owner.backup_path.exists() and not lab.writes


def test_reset_default_roots_uses_effective_firmware_dir(monkeypatch):
    monkeypatch.setattr(reset, "effective_firmware_dir", lambda _fw: "/etc/edid-wizard/firmware")
    default = reset._default_roots()
    assert default.firmware == "/etc/edid-wizard/firmware"


def test_check_removal_directory_allows_ostree_usr_local_sbin_symlink(monkeypatch):
    import os
    import stat

    from edid_wizard.persist._io import check_removal_directory

    usr_local_sbin = Path("/usr/local/sbin")
    var_usrlocal_sbin = Path("/var/usrlocal/sbin")
    usr_local = Path("/usr/local")
    var_usrlocal = Path("/var/usrlocal")
    real_resolve = Path.resolve
    real_stat = Path.stat

    def fake_resolve(self, strict=False):
        if self == usr_local_sbin:
            return var_usrlocal_sbin
        if self == usr_local:
            return var_usrlocal
        return real_resolve(self, strict=strict)

    mode_holder = {"mode": stat.S_IFDIR | 0o755, "uid": 0}

    def fake_stat(self, *, follow_symlinks=True):
        if self == usr_local_sbin:
            return os.stat_result((mode_holder["mode"], 1, 1, 1, mode_holder["uid"], 0, 0, 0, 0, 0))
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    monkeypatch.setattr(Path, "stat", fake_stat)
    check_removal_directory(usr_local_sbin)

    mode_holder["mode"] = stat.S_IFDIR | 0o775
    with pytest.raises(PersistError, match="Untrusted installation directory"):
        check_removal_directory(usr_local_sbin)

    mode_holder["mode"] = stat.S_IFDIR | 0o755
    def evil_resolve(self, strict=False):
        if self == usr_local_sbin:
            return Path("/tmp/evil/sbin")
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", evil_resolve)
    with pytest.raises(PersistError, match="Refusing a linked installation directory"):
        check_removal_directory(usr_local_sbin)
