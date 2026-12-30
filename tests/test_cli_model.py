"""Model selection, localization, review and recovery in the isolated boot lab."""

from __future__ import annotations

import json
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import pytest

from edid_wizard import _cli_model, persist, system
from edid_wizard.cli import main
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import set_display_text, set_monitor_name, set_monitor_serial
from edid_wizard.parser import parse_edid
from edid_wizard.persist import _manage, _paths, reset
from edid_wizard.persist._state import digest, read_installation
from tests.persist_lab import PORT, Lab
from tests.test_cru_interchange_parity import _cta, _edid, _nested

SECOND = "card1-DP-2"
THIRD = "card2-DP-3"


def _panel(serial=1, *, reduced=False, address="10", foreign=False, gamma=120):
    modes = "41 10" if reduced else "42 04 10"
    raw = _edid(_cta(f"{modes} 65 03 0c 00 {address} 00"), foreign=foreign)
    base = bytearray(raw[:128])
    base[12:16] = serial.to_bytes(4, "little")
    base[23] = gamma
    return checksum_block(base) + raw[128:]


@pytest.fixture
def room(tmp_path, monkeypatch):
    lab = Lab(tmp_path, monkeypatch, original=_panel())
    lab.displays = {SECOND: _panel(2, address="20"), THIRD: _panel(3, foreign=True), PORT: _panel()}
    lab.original = tmp_path / "model.bin"
    lab.candidate = tmp_path / "candidate.bin"
    lab.original.write_bytes(_panel())
    lab.candidate.write_bytes(_panel(reduced=True))
    lab.install_args = ["persist-model", str(lab.original), str(lab.candidate), "--json"]
    lab.remove_args = ["unpersist-model", str(lab.original), "--json"]
    monkeypatch.setattr(_cli_model, "Paths", lambda: lab.roots)
    monkeypatch.setattr(_paths, "Paths", partial(_paths.Paths, **vars(lab.roots)))
    for module in (system, persist):
        monkeypatch.setattr(module, "list_drm_connectors", lambda: list(lab.displays))
        monkeypatch.setattr(module, "read_edid_from_drm", lambda name: lab.displays[name])
    monkeypatch.setattr(system, "connector_connected", lambda name: name in lab.displays)
    monkeypatch.setattr(system, "override_status", lambda name: system.OverrideStatus(True, lab.displays[name], None))
    return lab


def _review(args, capsys):
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["ok"] and plan["dry_run"] and len(plan["review_sha256"]) == 64
    return plan, [*args, "--review-sha256", plan["review_sha256"], "--confirm"]


def _stage(room, port, method="systemd"):
    raw = room.displays[port]
    base = bytearray(raw[:128])
    base[23] = 130
    return _manage.install(
        port, checksum_block(base) + raw[128:], method, room.roots, confirm=True, grace=False,
        expected_original=raw, expected_previous_installation_id="",
    )


def test_model_trials_localize_serial_and_hdmi_then_remove_even_if_detached(room, capsys, monkeypatch):
    other = _stage(room, THIRD)
    other_file = room.roots.record(THIRD)
    saved = other_file.read_bytes()
    plan, approval = _review(room.install_args, capsys)
    assert plan["mode"] == "atomic group" and plan["model"] == "ACM1234"
    assert [row["connector"] for row in plan["displays"]] == [PORT, SECOND]
    expected = [_panel(reduced=True), _panel(2, address="20", reduced=True)]
    assert [row["candidate_sha256"] for row in plan["displays"]] == list(map(digest, expected))
    room.displays = dict(reversed(list(room.displays.items())))
    assert _review(room.install_args, capsys) == (plan, approval)
    assert not room.roots.record(PORT).exists() and not room.roots.record(SECOND).exists()
    assert main(approval) == 0
    applied = json.loads(capsys.readouterr().out)
    for row, wire in zip(applied["displays"], expected, strict=True):
        name = row["connector"]
        record = read_installation(name, room.roots.state)
        assert row["outcome"] == "staged" and row["installation_id"] == record.installation_id
        assert record.baseline() == room.displays[name] and record.primary[0].read_bytes() == wire
        assert record.grace and Path(row["backup_path"]).is_file()
        assert row["installation_id"] in row["verify"] and row["installation_id"] in row["confirm"]
    room.displays.clear()

    def forbid(*args, **kw):
        pytest.fail("Removal attempted to match the current connection instead of saved ownership")

    for module in (system, persist):
        monkeypatch.setattr(module, "read_edid_from_drm", forbid)
        monkeypatch.setattr(module, "list_drm_connectors", forbid)
    remove, approval = _review(room.remove_args, capsys)
    assert remove["mode"] == "atomic group" and len(remove["displays"]) == 2
    assert main(approval) == 0
    result = json.loads(capsys.readouterr().out)
    assert [row["outcome"] for row in result["displays"]] == ["removed", "removed"]
    assert all(Path(row["backup_path"]).is_file() for row in applied["displays"])
    assert not room.roots.record(PORT).exists() and not room.roots.record(SECOND).exists()
    assert other_file.read_bytes() == saved and other.backup_path.exists()
    assert not room.writes and not room.restores


def _cid_panel(serial, *, company="56 34 12", embedded=False, gamma=120):
    base = bytearray(_panel(serial, gamma=gamma)[:128])
    base[8:10] = bytes.fromhex("0d 24")  # CID delegates the company to the first CTA PIDB.
    rows = "41 10" if company is None else f"41 10 e4 21 {company}"
    return checksum_block(base) + (_nested(rows) if embedded else _cta(rows))


def test_unresolved_cid_only_blocks_preview_for_a_matching_device_id(room, capsys):
    room.displays[THIRD] = _cid_panel(3, company=None)
    plan, _ = _review(room.install_args, capsys)
    assert plan["model"] == "ACM1234" and [row["connector"] for row in plan["displays"]] == [PORT, SECOND]

    room.displays[PORT] = _cid_panel(1)
    room.original.write_bytes(room.displays[PORT])
    room.candidate.write_bytes(_cid_panel(1, gamma=125))
    assert main([*room.install_args, "--dry-run"]) == 1
    blocked = json.loads(capsys.readouterr().out)
    assert blocked["model"] == "CID1234-12-34-56" and blocked["dry_run"] and not blocked["ok"]
    assert blocked["mode"] == "none" and blocked["review_sha256"] is None
    assert [(row["connector"], row["outcome"]) for row in blocked["displays"]] == [
        (PORT, "reviewed"), (THIRD, "blocked"),
    ]
    assert "CID" in blocked["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes and not room.restores


@pytest.mark.parametrize("profile", [False, True], ids=["files", "profile"])
def test_cid_model_install_and_detached_removal_match_the_delegated_company(room, tmp_path, capsys, profile):
    room.displays = {
        PORT: _cid_panel(1), SECOND: _cid_panel(2, embedded=True), THIRD: _cid_panel(1, company="33 22 11"),
    }
    assert room.displays[PORT][:128] == room.displays[THIRD][:128]
    foreign = _stage(room, THIRD)
    saved = {p: p.read_bytes() for p in (*foreign.paths, foreign.backup_path, room.roots.record(THIRD))}
    wanted = {PORT: _cid_panel(1, gamma=125), SECOND: _cid_panel(2, embedded=True, gamma=125)}
    room.original.write_bytes(room.displays[PORT])
    room.candidate.write_bytes(wanted[PORT])
    install, remove = room.install_args, room.remove_args
    if profile:
        path = str(tmp_path / "cid.json")
        assert main(["export-model", str(room.original), str(room.candidate), "-o", path, "--confirm", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["model"] == "CID1234-12-34-56"
        install = ["persist-model", "--profile", path, "--json"]
        remove = ["unpersist-model", "--profile", path, "--json"]

    for args, outcome in ((install, "staged"), (remove, "removed")):
        if outcome == "removed":
            room.displays.clear()
        plan, approval = _review(args, capsys)
        assert plan["model"] == "CID1234-12-34-56" and plan["mode"] == "atomic group"
        assert [row["connector"] for row in plan["displays"]] == [PORT, SECOND]
        assert main(approval) == 0
        rows = json.loads(capsys.readouterr().out)["displays"]
        assert [(row["connector"], row["outcome"]) for row in rows] == [(PORT, outcome), (SECOND, outcome)]
        for port, expected in wanted.items():
            if outcome == "staged":
                owner = read_installation(port, room.roots.state)
                assert owner.baseline() == room.displays[port] and owner.primary[0].read_bytes() == expected
            else:
                assert not room.roots.record(port).exists()
        assert {p: p.read_bytes() for p in saved} == saved and foreign.paths[1].name in room.services.enabled
        assert not room.writes and not room.restores


@pytest.mark.parametrize("drift", ["new", "disconnected", "serial", "cec", "source", "selector", "method"])
def test_model_confirmation_pins_every_source_and_recipient(room, capsys, drift):
    _, approval = _review(room.install_args, capsys)
    if drift == "new":
        room.displays[THIRD] = _panel(3)
    elif drift == "disconnected":
        del room.displays[SECOND]
    elif drift == "serial":
        room.displays[SECOND] = _panel(5, address="20")
    elif drift == "cec":
        room.displays[SECOND] = _panel(2, address="30")
    elif drift == "source":
        room.candidate.write_bytes(_panel(reduced=True, gamma=125))
    elif drift == "selector":
        room.original.write_bytes(_panel(gamma=125))
    else:
        approval.extend(["--method", "udev"])
    assert main(approval) != 0
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("delegated", [False, True], ids=["pnp", "cid"])
def test_model_rejects_a_matching_live_display_over_a_foreign_backup(room, capsys, delegated):
    if delegated:
        room.displays[PORT] = _cid_panel(1)
        room.original.write_bytes(room.displays[PORT])
        room.candidate.write_bytes(_cid_panel(1, gamma=125))
        room.displays[THIRD] = _cid_panel(3, company="33 22 11")
    prior = _stage(room, THIRD)
    room.displays[THIRD] = _cid_panel(3) if delegated else _panel(3)
    assert main([*room.install_args, "--dry-run"]) == 1
    report = json.loads(capsys.readouterr().out)
    blocked = report["displays"][-1]
    assert blocked["connector"] == THIRD and "different display model" in blocked["issue"]
    assert report["mode"] == "none" and report["review_sha256"] is None
    assert read_installation(THIRD, room.roots.state).installation_id == prior.installation_id
    assert not room.roots.record(PORT).exists() and not room.roots.record(SECOND).exists()


def test_model_rejects_an_inventory_change_during_discovery(room, capsys, monkeypatch):
    ports = iter([list(room.displays), [PORT, THIRD]])
    monkeypatch.setattr(system, "list_drm_connectors", lambda: next(ports))
    assert main([*room.install_args, "--dry-run"]) == 64
    assert "changed during discovery" in json.loads(capsys.readouterr().out)["error"]
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_removal_stops_when_an_owner_arrives_during_discovery(room, capsys, monkeypatch):
    first = _stage(room, PORT)
    _, approval = _review(room.remove_args, capsys)
    review = reset.review_owner
    arrivals = []

    def concurrent_install(name, roots):
        result = review(name, roots)
        if name == PORT:
            arrivals.append(_stage(room, SECOND))
        return result

    monkeypatch.setattr(reset, "review_owner", concurrent_install)
    assert main(approval) == 64
    assert "changed during discovery" in json.loads(capsys.readouterr().out)["error"]
    for name, saved in ((PORT, first), (SECOND, arrivals[0])):
        assert read_installation(name, room.roots.state).installation_id == saved.installation_id
        assert saved.paths[1].name in room.services.enabled
    assert not room.writes and not room.restores


def test_model_does_not_adopt_an_owner_arriving_during_preflight(room, capsys, monkeypatch):
    preflight = persist.preflight_candidate
    arrivals = []

    def acquire(name, *args, **kwargs):
        if name == SECOND:
            arrivals.append(_stage(room, SECOND))
        return preflight(name, *args, **kwargs)

    monkeypatch.setattr(persist, "preflight_candidate", acquire)
    assert main([*room.install_args, "--dry-run"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["review_sha256"] and "changed during model review" in report["displays"][1]["issue"]
    assert read_installation(SECOND, room.roots.state).installation_id == arrivals[0].installation_id
    assert not room.roots.record(PORT).exists() and not room.writes


@pytest.mark.parametrize("state", ["native", "installed", "would_remove"])
def test_model_keeps_matching_targets_without_implicitly_removing_overrides(room, capsys, state):
    if state != "installed":
        room.displays[SECOND] = _panel(2, address="20", gamma=125)
    prior = _stage(room, SECOND) if state != "native" else None
    room.candidate.write_bytes(_panel(gamma=130 if state == "installed" else 125))
    if state == "would_remove":
        assert main([*room.install_args, "--dry-run"]) == 1
        report = json.loads(capsys.readouterr().out)
        assert not report["review_sha256"] and "unpersist-model" in report["displays"][1]["issue"]
        assert not room.roots.record(PORT).exists()
    else:
        plan, approval = _review(room.install_args, capsys)
        kept = plan["displays"][1]
        assert plan["mode"] == "single" and kept["action"] == "keep" and kept["outcome"] == "unchanged"
        assert main(approval) == 0
        assert read_installation(PORT, room.roots.state).grace
    if prior:
        assert read_installation(SECOND, room.roots.state).installation_id == prior.installation_id
    else:
        assert not room.roots.record(SECOND).exists()
    assert not room.writes


def test_model_review_with_only_unchanged_displays_offers_no_approval(room, capsys, monkeypatch):
    room.displays[PORT] = _panel(gamma=130)
    room.candidate.write_bytes(room.displays[PORT])
    prior, _, _ = _active_existing(room, "systemd", monkeypatch)
    saved = room.roots.record(SECOND).read_bytes()
    assert main([*room.install_args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["ok"] and plan["mode"] == "none" and plan["review_sha256"] is None
    assert [(row["connector"], row["previous_installation_id"]) for row in plan["displays"]] == [
        (PORT, None), (SECOND, prior.installation_id),
    ]
    for row in plan["displays"]:
        assert row["action"] == "keep" and row["outcome"] == "unchanged"
        assert row["active_sha256"] == row["candidate_sha256"]
    assert main([*room.install_args[:-1], "--dry-run"]) == 0
    message = capsys.readouterr().out
    assert "--confirm" not in message and "boot trial" not in message
    assert room.roots.record(SECOND).read_bytes() == saved
    assert not room.roots.record(PORT).exists() and not room.writes


def test_model_confirmation_pins_service_state_of_an_unchanged_owner(room, capsys):
    prior = _stage(room, SECOND)
    room.candidate.write_bytes(_panel(gamma=130))
    before, approval = _review(room.install_args, capsys)
    unit = prior.paths[1].name
    room.services.enabled.remove(unit)
    after, _ = _review(room.install_args, capsys)
    assert before["displays"][0] == after["displays"][0]
    kept, changed = before["displays"][1], after["displays"][1]
    assert kept["action"] == changed["action"] == "keep"
    assert kept["candidate_sha256"] == changed["candidate_sha256"]
    assert kept["owner_sha256"] != changed["owner_sha256"]
    assert before["review_sha256"] != after["review_sha256"]
    assert main(approval) == 64
    assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert read_installation(SECOND, room.roots.state).installation_id == prior.installation_id
    assert unit not in room.services.enabled and not room.roots.record(PORT).exists() and not room.writes


@pytest.mark.parametrize("method", ["systemd", "udev", "firmware"])
def test_single_model_trial_uses_existing_boot_method_and_retains_local_metadata(room, capsys, method):
    del room.displays[PORT]
    room.candidate.write_bytes(_panel(gamma=127))
    plan, approval = _review([*room.install_args, "--method", method], capsys)
    assert plan["mode"] == "single" and plan["displays"][0]["method"] == method
    assert main(approval) == 0
    record = read_installation(SECOND, room.roots.state)
    assert record.method == method and record.grace and not room.writes
    assert record.primary[0].read_bytes() == _panel(2, address="20", gamma=127)
    capsys.readouterr()
    _, removal = _review(room.remove_args, capsys)
    assert main(removal) == 0
    assert not record.record.exists() and record.backup.exists()


@pytest.mark.parametrize("port", [SECOND, THIRD])
def test_model_never_skips_a_matching_display_in_rehearsal_or_retires_its_rehearsal(room, capsys, port):
    initial, approval = _review(room.install_args, capsys)
    rehearsal = persist.install_grace_rehearsal_unit(
        port, confirm=True, state_dir=room.roots.state, service_dir=room.roots.services,
        rehearsal_marker_dir=room.roots.rehearsal,
    )
    if port == SECOND:
        assert main([*room.install_args, "--dry-run"]) == 1
        plan = json.loads(capsys.readouterr().out)
        blocked = next(row for row in plan["displays"] if row["connector"] == port)
        assert blocked["outcome"] == "blocked" and "rehearsal" in blocked["issue"]
        assert not plan["review_sha256"] and main(approval) == 64
        capsys.readouterr()
    else:
        assert _review(room.install_args, capsys)[0] == initial
    assert not room.roots.record(PORT).exists()
    _stage(room, PORT)
    room.displays.clear()
    plan, removal = _review(room.remove_args, capsys)
    assert [row["connector"] for row in plan["displays"]] == [PORT]
    assert main(removal) == 0 and not room.roots.record(PORT).exists()
    assert read_installation(port, room.roots.state).installation_id == rehearsal.installation_id
    assert rehearsal.path.exists() and not room.writes


@pytest.mark.parametrize("invalid", ["unreadable", "unknown_model", "wrong_donor", "same", "bad_baseline"])
def test_model_discovery_refuses_unavailable_or_untrusted_inputs(room, capsys, invalid):
    if invalid == "unreadable":
        room.displays[SECOND] = b"short"
    elif invalid == "unknown_model":
        room.displays = {THIRD: _panel(foreign=True)}
    elif invalid == "wrong_donor":
        room.candidate.write_bytes(_panel(foreign=True))
    elif invalid == "same":
        room.candidate = room.original
        room.install_args[2] = str(room.original)
    else:
        room.original.write_bytes(_panel()[:-1])
    assert main([*room.install_args, "--dry-run"]) != 0
    assert not json.loads(capsys.readouterr().out).get("review_sha256")
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("issue", ["checksum", "manufacturer"])
def test_model_discovery_validates_the_base_before_excluding_a_different_id(room, capsys, issue):
    _, approval = _review(room.install_args, capsys)
    raw = room.displays[SECOND]
    base = bytearray(raw[:128])
    if issue == "checksum":
        base[10] ^= 1
        room.displays[SECOND] = bytes(base) + raw[128:]
    else:
        base[8] |= 0x80
        room.displays[SECOND] = checksum_block(base) + raw[128:]
    assert main([*room.install_args, "--dry-run"]) == 1
    plan = json.loads(capsys.readouterr().out)
    assert plan["mode"] == "none" and plan["review_sha256"] is None
    assert [(row["connector"], row["outcome"]) for row in plan["displays"]] == [
        (PORT, "reviewed"), (SECOND, "blocked"),
    ]
    assert issue in plan["displays"][1]["issue"].lower()
    assert main(approval) == 64
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_auto_selects_firmware_only_for_the_port_without_debugfs(room, capsys, monkeypatch):
    # Auto selection looks up the resolver in cascade, independently of the persist facade.
    monkeypatch.setattr("edid_wizard.persist.cascade.firmware_backends", room.resolve)
    monkeypatch.setattr(persist, "probe_debugfs_writable", lambda path: "/DP-2/" not in str(path))
    plan, approval = _review(room.install_args, capsys)
    assert set(room.loader.preflights) == {persist.get_firmware_kernel_param(SECOND)}
    assert plan["mode"] == "sequential"
    assert [row["method"] for row in plan["displays"]] == ["systemd", "firmware"]
    assert plan["displays"][1]["boot_targets"] == ["Linux release 6.18.0-lab"]
    assert not Path(room.roots.state).exists() and not room.writes

    # A newly supported kernel changes only the second display's boot plan.
    (room.kernel_root / "boot/config-6.18.1-lab").write_text("CONFIG_DRM_LOAD_EDID_FIRMWARE=y\n")
    room.image.releases += ("6.18.1-lab",)
    updated, _ = _review(room.install_args, capsys)
    assert updated["displays"][0] == plan["displays"][0]
    assert updated["displays"][1]["boot_targets"] == ["Linux release 6.18.0-lab", "Linux release 6.18.1-lab"]
    assert updated["review_sha256"] != plan["review_sha256"]
    assert main(approval) == 64
    assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert not Path(room.roots.state).exists() and not room.writes
    assert not room.loader.args and not room.image.regenerate_calls


def test_model_failed_group_preflight_never_offers_a_sequential_fallback(room, capsys):
    prior = _stage(room, SECOND)
    _, approval = _review(room.install_args, capsys)
    room.services.enabled.remove(read_installation(SECOND, room.roots.state).primary[1].name)
    assert main([*room.install_args, "--dry-run"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert "Group review failed" in report["issue"] and "no longer enabled" in report["issue"]
    assert report["mode"] == "none" and report["review_sha256"] is None
    assert main([*room.install_args[:-1], "--dry-run"]) == 1
    message = capsys.readouterr().out
    assert "sequential" not in message and "run separately" not in message and "--confirm" not in message
    assert main(approval) == 64
    assert read_installation(SECOND, room.roots.state).installation_id == prior.installation_id
    assert not room.roots.record(PORT).exists() and not room.writes


@pytest.mark.parametrize("failure", ["none", "changed", "writer"])
def test_sequential_mixed_model_install_stops_and_reports_recovery(room, capsys, monkeypatch, failure):
    room.displays[THIRD] = _panel(3, address="30")
    _stage(room, PORT)
    _stage(room, SECOND, "udev")
    old = room.roots.record(SECOND).read_bytes()
    plan, approval = _review(room.install_args, capsys)
    assert plan["mode"] == "sequential"
    assert [r["method"] for r in plan["displays"]][:2] == ["systemd", "udev"]
    install = _manage.install
    writes = []

    def commit(name, *args, **options):
        writes.append(name)
        if name == SECOND and failure == "writer":
            raise OSError("Failed second publication")
        result = install(name, *args, **options)
        if name == PORT and failure == "changed":
            room.displays[SECOND] = _panel(8)
        return result

    monkeypatch.setattr(_manage, "install", commit)
    assert (main(approval) == 0) == (failure == "none")
    result = json.loads(capsys.readouterr().out)
    first, second, third = result["displays"]
    assert first["outcome"] == "staged" and first["installation_id"] in first["remove"]
    assert Path(first["backup_path"]).is_file()
    if failure == "none":
        assert second["outcome"] == third["outcome"] == "staged" and writes == [PORT, SECOND, THIRD]
        _, removal = _review(room.remove_args, capsys)
        assert main(removal) == 0
        assert not any(room.roots.record(port).exists() for port in room.displays)
    else:
        assert second["outcome"] == "failed" and second["issue"] and third["outcome"] == "not_attempted"
        assert writes == ([PORT] if failure == "changed" else [PORT, SECOND])
        assert room.roots.record(SECOND).read_bytes() == old and not room.roots.record(THIRD).exists()
    assert not room.writes


@pytest.mark.parametrize("removing", [False, True])
@pytest.mark.parametrize("drift", ["owner", "boot"])
def test_sequential_model_rechecks_the_next_owner_and_boot_targets(room, capsys, monkeypatch, removing, drift):
    room.displays[THIRD] = _panel(3, address="30")
    first = _stage(room, PORT)
    second = _stage(room, SECOND, "firmware")
    third = _stage(room, THIRD)
    if removing:
        room.displays.clear()
    args = room.remove_args if removing else room.install_args
    assert main([*args[:-1], "--dry-run"]) == 0
    message = capsys.readouterr().out
    assert "Earlier changes remain" in message
    if removing:
        assert "Removal preserves backups" in message
    plan, approval = _review(args, capsys)
    assert plan["mode"] == "sequential"
    apply_one = _cli_model._apply_one

    def after_first(item, roots):
        apply_one(item, roots)
        if item.target.name == PORT:
            if drift == "owner":
                # Replace only the file identity. The saved installation ID is unchanged.
                record = roots.record(SECOND)
                other = record.with_suffix(".tmp")
                other.write_bytes(record.read_bytes())
                other.chmod(record.stat().st_mode)
                other.replace(record)
            else:
                config = room.kernel_root / "boot/config-6.18.1-lab"
                config.write_text("CONFIG_DRM_LOAD_EDID_FIRMWARE=y\n")
                room.image.releases = ("6.18.1-lab",)

    monkeypatch.setattr(_cli_model, "_apply_one", after_first)
    assert main(approval) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["ok"] and report["review_sha256"] is None
    done, failed, skipped = report["displays"]
    assert done["outcome"] == ("removed" if removing else "staged")
    assert failed["outcome"] == "failed" and "changed before" in failed["issue"]
    assert ("boot targets" in failed["issue"]) == (drift == "boot")
    assert skipped["outcome"] == "not_attempted"
    assert room.roots.record(PORT).exists() != removing and first.backup_path.exists()
    assert read_installation(SECOND, room.roots.state).installation_id == second.installation_id
    assert read_installation(THIRD, room.roots.state).installation_id == third.installation_id
    assert room.image.regenerate_calls == 1 and not room.loader.remove_calls and not room.writes


@pytest.mark.parametrize("missing", ["udev", "firmware_mapping", "firmware_registration"])
def test_model_preflights_every_backend_before_removing_even_one_owner(room, capsys, missing):
    _stage(room, PORT)
    _stage(room, SECOND, "udev" if missing == "udev" else "firmware")
    if missing == "udev":
        room.services.failures[("udevadm", "version")] = 1
    elif missing == "firmware_mapping":
        room.loader.args.clear()
    else:
        room.image.registered.clear()
    room.displays.clear()
    assert main([*room.remove_args, "--dry-run"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert not result["review_sha256"] and result["displays"][1]["outcome"] == "blocked"
    assert room.roots.record(PORT).exists() and room.roots.record(SECOND).exists() and not room.writes


@pytest.mark.parametrize("other", [False, True])
def test_empty_model_removal_is_idempotent_and_rejects_stale_approval(room, capsys, other):
    removed = _stage(room, PORT)
    foreign = _stage(room, THIRD) if other else None
    room.displays.clear()
    _, approval = _review(room.remove_args, capsys)
    assert main(approval) == 0
    capsys.readouterr()
    assert not room.roots.record(PORT).exists()
    archive = removed.backup_path.read_bytes()
    enabled = room.services.enabled.copy()
    room.services.run.reset_mock()

    assert main([*room.remove_args, "--dry-run"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["dry_run"] and result["ok"] and result["model"] == "ACM1234"
    assert result["mode"] == "none" and result["displays"] == []
    assert not result["issue"] and result["review_sha256"] is None
    assert main(["unpersist-model", str(room.original), "--dry-run"]) == 0
    message = capsys.readouterr().out
    assert "No saved installations for ACM1234. Nothing to remove." in message and "--confirm" not in message
    assert main(approval) == 64
    assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert main([*room.install_args, "--dry-run"]) == 1
    missing = json.loads(capsys.readouterr().out)
    assert "No matching connected displays" in missing["issue"] and not missing["review_sha256"]
    assert room.services.enabled == enabled and removed.backup_path.read_bytes() == archive
    assert all(call.args[0][1] == "is-enabled" for call in room.services.run.call_args_list)
    if foreign:
        assert read_installation(THIRD, room.roots.state).installation_id == foreign.installation_id
    assert not room.writes and not room.restores


def _panel_with_slots(serial=1, address="10", middle="13", last="1f", *, reduced=False):
    panel = _panel(serial, reduced=reduced, address=address)
    base = bytearray(panel[:128])
    base[126] = 3
    return checksum_block(base) + panel[128:] + _cta(f"41 {middle}") + _cta(f"41 {last}")


def test_model_defaults_keep_each_panels_original_slots_and_transfer_explicit_changes(room, capsys):
    room.original.write_bytes(_panel_with_slots())
    room.candidate.write_bytes(_panel_with_slots(reduced=True))
    local = {PORT: (2, "20", "03", "12"), SECOND: (3, "30", "02", "11")}
    room.displays = {port: _panel_with_slots(*params) for port, params in local.items()}
    flags = ["--default-extension", "3", "--default-extension", "2"]
    args = [*room.install_args, *flags]
    assert main([*room.install_args[:-1], *flags, "--dry-run"]) == 0
    assert "own original extension blocks 2, 3" in capsys.readouterr().out
    plan, approval = _review(args, capsys)
    assert plan["mode"] == "atomic group" and plan["default_extensions"] == [2, 3]
    expected = {port: _panel_with_slots(*params, reduced=True) for port, params in local.items()}
    for item in plan["displays"]:
        port = item["connector"]
        assert item["candidate_sha256"] == digest(expected[port])
        assert item["original_sha256"] == digest(room.displays[port])
    assert main(approval) == 0
    for port, wire in expected.items():
        record = read_installation(port, room.roots.state)
        assert record.baseline() == room.displays[port] and record.primary[0].read_bytes() == wire
        assert wire[256:] == room.displays[port][256:] != room.original.read_bytes()[256:]
        assert wire[128:256] != room.displays[port][128:256] and record.grace
    assert not room.writes and not room.restores


def test_model_default_approval_pins_selections_even_for_identical_bytes(room, capsys):
    room.original.write_bytes(_panel_with_slots())
    room.candidate.write_bytes(_panel_with_slots(reduced=True))
    room.displays = {PORT: _panel_with_slots(), SECOND: _panel_with_slots(2, "20")}
    first, _ = _review([*room.install_args, "--default-extension", "2"], capsys)
    for other in ([], ["--default-extension", "3"]):
        plan, _ = _review([*room.install_args, *other], capsys)
        assert plan["displays"] == first["displays"] and plan["review_sha256"] != first["review_sha256"]
        assert main([*room.install_args, *other, "--review-sha256", first["review_sha256"], "--confirm"]) == 64
        assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("invalid", ["changed", "missing", "duplicate", "partial", "zero", "text"])
def test_model_default_requests_need_complete_sources_and_unchanged_matching_slots(room, capsys, invalid):
    room.original.write_bytes(_panel_with_slots())
    candidate = _panel_with_slots(reduced=True)
    room.candidate.write_bytes(candidate[:256] if invalid == "partial" else candidate)
    room.displays = {PORT: _panel_with_slots(), SECOND: _panel_with_slots(2, "20")}
    if invalid == "missing":
        room.displays[SECOND] = _panel(2, address="20")
    index = {"changed": "1", "zero": "0", "text": "2.0"}.get(invalid, "2")
    flags = ["--default-extension", index] * (2 if invalid == "duplicate" else 1)
    assert main([*room.install_args, *flags, "--dry-run"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert not result.get("review_sha256")
    if invalid == "missing":
        assert [row["outcome"] for row in result["displays"]] == ["reviewed", "blocked"]
        assert "Missing extension 2" in result["displays"][1]["issue"]
    else:
        assert result["error"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("reference", ["donor", "receiver"])
def test_model_default_slots_cannot_redirect_either_displays_video_map(room, capsys, reference):
    order, reversed_order = _cta("42 04 10"), _cta("42 10 04")
    link = _cta("e2 0f 01")
    if reference == "receiver":
        # A local block 2 map must not follow the donor's new first VIC.
        source, proposed = _edid(order, _cta("41 13")), _edid(reversed_order, _cta("41 13"))
        other, position = _edid(order, link), "2"
    else:
        # An incoming block 2 map must not attach to a different local first VIC.
        source, proposed = _edid(order, _cta("e2 0f 01 41 13")), _edid(order, link)
        other, position = _edid(reversed_order, link), "1"
    room.original.write_bytes(source)
    room.candidate.write_bytes(proposed)
    room.displays = {PORT: source, SECOND: other}
    assert main([*room.install_args, "--default-extension", position, "--dry-run"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["review_sha256"]
    assert [row["outcome"] for row in result["displays"]] == ["reviewed", "blocked"]
    assert "redirect" in result["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("damage", ["selector", "manufacturer", "record", "archive"])
def test_model_removal_never_infers_an_empty_set_from_damaged_evidence(room, capsys, damage):
    other = _stage(room, THIRD)
    room.displays.clear()
    if damage == "selector":
        room.original.write_bytes(_panel()[:-1])
    elif damage == "manufacturer":
        base = bytearray(_panel()[:128])
        base[8] |= 0x80
        room.original.write_bytes(checksum_block(base) + _panel()[128:])
    elif damage == "record":
        room.roots.record(THIRD).write_bytes(b"{}")
    else:
        other.backup_path.write_bytes(b"{}")
    assert main([*room.remove_args, "--dry-run"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert not result.get("review_sha256")
    if damage in ("record", "archive"):
        assert not result["ok"] and result["displays"][0]["outcome"] == "blocked"
    else:
        assert result["error"]
    assert room.roots.record(THIRD).exists() and other.path.exists() and not room.writes


def test_changed_owner_blocks_model_removal_before_any_member_is_retired(room, capsys):
    _stage(room, PORT)
    _stage(room, SECOND, "udev")
    _, approval = _review(room.remove_args, capsys)
    record = room.roots.record(SECOND)
    other = record.with_suffix(".tmp")
    other.write_bytes(record.read_bytes())
    other.chmod(record.stat().st_mode)
    other.replace(record)
    assert main(approval) != 0
    assert record.exists() and room.roots.record(PORT).exists() and not room.writes


@pytest.mark.parametrize("predecessor", [False, True])
@pytest.mark.parametrize("change", ["missing", "replaced"])
def test_group_model_removal_pins_each_reviewed_backup_under_lock(room, capsys, monkeypatch, predecessor, change):
    first = _stage(room, PORT)
    second = _stage(room, SECOND)
    if predecessor:
        _, install = _review(room.install_args, capsys)
        assert main(install) == 0
        capsys.readouterr()
    room.displays.clear()
    plan, approval = _review(room.remove_args, capsys)
    assert plan["mode"] == "atomic group"
    records = {name: room.roots.record(name).read_bytes() for name in (PORT, SECOND)}
    enabled = room.services.enabled.copy()
    room.services.run.reset_mock()
    locked = _manage._group_locks
    archive = first.backup_path
    changed = False

    def change_during_query(args, **kwargs):
        nonlocal changed
        result = room.services.dispatch(args, **kwargs)
        if not changed and args == ["systemctl", "is-enabled", second.paths[1].name]:
            changed = True
            if change == "missing":
                archive.unlink()
            else:
                copy = archive.with_suffix(".copy")
                copy.write_bytes(archive.read_bytes())
                copy.chmod(archive.stat().st_mode)
                copy.replace(archive)
        return result

    @contextmanager
    def during_commit(names, roots):
        with locked(names, roots):
            room.services.run.side_effect = change_during_query
            yield

    monkeypatch.setattr(_manage, "_group_locks", during_commit)
    assert main(approval) == 1
    failed = json.loads(capsys.readouterr().out)
    assert changed and all(row["outcome"] == "failed" for row in failed["displays"])
    assert all(room.roots.record(name).read_bytes() == owner for name, owner in records.items())
    assert room.services.enabled == enabled and not room.roots.journal("group").exists()
    assert all(call.args[0][1] == "is-enabled" for call in room.services.run.call_args_list)
    assert not room.writes and not room.restores


@pytest.mark.parametrize("arrival", ["query", "disable", "reload"])
@pytest.mark.parametrize("extra", ["writer", "marker", "journal"])
def test_group_model_removal_preserves_unreviewed_writers_and_trial_evidence(
    room, capsys, monkeypatch, arrival, extra,
):
    first = _stage(room, PORT)
    second = _stage(room, SECOND)
    room.displays.clear()
    _, approval = _review(room.remove_args, capsys)
    roots = room.roots
    retained = [*first.paths, *second.paths, first.backup_path, second.backup_path,
                roots.record(PORT), roots.record(SECOND)]
    before = {p: p.read_bytes() for p in retained}
    enabled = room.services.enabled.copy()
    unreviewed = {
        "writer": roots.primary(PORT, "udev")[1],
        "marker": roots.grace_files(PORT)[0],
        "journal": roots.journal(PORT),
    }[extra]
    unreviewed.parent.mkdir(exist_ok=True)
    trigger = {
        "query": ["systemctl", "is-enabled", second.paths[1].name],
        "disable": ["systemctl", "disable", second.paths[1].name],
        "reload": ["systemctl", "daemon-reload"],
    }[arrival]
    locked = _manage._group_locks

    def introduce_file(args, **kwargs):
        result = room.services.dispatch(args, **kwargs)
        if args == trigger:
            assert roots.journal("group").exists() == (arrival != "query")
            unreviewed.write_bytes(b"unexpected")
            room.services.run.side_effect = room.services.dispatch
        return result

    @contextmanager
    def during_commit(names, locations):
        with locked(names, locations):
            room.services.run.side_effect = introduce_file
            yield

    monkeypatch.setattr(_manage, "_group_locks", during_commit)
    room.services.run.reset_mock()
    assert main(approval) == 1
    failed = json.loads(capsys.readouterr().out)
    assert failed["mode"] == "atomic group" and failed["review_sha256"] is None
    assert all(row["outcome"] == "failed" and str(unreviewed) in row["issue"] for row in failed["displays"])
    assert unreviewed.read_bytes() == b"unexpected"
    assert {p: p.read_bytes() for p in retained} == before
    assert room.services.enabled == enabled and not roots.journal("group").exists()
    if arrival == "query":
        assert all(call.args[0][1] == "is-enabled" for call in room.services.run.call_args_list)
    assert not room.writes and not room.restores


def _active_existing(room, method, monkeypatch):
    previous = _stage(room, SECOND, method)
    active = previous.path.read_bytes()
    room.displays[SECOND] = active
    slots = {}
    parameter = room.kernel_root / "sys/module/drm/parameters/edid_firmware"
    if method == "firmware":
        parameter.parent.mkdir(parents=True, exist_ok=True)
        parameter.write_text(persist.get_firmware_kernel_param(SECOND).partition("=")[2] + "\n")
    else:
        slots[SECOND] = active

    def status(name):
        return system.OverrideStatus(True, room.displays[name], slots.get(name))

    monkeypatch.setattr(system, "override_status", status)
    return previous, slots, parameter


@pytest.mark.parametrize(("method", "group"), [
    ("systemd", True), ("systemd", False), ("udev", False), ("firmware", False),
])
def test_model_replaces_only_the_verified_active_owner_from_its_hardware_original(
    room, capsys, monkeypatch, method, group,
):
    if not group:
        del room.displays[PORT]
    original = room.displays[SECOND]
    prior, _, _ = _active_existing(room, method, monkeypatch)
    active = room.displays[SECOND]
    expected = _panel(2, reduced=True, address="20")
    plan, approval = _review(room.install_args, capsys)
    assert plan["mode"] == ("atomic group" if group else "single")
    row = plan["displays"][-1]
    assert row["connector"] == SECOND and row["action"] == "replace" and row["method"] == method
    assert row["previous_installation_id"] == prior.installation_id
    assert row["original_sha256"] == digest(original) != row["active_sha256"] == digest(active)
    assert row["candidate_sha256"] == digest(expected)
    assert main(approval) == 0
    owner = read_installation(SECOND, room.roots.state)
    assert owner.installation_id != prior.installation_id and owner.grace
    assert owner.baseline() == original and owner.primary[0].read_bytes() == expected
    assert owner.recovery_generation()[1].installation_id == prior.installation_id
    assert room.displays[SECOND] == active and not room.writes
    if group:
        assert read_installation(PORT, room.roots.state).grace


@pytest.mark.parametrize("drift", ["missing_slot", "different_slot", "foreign", "native", "mapping", "missing_mapping"])
def test_model_confirmation_requires_the_same_active_installation_and_readback(room, capsys, monkeypatch, drift):
    method = "firmware" if "mapping" in drift else "systemd"
    prior, slots, parameter = _active_existing(room, method, monkeypatch)
    _, approval = _review(room.install_args, capsys)
    if drift == "missing_slot":
        slots.clear()
    elif drift == "different_slot":
        slots[SECOND] = _panel(2, address="20", gamma=135)
    elif drift == "foreign":
        slots[SECOND] = room.displays[SECOND] = _panel(3, address="20", gamma=130)
    elif drift == "native":
        # Native bytes can pass a fresh preview but cannot reuse the active owner's review.
        slots.clear()
        room.displays[SECOND] = _panel(2, address="20")
        assert _review(room.install_args, capsys)[1] != approval
    elif drift == "mapping":
        parameter.write_text("DP-2:foreign\n")
    else:
        parameter.unlink()
    assert main(approval) != 0
    assert read_installation(SECOND, room.roots.state).installation_id == prior.installation_id
    assert not room.roots.record(PORT).exists() and not room.writes


@pytest.mark.parametrize("loss", ["lock", "regenerate"])
def test_model_active_firmware_mapping_must_survive_replacement(room, capsys, monkeypatch, loss):
    del room.displays[PORT]
    prior, _, parameter = _active_existing(room, "firmware", monkeypatch)
    _, approval = _review(room.install_args, capsys)
    saved = {p: p.read_bytes() for p in (room.roots.record(SECOND), prior.path, prior.backup_path)}
    images = room.image.images.copy()

    # The cached DRM property still reports the old override after the live mapping disappears.
    if loss == "lock":
        transaction = room.image.transaction

        @contextmanager
        def lose_at_lock(path):
            # Kernel support has been checked. Lose the mapping as the image lock is acquired.
            with transaction(path):
                parameter.unlink()
                yield

        monkeypatch.setattr(room.image, "transaction", lose_at_lock)
    else:
        regenerate = room.image.regenerate

        def lose_after_rebuild():
            regenerate()
            parameter.unlink()

        monkeypatch.setattr(room.image, "regenerate", lose_after_rebuild)

    assert main(approval) == 1
    report = json.loads(capsys.readouterr().out)
    failed, = report["displays"]
    assert not report["ok"] and report["review_sha256"] is None
    assert failed["connector"] == SECOND and failed["outcome"] == "failed"
    assert "firmware parameter" in failed["issue"] or "running DRM" in failed["issue"]
    assert not parameter.exists() and room.image.regenerate_calls == (1 if loss == "lock" else 2)
    assert {p: p.read_bytes() for p in saved} == saved and room.image.images == images
    assert not room.roots.journal(SECOND).exists() and not room.writes and not room.restores


def test_model_selector_cannot_authorize_an_install_over_a_masked_or_detached_display(room, capsys):
    _stage(room, SECOND)
    for masked in (True, False):
        if masked:
            room.displays[SECOND] = _panel(2, address="20", gamma=130)
        else:
            del room.displays[SECOND]
        assert main([*room.install_args, "--dry-run"]) != 0
        plan = json.loads(capsys.readouterr().out)
        assert not plan["review_sha256"] and plan["displays"][1]["outcome"] == "blocked"
        assert not room.roots.record(PORT).exists()


@pytest.mark.parametrize(("gamma", "change_modes"), [(120, False), (125, False), (120, True)])
def test_model_rename_changes_only_requested_fields_on_each_receiver(room, capsys, gamma, change_modes):
    def rename(raw):
        return set_monitor_name(parse_edid(raw), "Studio panel").raw

    # A name edit must not restore the other panel's intentionally omitted VIC.
    room.displays[SECOND] = _panel(2, address="20", reduced=not change_modes)
    proposed = rename(_panel(gamma=gamma, reduced=change_modes))
    room.candidate.write_bytes(proposed)
    local = rename(_panel(2, address="20", reduced=True, gamma=gamma))
    plan, approval = _review(room.install_args, capsys)
    assert [item["candidate_sha256"] for item in plan["displays"]] == [digest(proposed), digest(local)]
    assert main(approval) == 0
    for port, wanted in ((PORT, proposed), (SECOND, local)):
        record = read_installation(port, room.roots.state)
        assert record.primary[0].read_bytes() == wanted
        assert record.baseline() == room.displays[port]
    assert not room.writes


@pytest.mark.parametrize("create", [False, True])
def test_model_text_inclusion_keeps_the_receivers_timing_set(room, capsys, create):
    def text(raw):
        return set_display_text(parse_edid(raw), "Meeting room", create=True).raw

    local = _panel(2, address="20", reduced=True)
    room.displays[PORT] = _panel() if create else text(_panel())
    room.displays[SECOND] = local if create else text(local)
    room.original.write_bytes(room.displays[PORT])
    room.candidate.write_bytes(text(_panel()) if create else _panel())
    plan, _ = _review(room.install_args, capsys)
    assert plan["displays"][1]["candidate_sha256"] == digest(text(local) if create else local)


@pytest.mark.parametrize("keep_second", [False, True])
def test_model_frees_removed_text_for_a_second_timing_during_cta_copy(room, capsys, keep_second):
    def with_text(raw):
        return set_display_text(parse_edid(raw), "Meeting room", create=True).raw

    def edited(raw):
        # Move VIC 4 from the first CTA to the base, keeping both name and serial.
        timing = bytes.fromhex("01 1D 00 72 51 D0 1E 20 6E 28 55 00 80 68 21 00 00 1E")
        return checksum_block(raw[:72] + timing + raw[72:108] + raw[126:128]) + raw[128:]

    middle = "03" if keep_second else "13"
    room.displays[PORT] = with_text(_panel_with_slots())
    room.displays[SECOND] = with_text(_panel_with_slots(2, middle=middle))
    room.original.write_bytes(room.displays[PORT])
    source = edited(_panel_with_slots(reduced=True))
    room.candidate.write_bytes(source)
    expected = edited(_panel_with_slots(2, middle=middle, reduced=True))
    flags = ["--default-extension", "2"] if keep_second else []
    plan, approval = _review([*room.install_args, *flags], capsys)
    assert [row["candidate_sha256"] for row in plan["displays"]] == [digest(source), digest(expected)]
    assert main(approval) == 0
    owner = read_installation(SECOND, room.roots.state)
    assert owner.primary[0].read_bytes() == expected and owner.baseline() == room.displays[SECOND]
    assert not room.writes


@pytest.mark.parametrize(("field", "value", "issue"), [
    (19, 3, "revision or input type"), (20, 0, "revision or input type"),
    (16, 5, "receiver-specific base fields"), (21, 65, "receiver-specific base fields"),
])
def test_model_rejects_incompatible_revisions_and_local_base_edits(room, capsys, field, value, issue):
    peer_change = field in (19, 20)
    data = room.displays[SECOND] if peer_change else room.candidate.read_bytes()
    if field == 20:
        data = _edid()  # An analog input has no HDMI extension.
    base = bytearray(data[:128])
    base[field] = value
    changed = checksum_block(base) + data[128:]
    if peer_change:
        room.displays[SECOND] = changed
    else:
        room.candidate.write_bytes(changed)
    assert main([*room.install_args, "--dry-run"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert [row["outcome"] for row in report["displays"]] == ["reviewed", "blocked"]
    assert issue in report["displays"][1]["issue"] and report["review_sha256"] is None
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_never_assigns_a_text_serial_to_another_receiver(room, capsys):
    room.candidate.write_bytes(set_monitor_serial(parse_edid(_panel(gamma=125)), "Unit 42").raw)
    assert main([*room.install_args, "--dry-run"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert not report["review_sha256"] and "0xFF" in report["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_rejects_conflicting_name_before_staging_other_changes(room, capsys):
    room.candidate.write_bytes(set_monitor_name(parse_edid(_panel(gamma=125)), "Studio panel").raw)
    room.displays[SECOND] = set_monitor_name(parse_edid(room.displays[SECOND]), "Local label").raw
    assert main([*room.install_args, "--dry-run"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert not report["review_sha256"] and "monitor name" in report["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("peer_use", [2, 3])
def test_model_rejects_displayid_use_edit_that_would_only_replace_peer_modes(room, capsys, peer_use):
    room.displays[PORT] = _edid(_nested("41 10", use=2))
    room.displays[SECOND] = _edid(_nested("42 04 10", use=peer_use))
    room.original.write_bytes(room.displays[PORT])
    room.candidate.write_bytes(_edid(_nested("41 10", use=3)))
    assert main([*room.install_args, "--dry-run"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert not report["review_sha256"] and "extension fields" in report["displays"][1]["issue"]
    assert report["displays"][0]["candidate_sha256"] == digest(room.candidate.read_bytes())
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_rechecks_copied_cta_capabilities_on_each_receiver(room, capsys):
    # Both source files declare YCbCr 4:4:4 and 4:2:2. The second panel never advertised them.
    def color(raw):
        extension = bytearray(raw[128:])
        extension[3] |= 0x30
        return raw[:128] + checksum_block(extension)

    room.displays[PORT] = color(_panel())
    room.original.write_bytes(room.displays[PORT])
    room.candidate.write_bytes(color(_panel(reduced=True)))
    assert main([*room.install_args, "--dry-run"]) != 0
    report = json.loads(capsys.readouterr().out)
    assert not report["review_sha256"]
    assert [item["outcome"] for item in report["displays"]] == ["reviewed", "blocked"]
    assert "CTA audio or color formats" in report["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_blocks_conflicting_calibration_before_changing_compatible_receivers(room, capsys):
    room.candidate.write_bytes(_panel(gamma=125))
    room.displays[SECOND] = _panel(2, address="20", gamma=130)
    assert main([*room.install_args, "--dry-run"]) != 0
    result = json.loads(capsys.readouterr().out)
    assert not result["review_sha256"]
    assert [item["outcome"] for item in result["displays"]] == ["reviewed", "blocked"]
    assert "calibration" in result["displays"][1]["issue"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("command", ["reset-all", "unpersist-model"])
def test_bulk_removal_rechecks_firmware_selection_inside_the_locked_transaction(
    room, capsys, monkeypatch, command,
):
    monkeypatch.setattr(reset, "Paths", lambda: room.roots)
    prior = _stage(room, SECOND, "firmware")
    room.displays.clear()
    args = room.remove_args if command == "unpersist-model" else ["reset-all", "--json"]
    plan, approval = _review(args, capsys)
    rows = "displays" if command == "unpersist-model" else "installations"
    assert plan[rows][0]["kernel_parameter"] == persist.get_firmware_kernel_param(SECOND)
    transaction = room.image.transaction

    @contextmanager
    def changed_selection(path):
        with transaction(path):
            room.image.releases = ("6.18.2-lab",)
            yield

    monkeypatch.setattr(room.image, "transaction", changed_selection)
    assert main(approval) == 1
    result = json.loads(capsys.readouterr().out)
    failed, = result[rows]
    assert failed["outcome"] == "failed" and "boot targets changed" in failed["issue"]
    assert not room.roots.journal(SECOND).exists()
    assert room.loader.remove_calls == 0 and room.image.regenerate_calls == 1
    assert read_installation(SECOND, room.roots.state).installation_id == prior.installation_id
    assert prior.path.exists() and prior.backup_path.exists() and not room.writes


def test_model_removal_digest_pins_detached_firmware_boot_targets(room, capsys):
    _stage(room, PORT)
    _stage(room, SECOND, "firmware")
    room.displays.clear()
    plan, approval = _review(room.remove_args, capsys)
    assert plan["mode"] == "sequential"
    assert plan["displays"][1]["boot_targets"] == ["Linux release 6.18.0-lab"]
    room.image.releases = ("6.18.1-lab",)
    assert main(approval) != 0
    assert room.roots.record(PORT).exists() and room.roots.record(SECOND).exists()
    assert room.loader.remove_calls == 0 and not room.writes


def test_model_actions_require_explicit_preview_and_digest_before_discovery(room, monkeypatch):
    def forbid(*args, **kw):
        pytest.fail("Missing approval must fail before accessing displays")

    monkeypatch.setattr(system, "list_drm_connectors", forbid)
    monkeypatch.setattr(_cli_model.reset, "_inventory", forbid)
    for args in (room.install_args, room.remove_args):
        for flags in ([], ["--confirm"], ["--review-sha256", "a" * 64], ["--confirm", "--dry-run"]):
            assert main([*args, *flags]) == 64


def test_default_roots_uses_effective_firmware_dir(monkeypatch, tmp_path):
    ostree_fw = str(tmp_path / "etc" / "edid-wizard" / "firmware")
    monkeypatch.setattr(_cli_model, "Paths", _paths.Paths)
    monkeypatch.setattr(_cli_model, "effective_firmware_dir", lambda path: ostree_fw)
    roots = _cli_model._default_roots()
    assert roots.firmware == ostree_fw
