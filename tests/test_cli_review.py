"""CLI dry-run bindings on isolated DRM endpoints and boot installation models."""

import json
import os
import re
import sys
from dataclasses import replace
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from edid_wizard import _cli_linux, _cli_persist, persist, system
from edid_wizard.backup import list_backups
from edid_wizard.cli import build_parser, main
from edid_wizard.interchange import export_edid, load_edid
from tests import test_cli_persist, test_driver_capacity, test_group_trial
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.test_direct_transactions import DP, HDMI, _change

lab = test_cli_persist.lab
live = test_group_trial.live
drivers = test_driver_capacity.drivers
sizes = test_driver_capacity.sizes
edits = test_group_trial.edits
command = test_group_trial.command


def review_output(args, capsys):
    assert main([*args, "--dry-run"]) == 0
    output = capsys.readouterr().out
    key, = re.findall(r"--review-sha256 ([0-9a-f]{64}) --confirm$", output, re.M)
    return output, ["--review-sha256", key, "--confirm"]


def approval(args, capsys):
    return review_output(args, capsys)[1]


def test_diff_names_byte_offsets_when_only_monitor_name_padding_moves(lg_g4_raw, tmp_path, capsys):
    before, after = tmp_path / "before.bin", tmp_path / "after.bin"
    before.write_bytes(lg_g4_raw)
    # Moving a space before the line feed preserves both the displayed name and the checksum.
    after.write_bytes(lg_g4_raw.replace(b"LG TV SSCR2\n ", b"LG TV SSCR2 \n", 1))
    args = ["diff", str(before), str(after)]
    assert main(args) == 0
    assert capsys.readouterr().out.splitlines() == ["base.bytes[124]: 10 -> 32", "base.bytes[125]: 32 -> 10"]
    assert main([*args, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["identical"] and result["total_byte_changes"] == 2
    assert [row["field"] for row in result["field_diffs"]] == ["base.bytes[124]", "base.bytes[125]"]


@pytest.mark.parametrize("verb", ["write", "write-group", "persist", "restore-override"])
def test_review_needs_one_digest_and_explicit_confirmation_before_access(verb, monkeypatch):
    args = [verb, PORT, "missing"] if verb != "write-group" else [verb, "--display", PORT, "absent", "missing"]
    if verb == "restore-override":
        args = [verb, "missing"]
        monkeypatch.setattr(system, "load_override_snapshot", test_cli_persist.forbid)
    for module in (_cli_linux, _cli_persist):
        monkeypatch.setattr(module, "load_edid", test_cli_persist.forbid)
    monkeypatch.setattr(system, "require_root", test_cli_persist.forbid)
    key = ["--review-sha256", "a" * 64]
    for suffix in ([], ["--dry-run"], ["--dry-run", "--confirm"]):
        assert main([*args, *key, *suffix]) == 64
    for malformed in ("", "A" * 64, "a" * 63, "f" * 65, "x" * 64):
        assert main([*args, "--review-sha256", malformed, "--confirm"]) == 64
    with pytest.raises(SystemExit) as error:
        build_parser().parse_args([*args, *key, *key, "--confirm"])
    assert error.value.code == 2
    if verb == "persist":
        assert main([*args, "--grace", "--rehearse", *key, "--confirm"]) == 64


@pytest.fixture
def recovery(live, monkeypatch):
    for name in ("review_restore_override", "restore_override"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **live.device.options))
    return live


@pytest.mark.parametrize("activate", [True, False])
@pytest.mark.parametrize("has_prior", [True, False])
def test_restore_review_distinguishes_slot_and_property(recovery, activate, has_prior, monkeypatch, capsys):
    device = recovery.device
    if has_prior:
        device.node().write_bytes(device.previous)
    saved = device.apply(activate=activate).backup_path
    metadata = saved.with_suffix(".override.json")
    files = {path: path.read_bytes() for path in device.backup.iterdir()}
    args = ["restore-override", str(saved)]
    with monkeypatch.context() as read_only:
        opened = os.open

        def checked_open(path, flags, *positional, **options):
            assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
            return opened(path, flags, *positional, **options)

        read_only.setattr(os, "open", checked_open)
        read_only.setattr(system, "require_root", test_cli_persist.forbid)
        output, key = review_output(args, capsys)
        assert main([*args, "--dry-run", "--json"]) == 0
        plan = json.loads(capsys.readouterr().out)
    assert repr(str(saved)) in output and repr(str(metadata)) in output and DP in output
    assert "No writes or mode scans" in output and ("Live undo" in output) == activate
    assert plan["dry_run"] and plan["connector"] == DP and plan["connected"]
    assert plan["backup_path"] == str(saved) and plan["metadata_path"] == str(metadata)
    assert plan["metadata_sha256"] == sha256(files[metadata]).hexdigest()
    assert plan["original_sha256"] == sha256(device.original).hexdigest()
    assert plan["edid_sha256"] == sha256(recovery.active.read_bytes()).hexdigest()
    assert plan["override_sha256"] == plan["applied_override_sha256"] == sha256(device.candidate).hexdigest()
    assert plan["previous_override_sha256"] == (sha256(device.previous).hexdigest() if has_prior else None)
    assert plan["override_state"] == ("active" if activate else "staged")
    assert plan["verify_original"] is plan["active"] is activate
    assert key[1] == plan["review_sha256"] and not plan["slot_matches_target"]
    assert device.candidate.hex() not in output + json.dumps(plan)
    assert files == {path: path.read_bytes() for path in device.backup.iterdir()}
    assert device.commands == [device.candidate] and recovery.notices == ([DP] if activate else [])
    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["restored"] and result["original_verified"] is activate
    assert device.node().read_bytes() == (device.previous if has_prior else b"")
    assert recovery.active.read_bytes() == device.original


def test_restore_review_distinguishes_underlying_edid_from_active_override(recovery, capsys):
    device = recovery.device
    device.node().write_bytes(device.previous)
    recovery.active.write_bytes(device.previous)
    saved = device.apply(activate=True, expected_override=device.previous, expected_baseline=device.original)
    args = ["restore-override", str(saved.backup_path)]
    output, key = review_output(args, capsys)
    baseline, prior = sha256(device.original).hexdigest(), sha256(device.previous).hexdigest()
    assert f"Saved underlying EDID SHA-256: {baseline}" in output
    assert f"Saved DRM property SHA-256: {prior}" in output
    assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["baseline_sha256"] == baseline
    assert plan["original_sha256"] == plan["previous_override_sha256"] == prior
    assert main([*args, *key]) == 0
    assert recovery.active.read_bytes() == device.node().read_bytes() == device.previous


def test_restore_review_can_clear_unverified_override_after_driver_change(recovery, drivers, sizes, capsys):
    device = recovery.device
    drivers["card0"] = "nouveau"
    device.candidate = sizes[1]
    saved = device.apply()
    args = ["restore-override", str(saved.backup_path)]
    drivers["card0"] = "nvidia"
    output, key = review_output(args, capsys)
    assert "Current override slot: unverified" in output and "Restore an empty override slot" in output
    assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["override_state"] == "unverified" and not plan["active"]
    assert re.search(test_driver_capacity.LIMIT_ERROR["nvidia"], plan["activation_issue"])
    assert device.commands == [device.candidate]
    assert main([*args, *key]) == 0
    assert device.commands == [device.candidate, b"reset"] and not recovery.notices
    assert not device.node().read_bytes() and recovery.active.read_bytes() == device.original


@pytest.mark.parametrize("activate", [False, True], ids=["staged", "live"])
def test_restore_review_preserves_a_slot_claimed_during_final_driver_lookup(
    recovery, drivers, sizes, monkeypatch, capsys, activate,
):
    drivers["card0"] = "i915"
    device = recovery.device
    device.node().write_bytes(sizes[1])
    saved = device.apply(activate=activate)
    args = ["restore-override", str(saved.backup_path)]
    key = approval(args, capsys)
    foreign = _change(device.original, step=3)
    readlink = Path.readlink
    check_display = system._check_restore_display
    restore = system.restore_override

    def claim(path):
        if path == device.drm / "card0/device/driver":
            assert device.node().read_bytes() == (b"" if activate else device.candidate)
            device.node().write_bytes(foreign)
        return readlink(path)

    def checked(snapshot, actual):
        check_display(snapshot, actual)
        # Arm only after validating the previous payload under the write lock.
        monkeypatch.setattr(Path, "readlink", claim)

    def reviewed(snapshot, **options):
        monkeypatch.setattr(system, "_check_restore_display", checked)
        return restore(snapshot, **options)

    monkeypatch.setattr(system, "restore_override", reviewed)
    assert main([*args, *key, "--json"]) == 1
    assert "newer override" in json.loads(capsys.readouterr().out)["error"]
    assert device.commands == ([device.candidate, b"reset"] if activate else [device.candidate])
    assert device.node().read_bytes() == foreign and recovery.active.read_bytes() == device.original
    assert recovery.notices == ([DP, DP] if activate else [])
    assert system.load_override_snapshot(saved.backup_path) == saved


def test_live_restore_review_with_matching_slot_keeps_mode_scan(recovery, capsys):
    device = recovery.device
    device.node().write_bytes(device.previous)
    recovery.active.write_bytes(device.previous)
    saved = device.apply().backup_path
    recovery.active.write_bytes(device.candidate)
    args = ["restore-override", str(saved), "--activate"]
    assert main([*args, *approval(args, capsys)]) == 0
    assert recovery.active.read_bytes() == device.previous
    assert device.commands == [device.candidate, device.previous] and recovery.notices == [DP]
    capsys.readouterr()
    output, key = review_output(args, capsys)
    assert "slot already matches" in output and "Live undo" in output
    assert recovery.notices == [DP]
    assert main([*args, *key]) == 0
    assert device.commands == [device.candidate, device.previous] and recovery.notices == [DP, DP]


def test_restore_review_of_clear_cannot_request_live_undo(recovery, capsys):
    device = recovery.device
    device.node().write_bytes(device.previous)
    saved = system.reset_override(DP, confirm=True, **device.options).backup_path
    args = ["restore-override", str(saved), "--json"]
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["override_state"] == "empty" and plan["applied_override_sha256"] is None
    assert plan["previous_override_sha256"] == sha256(device.previous).hexdigest()
    assert main([*args, "--activate", "--dry-run"]) == 1
    assert "activate" in json.loads(capsys.readouterr().out)["error"]
    assert device.commands == [b"reset"] and not recovery.notices


@pytest.mark.parametrize("change", ["activate", "property", "slot", "path", "metadata"])
def test_restore_review_refuses_otherwise_eligible_changes(recovery, change, tmp_path, capsys):
    device = recovery.device
    saved = device.apply().backup_path
    args = ["restore-override", str(saved)]
    key = approval(args, capsys)
    if change == "activate":
        args.append("--activate")
    elif change == "property":
        recovery.active.write_bytes(device.candidate)
    elif change == "slot":
        device.node().write_bytes(b"")
    elif change == "metadata":
        snapshot = system.load_override_snapshot(saved)
        saved.with_suffix(".override.json").write_bytes(system._metadata(replace(snapshot, activate=True)))
    else:
        for path in device.backup.iterdir():
            (tmp_path / path.name).write_bytes(path.read_bytes())
        args[1] = str(tmp_path / saved.name)
    assert main([*args, *key, "--json"]) == 64
    assert "changed" in json.loads(capsys.readouterr().out)["error"]
    assert device.commands == [device.candidate] and not recovery.notices


@pytest.mark.parametrize("change", ["metadata", "backup", "property", "slot", "force"])
def test_restore_rechecks_review_under_write_lock(recovery, change, monkeypatch, capsys):
    device = recovery.device
    saved = device.apply(activate=True).backup_path
    args = ["restore-override", str(saved)]
    key = approval(args, capsys)
    restore = system.restore_override

    def changed(snapshot, **options):
        if change == "metadata":
            saved.with_suffix(".override.json").write_bytes(b"{}")
        elif change == "backup":
            saved.write_bytes(device.candidate)
        elif change == "property":
            recovery.active.write_bytes(device.original)
        elif change == "slot":
            device.node().write_bytes(b"")
        else:
            recovery.force.write_bytes(b"on\n")
        return restore(snapshot, **options)

    monkeypatch.setattr(system, "restore_override", changed)
    assert main([*args, *key, "--json"]) == 1
    assert "error" in json.loads(capsys.readouterr().out)
    assert device.commands == [device.candidate] and recovery.notices == [DP]


@pytest.mark.parametrize("change", ["newer", "missing", "display", "disconnected", "empty", "endpoint", "forced"])
def test_restore_preview_refuses_unverified_targets(recovery, change, capsys):
    device = recovery.device
    device.node().write_bytes(device.previous)
    saved = device.apply(activate=True).backup_path
    if change == "newer":
        device.node().write_bytes(_change(device.original, step=3))
    elif change == "missing":
        device.node().write_bytes(b"")
    elif change == "display":
        recovery.active.write_bytes(_change(device.original, index=12))
    elif change == "disconnected":
        recovery.status.write_bytes(b"disconnected\n")
    elif change == "empty":
        recovery.active.write_bytes(b"")
    elif change == "endpoint":
        device.node().rename(device.node().with_name("replaced"))
        device.node().write_bytes(device.candidate)
    else:
        recovery.force.write_bytes(b"on\n")
    assert main(["restore-override", str(saved), "--dry-run", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert "error" in result and "review_sha256" not in result
    assert device.commands == [device.candidate] and recovery.notices == [DP]


@pytest.fixture
def single(live, tmp_path, monkeypatch):
    device = live.device
    reader = partial(system.read_edid_from_drm, drm_base=str(device.drm))
    monkeypatch.setattr(system, "read_edid_from_drm", reader)
    for name in ("override_status", "write_edid_to_drm", "write_trial"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **device.options))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(system, "await_confirmation", lambda seconds, word: (seconds, word) == (30, "KEEP"))
    candidate = tmp_path / "reviewed.bin"
    candidate.write_bytes(device.candidate)
    return ["write", DP, str(candidate)]


@pytest.mark.skipif(os.name != "posix", reason="POSIX login name expansion")
def test_review_refuses_unresolvable_backup_home(single, live, capsys):
    assert main([*single, "--backup-dir", "~user:group/backups", "--dry-run"]) == 64
    output = capsys.readouterr()
    assert "Cannot expand the backup directory" in output.err and "--review-sha256" not in output.out
    assert not live.device.commands and not live.notices and not live.device.backup.exists()


@pytest.mark.parametrize("fixture", ["single", "command"])
def test_review_checks_backup_components_without_creating_them(fixture, request, live, tmp_path, capsys):
    args = request.getfixturevalue(fixture)
    parent = tmp_path / "future"
    directory = parent / "backups"
    target = [*args, "--backup-dir", str(directory)]
    key = approval(target, capsys)
    assert not parent.exists()
    occupied = tmp_path / "occupied"
    occupied.write_bytes(b"occupied")
    parent.symlink_to(tmp_path, target_is_directory=True)
    for invalid in (tmp_path / ".." / "backups", occupied, occupied / "child", parent, directory):
        assert main([*args, "--backup-dir", str(invalid), "--dry-run"]) == 64
        assert "--review-sha256" not in capsys.readouterr().out
    # The path string still matches the digest, but a parent became a link.
    assert main([*target, *key]) == 64
    assert not live.device.commands and not live.notices and not live.device.backup.exists()


def test_review_defers_inaccessible_default_to_mandatory_backup_check(single, live, monkeypatch, capsys):
    original = Path.lstat

    def restricted(path):
        if path == live.device.backup:
            raise PermissionError("private directory")
        return original(path)

    with monkeypatch.context() as changed:
        changed.setattr(Path, "lstat", restricted)
        key = approval(single, capsys)
        assert main([*single, *key]) == 1
    assert not live.device.commands and not live.notices and not live.device.backup.exists()


def test_write_rejects_valid_input_and_option_changes_before_backup(single, live, tmp_path, capsys):
    key = approval(single, capsys)
    assert approval(single, capsys) == key
    for extra in (["--stage"], ["--grace", "30"], ["--backup-dir", str(tmp_path / "other")]):
        assert main([*single, *extra, *key]) == 64
    assert main(["write", HDMI, single[2], *key]) == 64
    live.active.write_bytes(live.device.previous)
    assert main([*single, *key]) == 64
    live.active.write_bytes(live.device.original)
    Path(single[2]).write_bytes(live.device.previous)
    assert main([*single, *key]) == 64
    assert not live.device.backup.exists() and not (tmp_path / "other").exists()
    assert not live.device.commands and not live.notices
    # Direct confirmation keeps its existing semantics when the pin is omitted.
    assert main([*single, "--confirm"]) == 0
    assert live.active.read_bytes() == live.device.previous


def test_trial_uses_the_decoded_bytes_checked_once_and_the_effective_options(single, live, capsys, monkeypatch):
    key = approval([*single, "--grace", "30"], capsys)
    assert main([*single, "--grace", "29", *key]) == 64
    assert main([*single, "--confirm-word", "YES", *key]) == 64
    assert not live.device.commands
    source = Path(single[2])
    source.write_bytes(export_edid(live.device.candidate, "dat"))

    def read_then_replace(path, encoding):
        reviewed = load_edid(path, encoding)
        source.write_bytes(live.device.previous)
        return reviewed

    read = Mock(side_effect=read_then_replace)
    monkeypatch.setattr(_cli_linux, "load_edid", read)
    assert main([*single, "--input-format", "dat", "--confirm-word", "KEEP", *key]) == 0
    read.assert_called_once_with(str(source), "dat")
    assert live.active.read_bytes() == live.device.candidate


def _check_disconnected_trial(args, connectors, live, monkeypatch, capsys):
    device = live.device
    device.node(DP).write_bytes(device.original)
    args = [*args, "--grace", "30"]
    key = approval(args, capsys)

    def timeout(seconds, word):
        live.status.write_bytes(b"disconnected\n")
        return False

    monkeypatch.setattr(system, "await_confirmation", timeout)
    assert main([*args, *key]) == 1
    output = capsys.readouterr()
    assert "Recovery incomplete" in output.err and f"{DP} is not connected" in output.err
    assert "Restored the previous override state" not in output.out + output.err
    assert not device.commands and live.notices == connectors
    backups = dict(list_backups(str(device.backup)))
    assert set(backups) == set(connectors) and str(backups[DP]) in output.err
    saved = system.load_override_snapshot(backups[DP])
    assert saved.connector == DP and saved.previous == saved.applied == saved.original == device.original


def test_write_reports_disconnected_unchanged_trial(single, live, monkeypatch, capsys):
    Path(single[2]).write_bytes(live.device.original)
    _check_disconnected_trial(single, [DP], live, monkeypatch, capsys)


def test_write_group_reports_disconnected_unchanged_trial(command, edits, live, monkeypatch, capsys):
    for candidate, edit in zip(command[4::4], edits, strict=True):
        Path(candidate).write_bytes(edit.original)
    _check_disconnected_trial(command, [HDMI, DP], live, monkeypatch, capsys)


def test_group_binds_order_and_every_edid_before_the_first_write(command, live, edits, capsys, monkeypatch):
    key = approval(command, capsys)
    assert main([command[0], *command[5:], *command[1:5], *key]) == 64
    assert main([*command, "--grace", "15", *key]) == 64
    original, candidate = map(Path, command[7:9])
    candidate.write_bytes(_change(edits[1].candidate))
    assert main([*command, *key]) == 64
    candidate.write_bytes(edits[1].candidate)
    # Even a matching replacement of both the original file and DRM read must fail.
    original.write_bytes(live.device.previous)
    live.active.write_bytes(live.device.previous)
    assert main([*command, *key]) == 64
    assert not live.device.commands and not live.notices and not live.device.backup.exists()
    original.write_bytes(edits[1].original)
    live.active.write_bytes(edits[1].original)
    monkeypatch.setattr(system, "await_confirmation", lambda *_: True)
    assert main([*command, *key]) == 0
    assert live.notices == [edit.connector for edit in edits]
    for edit in edits:
        assert live.device.node(edit.connector).read_bytes() == edit.candidate


@pytest.mark.parametrize(("fixture", "extra", "writer"), [
    ("single", [], "write_edid_to_drm"),
    ("single", ["--stage"], "write_edid_to_drm"),
    ("single", ["--grace", "30"], "write_trial"),
    ("command", [], "write_group_trial"),
])
def test_write_review_pins_staged_override_through_lock(
    fixture, extra, writer, request, live, monkeypatch, capsys,
):
    args = [*request.getfixturevalue(fixture), *extra]
    device = live.device
    slot = device.node(DP)
    slot.write_bytes(device.previous)
    output, key = review_output(args, capsys)
    assert f"{DP} existing override: SHA-256 {sha256(device.previous).hexdigest()}" in output
    assert device.previous.hex() not in output
    if fixture == "command":
        first = device.node(HDMI).read_bytes()
        assert f"{HDMI} existing override: SHA-256 {sha256(first).hexdigest()}" in output
        device.node(HDMI).write_bytes(b"")
        assert main([*args, *key]) == 64
        device.node(HDMI).write_bytes(first)

    # The active DRM property and both input files stay the same throughout.
    for replacement in (device.candidate, b""):
        slot.write_bytes(replacement)
        assert main([*args, *key]) == 64
        assert slot.read_bytes() == replacement
    slot.write_bytes(device.previous)
    write = getattr(system, writer)

    def replace_after_review(*positional, **options):
        slot.write_bytes(device.candidate)
        return write(*positional, **options)

    monkeypatch.setattr(system, writer, replace_after_review)
    assert main([*args, *key]) == 1
    assert slot.read_bytes() == device.candidate and live.active.read_bytes() == device.original
    assert not device.commands and not live.notices and not device.backup.exists()


@pytest.mark.parametrize("fixture", ["single", "command"])
def test_restricted_override_review_only_authorizes_an_empty_slot(fixture, request, live, monkeypatch, capsys):
    args = request.getfixturevalue(fixture)
    device = live.device
    slot = device.node(DP)
    slot.write_bytes(device.previous)
    status = system.override_status

    def restricted(connector):
        if connector == DP:
            raise PermissionError("restricted override")
        return status(connector)

    with monkeypatch.context() as changed:
        changed.setattr(system, "override_status", restricted)
        assert main([*args, "--dry-run"]) == 1
        assert "--review-sha256" not in capsys.readouterr().out
        changed.setattr(os, "geteuid", lambda: 1000)
        output, key = review_output(args, capsys)
        assert f"{DP} override unreadable" in output and "requires an empty override slot" in output
        assert "repeat --dry-run as administrator" in output
        assert f"{DP} existing override: empty" not in output
        changed.setattr(os, "geteuid", lambda: 0)
        assert main([*args, *key]) == 1
    assert main([*args, *key]) == 64
    assert not device.commands and not live.notices and not device.backup.exists()
    slot.write_bytes(b"")
    output, empty = review_output(args, capsys)
    assert empty == key and f"{DP} existing override: empty" in output

    def stage_after_read(connector):
        current = status(connector)
        if connector == DP:
            slot.write_bytes(device.previous)
        return current

    with monkeypatch.context() as changed:
        changed.setattr(system, "override_status", stage_after_read)
        assert main([*args, *key]) == 1
        assert slot.read_bytes() == device.previous
        assert not device.commands and not live.notices and not device.backup.exists()
    slot.write_bytes(b"")
    monkeypatch.setattr(system, "await_confirmation", lambda *_: True)
    assert main([*args, *key]) == 0
    assert slot.read_bytes() == device.candidate and live.active.read_bytes() == device.candidate


def test_write_preview_refuses_a_changed_display_or_unrestorable_override(single, live, monkeypatch, capsys):
    device = live.device
    for status in (
        system.OverrideStatus(False, b"", None),
        system.OverrideStatus(True, device.previous, None),
        system.OverrideStatus(True, device.original, device.previous, "Unsafe prior override"),
    ):
        monkeypatch.setattr(system, "override_status", Mock(return_value=status))
        assert main([*single, "--dry-run"]) == 1
        assert "--review-sha256" not in capsys.readouterr().out
    assert not device.commands and not live.notices and not device.backup.exists()


def test_persist_binds_resolved_method_paths_flags_and_edids(lab, capsys, monkeypatch):
    args = ["persist", PORT, str(lab.file)]
    key = approval(args, capsys)
    assert approval([*args, "--method", "udev"], capsys) == key
    for extra in (["--grace"], ["--oneshot"], ["--previous-installation-id", "a" * 32]):
        assert main([*args, *extra, *key]) == 64
    with monkeypatch.context() as changed:
        changed.setattr(persist, "auto_select_method", lambda connector: ("systemd", None, None, False))
        assert main([*args, *key]) == 64
        changed.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/different")])
        assert main([*args, "--method", "udev", *key]) == 64
    lab.active = display_variant(4)
    assert main([*args, *key]) == 64
    lab.active = DISPLAY
    lab.file.write_bytes(display_variant(2))
    assert main([*args, *key]) == 64
    assert not Path(lab.roots.state).exists() and not lab.writes and not lab.services.enabled
    lab.file.write_bytes(display_variant())
    read = Mock(wraps=load_edid)
    monkeypatch.setattr(_cli_persist, "load_edid", read)
    assert main([*args, *key]) == 0
    read.assert_called_once_with(lab.file, "auto")
    assert persist.installed_method(PORT) == "udev"


@pytest.mark.parametrize("method", test_cli_persist.METHODS)
def test_persist_review_does_not_replace_the_owner_check_under_lock(lab, capsys, method):
    args = ["persist", PORT, str(lab.file), "--method", method]
    vacant = approval(args, capsys)
    first = lab.install(method, display_variant(2))
    record = lab.roots.record(PORT)
    original_owner = record.read_bytes()
    assert main([*args, *vacant]) == 64
    output, replacement = review_output(args, capsys)
    assert replacement != vacant
    assert str(first.path) in output and f"--previous-installation-id {first.installation_id}" in output
    prior = ["--previous-installation-id", first.installation_id]
    assert main([*args, *replacement]) == 64
    assert main([*args, *prior, *vacant]) == 64
    assert first.path.read_bytes() == display_variant(2) and record.read_bytes() == original_owner
    assert main([*args, *prior, *replacement]) == 0
    new_owner = record.read_bytes()
    assert json.loads(new_owner)["installation_id"] != first.installation_id
    assert first.path.read_bytes() == display_variant()
    assert main([*args, *prior, *replacement]) == 64
    assert record.read_bytes() == new_owner and first.path.read_bytes() == display_variant()


def test_reviewed_firmware_replacement_rolls_back_to_the_registered_owner(lab, capsys):
    first = lab.install("firmware", display_variant(2))
    args = ["persist", PORT, str(lab.file), "--method", "firmware"]
    review = approval(args, capsys)
    before = {path: path.read_bytes() for path in (first.path, first.backup_path, lab.roots.record(PORT))}
    lab.image.fail = persist.InitramfsRegenerateError("Simulated replacement rebuild failure")
    assert main([*args, "--previous-installation-id", first.installation_id, *review]) == 1
    assert lab.image.regenerate_calls == 2 and not lab.roots.journal(PORT).exists()
    assert lab.image.registered == {str(first.path)}
    assert lab.image.images == {str(first.path): display_variant(2)}
    assert lab.loader.args == {persist.get_firmware_kernel_param(PORT)} and lab.loader.recovery
    assert all(path.read_bytes() == content for path, content in before.items())


def test_firmware_review_rejects_a_different_image_builder_or_recovery_plan(lab, capsys, monkeypatch):
    args = ["persist", PORT, str(lab.file), "--method", "firmware", "--grace"]
    key = approval(args, capsys)
    with monkeypatch.context() as changed:
        changed.setattr(persist, "install_firmware_edid", test_cli_persist.forbid)
        for image, recovery in ((object(), True), (lab.image, False)):
            changed.setattr(persist, "preflight_install", Mock(return_value=("firmware", lab.loader, image, recovery)))
            assert main([*args, *key]) == 64
    assert not lab.loader.args and not lab.image.registered and not Path(lab.roots.state).exists()
    assert main([*args, *key]) == 0
    assert lab.loader.args and lab.image.registered
