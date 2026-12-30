"""CLI dry-run bindings on isolated DRM endpoints and boot installation models."""

import json
import os
import re
import shlex
import sys
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from edid_wizard import _cli_linux, _cli_model, _cli_persist, persist, system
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


@pytest.mark.parametrize("verb", ["write", "write-group", "persist", "restore-override", "clear-override", "reprobe"])
def test_review_needs_one_digest_and_explicit_confirmation_before_access(verb, monkeypatch):
    args = [verb, PORT, "missing"] if verb != "write-group" else [verb, "--display", PORT, "absent", "missing"]
    if verb in ("clear-override", "reprobe"):
        args = [verb, PORT]
        monkeypatch.setattr(system, "override_status", test_cli_persist.forbid)
        monkeypatch.setattr(system, "review_reprobe", test_cli_persist.forbid)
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
    assert main([*args, *key, "--json"]) == 65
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
    assert main([*args, "--activate", "--dry-run"]) == 65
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
    assert main([*args, *key, "--json"]) == 65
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
    assert main(["restore-override", str(saved), "--dry-run", "--json"]) == 65
    result = json.loads(capsys.readouterr().out)
    assert "error" in result and "review_sha256" not in result
    assert device.commands == [device.candidate] and recovery.notices == [DP]


@pytest.fixture
def single(live, tmp_path, monkeypatch):
    device = live.device
    reader = partial(system.read_edid_from_drm, drm_base=str(device.drm))
    monkeypatch.setattr(system, "read_edid_from_drm", reader)
    for name in ("override_status", "write_edid_to_drm", "write_trial", "reset_override",
                 "review_reprobe", "reprobe_empty", "reprobe_group", "review_bypass", "bypass_override",
                 "review_disconnected_override", "release_disconnected_override"):
        monkeypatch.setattr(system, name, partial(getattr(system, name), **device.options))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(system, "await_confirmation", lambda seconds, word: (seconds, word) == (30, "KEEP"))
    candidate = tmp_path / "reviewed.bin"
    candidate.write_bytes(device.candidate)
    return ["write", DP, str(candidate)]


@pytest.mark.parametrize("verb", ["clear-override", "reprobe"])
def test_connector_preview_binds_both_readbacks_and_options(single, live, verb, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    args = [verb, DP]
    with monkeypatch.context() as restricted:
        restricted.setattr(system, "require_root", test_cli_persist.forbid)
        output, key = review_output(args, capsys)
        assert main([*args, "--dry-run", "--json"]) == 0
        plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] and plan["review_sha256"] == key[1] and plan["connected"] and not plan["active"]
    assert plan["mode_scan"] is (verb == "reprobe") and plan["backup_dir"] == str(device.backup)
    assert plan["edid_sha256"] == sha256(device.original).hexdigest()
    assert plan["override_sha256"] == sha256(device.previous).hexdigest()
    assert plan["override_sha256"] in output and device.previous.hex() not in output
    assert main([*args, "--backup-dir", str(device.backup / "elsewhere"), *key]) == 64
    if verb == "reprobe":
        assert main([*args, "--grace", "12", *key]) == 64
    device.node().write_bytes(device.candidate)
    assert main([*args, *key]) == 64
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    assert main([*args, *key]) == 64
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("verb", ["clear-override", "reprobe"])
@pytest.mark.parametrize("change", ["slot", "property"])
def test_connector_confirmation_rechecks_review_under_lock(single, live, verb, change, monkeypatch, capsys):
    device = live.device
    if verb == "clear-override":
        device.node().write_bytes(device.previous)
    args = [verb, DP]
    key = approval(args, capsys)
    name = "reset_override" if verb == "clear-override" else "reprobe_empty"
    operation = getattr(system, name)

    def changed(connector, **kwargs):
        (device.node() if change == "slot" else live.active).write_bytes(device.candidate)
        return operation(connector, **kwargs)

    monkeypatch.setattr(system, name, changed)
    assert main([*args, *key, "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    assert not device.backup.exists() and not device.commands and not live.notices


def test_clear_review_backs_up_a_staged_override_without_scanning(single, live, capsys):
    device = live.device
    args = ["clear-override", DP]
    assert main([*args, "--dry-run", "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    device.node().write_bytes(device.previous)
    key = approval(args, capsys)
    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["cleared"] and result["replay_supported"] and not result["mode_scan"]
    assert result["previous_override_sha256"] == sha256(device.previous).hexdigest()
    saved = system.load_override_snapshot(result["backup_path"])
    assert saved.original == device.original and saved.previous == device.previous and not saved.applied
    assert not device.node().read_bytes() and live.active.read_bytes() == device.original
    assert device.commands == [b"reset"] and not live.notices


@pytest.mark.parametrize("damaged", [False, True])
def test_disconnected_clear_archives_only_the_reviewed_slot(single, recovery, capsys, monkeypatch, damaged):
    device = recovery.device
    prior = device.previous[:91] if damaged else device.previous
    cached = b"" if damaged else device.original
    recovery.status.write_bytes(b"disconnected\n")
    recovery.active.write_bytes(cached)
    device.node().write_bytes(prior)
    args = ["clear-override", DP, "--disconnected"]
    read = system._read_file

    def no_cached_edid(path, limit):
        assert path != recovery.active
        return read(path, limit)

    monkeypatch.setattr(system, "_read_file", no_cached_edid)
    with monkeypatch.context() as preview:
        preview.setattr(system, "require_root", test_cli_persist.forbid)
        output, key = review_output(args, capsys)
        assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert "offline" in output.lower() and prior.hex() not in output
    assert plan["dry_run"] and plan["review_sha256"] == key[1] and plan["backup_dir"] == str(device.backup)
    assert plan["connected"] is False and not plan["mode_scan"] and not plan["snapshot_ready"]
    assert plan["offline_only"] and not plan["replay_supported"] and "edid_sha256" not in plan
    assert plan["override_sha256"] == sha256(prior).hexdigest()
    assert not device.backup.exists() and not device.commands and not recovery.notices

    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["cleared"] and result["connected"] is False and not result["mode_scan"]
    assert result["offline_only"] and not result["replay_supported"] and "edid_sha256" not in result
    assert result["previous_override_sha256"] == plan["override_sha256"]
    path = Path(result["backup_path"])
    assert path.name.endswith(".recovery.json") and list(device.backup.iterdir()) == [path]
    assert json.loads(path.read_bytes()) == {
        "connector": DP, "offline_only": True, "override_hex": prior.hex(), "edid_hex": "",
    }
    assert not list_backups(str(device.backup))
    assert not device.node().read_bytes() and recovery.active.read_bytes() == cached
    # A later connection must not turn a slot-only capture into a restorable snapshot.
    for status in (b"disconnected\n", b"connected\n"):
        recovery.status.write_bytes(status)
        assert main(["restore-override", str(path), "--dry-run", "--json"]) == 65
        assert "error" in json.loads(capsys.readouterr().out)
    assert device.commands == [b"reset"] and not recovery.notices


def test_disconnected_preview_rechecks_the_cable_after_reading_the_slot(single, live, monkeypatch, capsys):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    read = system._read_override

    def reconnect(path, identity):
        prior = read(path, identity)
        live.status.write_bytes(b"connected\n")
        return prior

    monkeypatch.setattr(system, "_read_override", reconnect)
    assert main(["clear-override", DP, "--disconnected", "--dry-run", "--json"]) == 65
    assert "Disconnected status changed" in json.loads(capsys.readouterr().out)["error"]
    assert device.node().read_bytes() == device.previous
    assert not device.backup.exists() and not device.commands and not live.notices


def test_disconnected_clear_rejects_ambiguous_requests(single, live, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    ordinary = approval(["clear-override", DP], capsys)
    args = ["clear-override", DP, "--disconnected"]
    assert main([*args, "--dry-run"]) == 65
    live.status.write_bytes(b"disconnected\n")
    assert main(["clear-override", DP, "--dry-run"]) == 65
    with monkeypatch.context() as detached:
        detached.setattr(sys, "stdin", None)
        assert main([*args, "--confirm"]) == 64
    assert main([*args, *ordinary]) == 64
    assert main([*args, "--rescan", "--dry-run"]) == 64
    assert main(["clear-override", DP, HDMI, "--disconnected", "--dry-run"]) == 64
    assert device.node().read_bytes() == device.previous
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("operation", ["bypass", "disconnected"])
@pytest.mark.parametrize("change", ["status", "slot"])
def test_clear_rechecks_approval_after_the_digest_check(single, live, operation, change, monkeypatch, capsys):
    device = live.device
    unplugged = operation == "disconnected"
    if unplugged:
        live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    args = ["clear-override", DP, "--disconnected" if unplugged else "--rescan"]
    key = approval(args, capsys)
    name = "release_disconnected_override" if unplugged else "bypass_override"
    commit = getattr(system, name)

    def changed(review, **options):
        if change == "status":
            prior = live.status.rename(live.status.with_name("old"))
            live.status.write_bytes(prior.read_bytes())
        else:
            device.node().write_bytes(device.candidate)
        return commit(review, **options)

    monkeypatch.setattr(system, name, changed)
    assert main([*args, *key, "--json"]) == 65
    assert "Repeat the dry run" in json.loads(capsys.readouterr().out)["error"]
    assert not device.backup.exists() and not device.commands and not live.notices
    assert device.node().read_bytes() == (device.previous if change == "status" else device.candidate)


@pytest.mark.parametrize("change", ["status", "endpoint", "slot", "backup"])
def test_disconnected_clear_requires_its_own_review(single, live, change, capsys):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    args = ["clear-override", DP, "--disconnected"]
    key = approval(args, capsys)
    if change == "backup":
        args.extend(["--backup-dir", str(device.backup / "other")])
    elif change == "slot":
        device.node().write_bytes(device.candidate)
    else:
        path = live.status if change == "status" else device.node()
        prior = path.rename(path.with_name("previous-node"))
        path.write_bytes(prior.read_bytes())
    assert main([*args, *key, "--json"]) == 64
    assert "Repeat the dry run" in json.loads(capsys.readouterr().out)["error"]
    assert device.node().read_bytes() == (device.candidate if change == "slot" else device.previous)
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("change", ["slot", "reconnect", "corrupt"])
def test_disconnected_clear_reports_unverified_reset(single, live, change, monkeypatch, capsys):
    device = live.device
    live.status.write_bytes(b"disconnected\n")
    device.node().write_bytes(device.previous)
    args = ["clear-override", DP, "--disconnected"]
    key = approval(args, capsys)

    def changed(fd, payload):
        device.program(fd, payload)
        if change == "corrupt":
            capture, = device.backup.glob("*.recovery.json")
            capture.write_bytes(b"{}")
        elif change == "reconnect":
            live.status.write_bytes(b"connected\n")
        else:
            device.node().write_bytes(device.candidate)

    monkeypatch.setattr(system, "_write_once", changed)
    assert main([*args, *key, "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["code"] == "recovery_unverified" and not result["recovery_verified"]
    assert result["cleared"] is (change != "slot") and result["offline_only"] and not result["mode_scan"]
    assert result["backup_path"] in result["error"]
    capture = json.loads(Path(result["backup_path"]).read_bytes())
    if change == "corrupt":
        assert capture == {}
    else:
        assert capture["override_hex"] == device.previous.hex()
    assert device.node().read_bytes() == (device.candidate if change == "slot" else b"")
    assert device.commands == [b"reset"] and not live.notices


@pytest.mark.parametrize("connected", [False, True])
def test_clear_guidance_offers_a_preview_only_for_a_restorable_slot(single, recovery, tmp_path, capsys, connected):
    device = recovery.device
    device.node().write_bytes(device.previous)
    if connected:
        recovery.active.write_bytes(device.previous)
    else:
        recovery.status.write_bytes(b"disconnected\n")
    directory = tmp_path / "saved slots"
    option = "--rescan" if connected else "--disconnected"
    args = ["clear-override", DP, option, "--backup-dir", str(directory)]
    assert main([*args, *approval(args, capsys)]) == 0
    output = capsys.readouterr().out
    assert "Startup " in output and not device.node().read_bytes()
    if connected:
        line, = (s for s in output.splitlines() if "restore-override" in s)
        command = shlex.split(line)
        restore = command[command.index("restore-override"):]
        assert len(restore) == 3 and restore[-1] == "--dry-run"
        assert Path(restore[1]).parent == directory
        assert system.load_override_snapshot(restore[1]).previous == device.previous
        assert main(restore) == 0
        assert "--review-sha256" in capsys.readouterr().out
    else:
        assert "restore-override" not in output and "offline inspection only" in output
        assert "No mode scan" in output and len(list(directory.glob("*.recovery.json"))) == 1
    assert recovery.notices == ([DP] if connected else [])
    assert device.commands == [b"reset"] and not device.node().read_bytes()


@pytest.mark.parametrize("grouped", [False, True])
def test_cancelled_reprobe_shows_actual_recovery_and_retains_staging(single, live, grouped, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    ports = [HDMI, DP] if grouped else [DP]
    args = ["reprobe", *ports, "--grace", "17"]
    assert main([*args, *approval(args, capsys)]) == 1
    output = capsys.readouterr().out
    assert "Preview recovery with" in output and "Type KEEP" in output and "17s" in output
    assert f"{DP}  connected=True  override active=False" in output
    assert f"DRM property SHA-256: {sha256(device.original).hexdigest()}" in output
    assert f"Override SHA-256: {sha256(device.previous).hexdigest()}" in output
    assert device.node().read_bytes() == device.previous and live.active.read_bytes() == device.original
    assert live.notices == [*ports, DP] and device.commands == [b"reset", device.previous]


def test_bypass_requires_its_own_review_and_retains_the_bad_slot_offline(single, live, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    clear = ["clear-override", DP]
    args = [*clear, "--rescan"]
    ordinary = approval(clear, capsys)
    output, key = review_output(args, capsys)
    assert "Startup settings stay unchanged" in output and "No automatic replay" in output
    with monkeypatch.context() as detached:
        detached.setattr(sys, "stdin", None)
        assert main([*args, "--confirm"]) == 64
    assert main([*args, *ordinary]) == 64
    assert main([*clear, *key]) == 64
    assert not live.notices and not device.commands and not device.backup.exists()
    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["cleared"] and result["mode_scan"] and result["snapshot_ready"] and result["recovery_verified"]
    assert result["edid_sha256"] == sha256(device.original).hexdigest() and result["override_sha256"] is None
    assert live.notices == [DP] and device.commands == [b"reset"]
    saved = system.load_override_snapshot(result["backup_path"])
    assert saved.original == saved.previous == device.previous and not saved.activate and not saved.applied
    reviewed = system.review_restore_override(saved, **device.options)
    assert reviewed.original == device.original and not device.node().read_bytes()
    system.restore_override(saved, confirm=True, reviewed=reviewed, **device.options)
    assert device.node().read_bytes() == device.previous and live.active.read_bytes() == device.original
    assert live.notices == [DP] and device.commands == [b"reset", device.previous]


@pytest.mark.parametrize("swapped", [False, True])
def test_bypass_reviews_a_slot_the_driver_cannot_replay(single, live, drivers, sizes, monkeypatch, capsys, swapped):
    device = live.device
    device.node().write_bytes(sizes[1])
    args = ["clear-override", DP, "--rescan", "--json"]
    if swapped:
        readlink = Path.readlink

        def change_display(path):
            if path == device.drm / "card0/device/driver":
                live.active.write_bytes(_change(device.original, index=12))
            return readlink(path)

        monkeypatch.setattr(Path, "readlink", change_display)
        assert main([*args, "--dry-run"]) == 65
        assert "display changed while reviewing" in json.loads(capsys.readouterr().out)["error"]
        assert not device.backup.exists() and not device.commands and not live.notices
        return
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["snapshot_ready"] and not plan["replay_supported"]
    assert main([*args, "--review-sha256", plan["review_sha256"], "--confirm"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["recovery_verified"] and system.load_override_snapshot(result["backup_path"]).previous == sizes[1]
    assert device.commands == [b"reset"] and live.notices == [DP] and not device.node().read_bytes()


def test_bypass_refuses_a_recognizably_different_display_before_backup(single, live, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(_change(device.original, index=12))
    assert main(["clear-override", DP, "--rescan", "--dry-run", "--json"]) == 65
    assert "identities differ" in json.loads(capsys.readouterr().out)["error"]
    assert not device.commands and not live.notices and not device.backup.exists()


@pytest.mark.parametrize("failure", [
    "cached", "short", "denied", "interrupt", "empty", "swap", "competing", "swap-at-reset",
])
def test_bypass_never_replays_an_unverified_override(single, live, failure, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    live.active.write_bytes(device.previous)
    args = ["clear-override", DP, "--rescan"]
    key = approval(args, capsys)
    original = system._Endpoint.detect

    def scan(target, *args, **kwargs):
        original(target, *args, **kwargs)
        if failure == "empty":
            live.active.write_bytes(b"")
        elif failure == "swap":
            live.active.write_bytes(_change(device.original, index=12))
        elif failure == "competing":
            device.node().write_bytes(device.candidate)

    def swap_at_reset(fd, payload):
        device.program(fd, payload)
        live.active.write_bytes(_change(device.original, index=12))

    if failure == "swap-at-reset":
        monkeypatch.setattr(system, "_write_once", swap_at_reset)
    monkeypatch.setattr(system._Endpoint, "detect", scan)
    live.actions.append("ignore" if failure == "cached" else failure)
    assert main([*args, *key, "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["cleared"] and not result["recovery_verified"] and result["code"] == "recovery_unverified"
    assert "Recovery unverified" in result["error"] and result["backup_path"] in result["error"]
    assert system.load_override_snapshot(result["backup_path"]).previous == device.previous
    assert device.node().read_bytes() == (device.candidate if failure == "competing" else b"")
    assert live.notices == ([] if failure == "swap-at-reset" else [DP]) and device.commands == [b"reset"]


@pytest.mark.parametrize("damage", ["offline", "broken", "valid-substitution"])
def test_bypass_rechecks_the_saved_capture_after_the_scan(single, live, damage, monkeypatch, capsys):
    offline = damage == "offline"
    device = live.device
    device.node().write_bytes(device.previous[:91] if offline else device.previous)
    args = ["clear-override", DP, "--rescan"]
    key = approval(args, capsys)
    detect = system._Endpoint.detect

    def change_capture(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if offline:
            path, = device.backup.glob("*.recovery.json")
            old, new = device.previous[:91].hex().encode(), device.candidate[:91].hex().encode()
            path.write_bytes(path.read_bytes().replace(old, new))
        elif damage == "valid-substitution":
            path, = device.backup.glob("*.bin")
            saved = system.load_override_snapshot(path)
            path.with_suffix(".override.json").write_bytes(system._metadata(replace(saved, previous=device.candidate)))
        else:
            path, = device.backup.glob("*.override.json")
            path.write_bytes(b"{}")

    monkeypatch.setattr(system._Endpoint, "detect", change_capture)
    assert main([*args, *key, "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["code"] == "recovery_unverified" and result["cleared"] and not result["recovery_verified"]
    assert result["backup_path"] in result["error"]
    path = Path(result["backup_path"])
    if offline:
        assert json.loads(path.read_bytes())["override_hex"] == device.candidate[:91].hex()
    elif damage == "valid-substitution":
        assert system.load_override_snapshot(path).previous == device.candidate
    else:
        assert path.with_suffix(".override.json").read_bytes() == b"{}"
    assert device.commands == [b"reset"] and live.notices == [DP]
    assert not device.node().read_bytes() and live.active.read_bytes() == device.original


@pytest.mark.parametrize("change", [
    "slot", "display", "force", "endpoint", "backup", "late-disconnect", "late-rebind", "late-display",
])
def test_bypass_rechecks_the_target_before_the_reset(single, live, change, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    args = ["clear-override", DP, "--rescan"]
    key = approval(args, capsys)
    save = system.atomic_write

    def race(path, data, **options):
        if change == "backup":
            raise OSError("No backup space")
        save(path, data, **options)
        if change.startswith("late-"):
            read = system._read_override

            def hotplug(node, identity):
                prior = read(node, identity)
                monkeypatch.setattr(system, "_read_override", read)
                if change == "late-disconnect":
                    live.status.write_bytes(b"disconnected\n")
                elif change == "late-rebind":
                    live.status.rename(live.status.with_name("before"))
                    live.status.write_bytes(b"connected\n")
                else:
                    live.active.write_bytes(_change(device.original, index=12))
                return prior

            monkeypatch.setattr(system, "_read_override", hotplug)
        elif change == "slot":
            device.node().write_bytes(device.candidate)
        elif change == "display":
            live.active.write_bytes(_change(device.original, index=12))
        elif change == "force":
            live.force.write_bytes(b"on\n")
        else:
            device.node().rename(device.node().with_name("prior"))
            device.node().write_bytes(device.previous)

    monkeypatch.setattr(system, "atomic_write", race)
    assert main([*args, *key, "--json"]) == (74 if change == "backup" else 65)
    assert "error" in json.loads(capsys.readouterr().out)
    assert not device.commands and not live.notices
    assert device.node().read_bytes() == (device.candidate if change == "slot" else device.previous)


@pytest.mark.parametrize("damaged", ["missing", "misaligned", "override"])
def test_bypass_preserves_unusable_readbacks_only_as_offline_evidence(single, live, damaged, capsys):
    device = live.device
    raw = {"missing": b"", "misaligned": device.previous[:91], "override": device.original}[damaged]
    prior = device.previous[:91] if damaged == "override" else device.previous
    device.node().write_bytes(prior)
    live.active.write_bytes(raw)
    args = ["clear-override", DP, "--rescan", "--json"]
    assert main([*args, "--dry-run"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["snapshot_ready"] and not preview["replay_supported"]
    assert not device.backup.exists() and not live.notices and not device.commands
    command = [*args, "--review-sha256", preview["review_sha256"], "--confirm"]
    assert main(command) == (0 if damaged == "override" else 1)
    result = json.loads(capsys.readouterr().out)
    assert result["recovery_verified"] is (damaged == "override")
    path = Path(result["backup_path"])
    assert path.name.endswith(".recovery.json") and not list_backups(str(device.backup))
    assert json.loads(path.read_bytes()) == {
        "connector": DP, "offline_only": True, "override_hex": prior.hex(), "edid_hex": raw.hex(),
    }
    assert not device.node().read_bytes() and live.active.read_bytes() == device.original
    assert live.notices == [DP] and device.commands == [b"reset"]


def test_group_reprobe_requires_two_to_sixteen_distinct_ports(single, live, monkeypatch, capsys):
    device = live.device
    names = [HDMI, DP, *(f"card0-DP-{n}" for n in range(2, 16))]
    for name in names[2:]:
        port = device.drm / name
        port.mkdir()
        (port / "status").write_bytes(b"connected\n")
        (port / "edid").write_bytes(device.original)
        device.node(name).parent.mkdir()
        device.node(name).touch()
        device.node(name).with_name("force").write_bytes(b"unspecified\n")
    monkeypatch.setattr(system, "require_root", test_cli_persist.forbid)
    assert main(["reprobe", *names, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [row["connector"] for row in plan["displays"]] == names and not plan["trial"]
    for ports in ([DP, DP], [*names, "card0-DP-16"]):
        assert main(["reprobe", *ports, "--dry-run", "--json"]) == 64
        assert "error" in json.loads(capsys.readouterr().out)
    assert not live.notices and not device.commands and not device.backup.exists()


def test_group_reprobe_empty_ports_need_no_terminal_or_writes(single, live, capsys, monkeypatch):
    device = live.device
    live.active.write_bytes(b"")
    (device.drm / HDMI / "edid").write_bytes(device.previous)
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setattr(system, "await_confirmation", test_cli_persist.forbid)
    args = ["reprobe", HDMI, DP]
    assert main([*args, "--confirm"]) == 64
    for flags in (["--grace", "15"], ["--backup-dir", str(device.backup)]):
        assert main([*args, *flags, "--dry-run"]) == 64
    capsys.readouterr()
    key = approval(args, capsys)
    assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert not plan["trial"] and plan["grace"] is None and plan["backup_dir"] is None
    assert plan["review_sha256"] == key[1] and not live.notices
    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["mode_scan"] and not result["trial"] and result["kept"] is None
    assert [row["connector"] for row in result["displays"]] == [HDMI, DP]
    for row in result["displays"]:
        assert not row["trial"] and row["backup_path"] is None and row["kept"] is None
        assert row["edid_sha256"] == sha256(device.original).hexdigest() and row["override_sha256"] is None
    assert live.notices == [HDMI, DP] and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("change", ["order", "subset", "grace", "directory", "property", "slot", "endpoint", "status"])
def test_group_reprobe_approval_binds_options_order_and_each_endpoint(single, live, change, capsys, monkeypatch):
    device = live.device
    device.node().write_bytes(device.previous)
    args = ["reprobe", HDMI, DP]
    key = approval(args, capsys)
    monkeypatch.setattr(system, "await_confirmation", test_cli_persist.forbid)
    if change == "order":
        args = ["reprobe", DP, HDMI]
    elif change == "subset":
        args = ["reprobe", DP]
    elif change == "grace":
        args.extend(["--grace", "12"])
    elif change == "directory":
        args.extend(["--backup-dir", str(device.backup / "other")])
    elif change == "property":
        (device.drm / HDMI / "edid").write_bytes(device.candidate)
    elif change == "slot":
        device.node().write_bytes(device.candidate)
    else:
        path = live.status if change == "status" else device.node(HDMI)
        previous = path.rename(path.with_name("previous-node"))
        path.write_bytes(previous.read_bytes())
    assert main([*args, *key, "--json"]) == 64
    assert "Repeat the dry run" in json.loads(capsys.readouterr().out)["error"]
    assert not device.backup.exists() and not device.commands and not live.notices


@pytest.mark.parametrize("both", [False, True])
@pytest.mark.parametrize("keep", [False, True])
def test_group_reprobe_uses_one_keep_for_all_staged_ports(single, live, both, keep, monkeypatch, capsys):
    device = live.device
    slots = {DP: device.previous}
    if both:
        slots[HDMI] = device.candidate
    else:
        (device.drm / HDMI / "edid").write_bytes(b"")
    for name, data in slots.items():
        device.node(name).write_bytes(data)
    args = ["reprobe", HDMI, DP, "--grace", "17"]
    assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["trial"] and plan["grace"] == 17 and plan["backup_dir"] == str(device.backup)
    assert [(row["connector"], row["trial"]) for row in plan["displays"]] == [(HDMI, both), (DP, True)]
    confirmed = [*args, "--review-sha256", plan["review_sha256"], "--confirm", "--json"]
    with monkeypatch.context() as detached:
        detached.setattr(sys, "stdin", None)
        assert main(confirmed) == 64
        assert "error" in json.loads(capsys.readouterr().out)
    assert not device.commands and not live.notices and not device.backup.exists()
    prompts = []

    def decide(seconds, word):
        prompts.append((seconds, word))
        assert live.notices == [HDMI, DP] and not device.commands
        for name in (HDMI, DP):
            assert (device.drm / name / "edid").read_bytes() == slots.get(name, device.original)
        return keep

    monkeypatch.setattr(system, "await_confirmation", decide)
    assert main(confirmed) == (0 if keep else 1)
    output = capsys.readouterr()
    assert prompts == [(17, "KEEP")] and "KEEP" in output.err
    result = json.loads(output.out)
    assert result["trial"] and result["kept"] is keep and result["mode_scan"]
    assert [row["connector"] for row in result["displays"]] == [HDMI, DP]
    for row in result["displays"]:
        name = row["connector"]
        expected = slots[name] if name in slots and keep else device.original
        assert row["edid_sha256"] == sha256(expected).hexdigest()
        assert (device.drm / name / "edid").read_bytes() == expected
        assert device.node(name).read_bytes() == slots.get(name, b"")
        if name in slots:
            assert row["trial"] and row["kept"] is keep and row["active"] is keep
            saved = system.load_override_snapshot(row["backup_path"])
            assert saved.connector == name and saved.previous == saved.applied == slots[name]
        else:
            assert not row["trial"] and row["kept"] is None and row["backup_path"] is None
    undo = [DP, HDMI] if both else [DP]
    assert live.notices == [HDMI, DP] + ([] if keep else undo)
    assert device.commands == ([] if keep else [b"reset"] * len(undo) + [slots[name] for name in undo])


@pytest.mark.parametrize("before", ["empty", "stale", "current"])
def test_reprobe_empty_slot_reads_native_edid_without_override_writes(single, live, before, monkeypatch, capsys):
    device = live.device
    live.active.write_bytes({"empty": b"", "stale": device.previous, "current": device.original}[before])
    args = ["reprobe", DP]
    with monkeypatch.context() as detached:
        detached.setattr(sys, "stdin", None)
        assert main([*args, "--confirm"]) == 64
    key = approval(args, capsys)
    assert main([*args, "--dry-run", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert not plan["trial"] and plan["backup_dir"] is None and plan["review_sha256"] == key[1]
    assert not live.notices
    assert main([*args, *key, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["connected"] and not result["active"] and not result["trial"]
    assert result["edid_sha256"] == sha256(device.original).hexdigest() and result["override_sha256"] is None
    assert live.notices == [DP] and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("when", ["before-confirmation", "before-lock"])
@pytest.mark.parametrize("node", ["override", "status"])
def test_reprobe_pins_both_endpoints_even_with_identical_bytes(single, live, staged, when, node, monkeypatch, capsys):
    device = live.device
    if staged:
        device.node().write_bytes(device.previous)
    args = ["reprobe", DP]
    key = approval(args, capsys)
    path = device.node() if node == "override" else live.status

    def swap():
        prior = path.rename(path.with_name("old"))
        path.write_bytes(prior.read_bytes())

    if when == "before-confirmation":
        swap()
    else:
        name = "write_trial" if staged else "reprobe_empty"
        operation = getattr(system, name)

        def changed(*args, **kwargs):
            swap()
            return operation(*args, **kwargs)

        monkeypatch.setattr(system, name, changed)
    assert main([*args, *key, "--json"]) == (64 if when == "before-confirmation" else 65)
    assert "error" in json.loads(capsys.readouterr().out)
    assert not device.commands and not live.notices and not device.backup.exists()


@pytest.mark.parametrize("change", ["checksum", "display", "disconnected", "status"])
def test_empty_reprobe_refuses_damaged_or_replaced_display_after_scan(single, live, change, monkeypatch, capsys):
    device = live.device
    args = ["reprobe", DP]
    key = approval(args, capsys)
    detect = system._Endpoint.detect

    def changed(target, *args, **kwargs):
        detect(target, *args, **kwargs)
        if change == "checksum":
            damaged = bytearray(device.original)
            damaged[127] ^= 1
            live.active.write_bytes(damaged)
        elif change == "display":
            live.active.write_bytes(_change(device.original, index=12))
        elif change == "disconnected":
            live.status.write_bytes(b"disconnected\n")
        else:
            live.status.rename(live.status.with_name("old"))
            live.status.write_bytes(b"connected\n")

    monkeypatch.setattr(system._Endpoint, "detect", changed)
    assert main([*args, *key, "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    assert live.notices == [DP] and not device.commands and not device.backup.exists()


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize("change", [
    "disconnect", "rebind", "force", "property", "owner-during-force", "property-during-force",
])
def test_reprobe_rechecks_port_after_final_slot_read(single, live, staged, change, monkeypatch, capsys):
    device = live.device
    slot = device.previous if staged else b""
    changed_property = device.previous if staged else _change(device.original, index=12)
    device.node().write_bytes(slot)
    args = ["reprobe", DP]
    key = approval(args, capsys)
    detect = system._Endpoint.detect

    def race(target, *args, **kwargs):
        require = target.require_override
        check_force = target.check_force

        def change_during_force():
            check_force()
            if change == "owner-during-force":
                device.node().write_bytes(device.candidate)
            else:
                live.active.write_bytes(changed_property)

        def changed(expected):
            require(expected)
            if change == "disconnect":
                live.status.write_bytes(b"disconnected\n")
            elif change == "rebind":
                # Simulate replacement even where an open status file cannot be renamed.
                dev, ino = target.status_identity()
                monkeypatch.setattr(target, "status_identity", lambda: (dev, ino + 1))
            elif change == "force":
                live.force.write_bytes(b"on\n")
            else:
                live.active.write_bytes(changed_property)

        if change.endswith("-during-force"):
            monkeypatch.setattr(target, "check_force", change_during_force)
        else:
            monkeypatch.setattr(target, "require_override", changed)
        detect(target, *args, **kwargs)

    monkeypatch.setattr(system._Endpoint, "detect", race)
    monkeypatch.setattr(system, "await_confirmation", test_cli_persist.forbid)
    assert main([*args, *key, "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    expected_slot = device.candidate if change == "owner-during-force" else slot
    assert not live.notices and not device.commands and device.node().read_bytes() == expected_slot
    assert live.active.read_bytes() == (changed_property if change.startswith("property") else device.original)


@pytest.mark.parametrize("change", ["display", "disconnected"])
def test_staged_reprobe_rechecks_connection_at_detect(single, live, change, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    args = ["reprobe", DP]
    key = approval(args, capsys)
    detect = system._Endpoint.detect

    def changed(target, *args, **kwargs):
        if change == "display":
            live.active.write_bytes(_change(device.original, index=12))
        else:
            live.status.write_bytes(b"disconnected\n")
        detect(target, *args, **kwargs)

    monkeypatch.setattr(system._Endpoint, "detect", changed)
    assert main([*args, *key, "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    assert not live.notices and not device.commands and device.node().read_bytes() == device.previous


@pytest.mark.parametrize("active", [True, False])
@pytest.mark.parametrize("keep", [True, False])
def test_reprobe_supervises_existing_override_and_restores_staging(single, live, active, keep, monkeypatch, capsys):
    device = live.device
    device.node().write_bytes(device.previous)
    initial = device.previous if active else device.original
    live.active.write_bytes(initial)
    args = ["reprobe", DP, "--grace", "17"]
    key = approval(args, capsys)
    with monkeypatch.context() as detached:
        detached.setattr(sys, "stdin", None)
        assert main([*args, *key]) == 64
    assert not device.commands and not live.notices and not device.backup.exists()

    def decide(seconds, word):
        assert (seconds, word) == (17, "KEEP")
        assert live.active.read_bytes() == device.previous and live.notices == [DP] and not device.commands
        return keep

    monkeypatch.setattr(system, "await_confirmation", decide)
    assert main([*args, *key, "--json"]) == (0 if keep else 1)
    result = json.loads(capsys.readouterr().out)
    assert result["trial"] and result["kept"] is keep and result["active"] is (active or keep)
    saved = system.load_override_snapshot(result["backup_path"])
    assert saved.activate and saved.original == initial and saved.applied == saved.previous == device.previous
    assert live.active.read_bytes() == (device.previous if keep else initial)
    assert device.node().read_bytes() == device.previous
    assert device.commands == ([] if keep or active else [b"reset", device.previous])
    assert live.notices == ([DP] if keep or active else [DP, DP])


@pytest.mark.parametrize("issue", [
    "forced", "unknown", "disconnected", "bad_override", "no_original",
    "property-during-review", "status-during-review",
])
def test_reprobe_refuses_unsafe_scans_before_backup(single, live, issue, capsys, monkeypatch):
    device = live.device
    if issue == "forced":
        live.force.write_bytes(b"on\n")
    elif issue in ("unknown", "disconnected"):
        live.status.write_bytes(issue.encode() + b"\n")
    elif issue == "bad_override":
        device.node().write_bytes(_change(device.original, index=12))
    elif issue.endswith("-during-review"):
        check = system._Endpoint.check_force

        def hotplug(target):
            check(target)
            if issue == "property-during-review":
                live.active.write_bytes(_change(device.original, index=12))
            else:
                live.status.rename(live.status.with_name("old"))
                live.status.write_bytes(b"connected\n")

        monkeypatch.setattr(system._Endpoint, "check_force", hotplug)
    else:
        live.active.write_bytes(b"")
        device.node().write_bytes(device.previous)
    assert main(["reprobe", DP, "--dry-run", "--json"]) == 65
    assert "error" in json.loads(capsys.readouterr().out)
    assert not device.commands and not live.notices and not device.backup.exists()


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
        assert main([*single, *key]) == 77
    assert not live.device.commands and not live.notices and not live.device.backup.exists()


def test_write_rejects_valid_input_and_option_changes_before_backup(single, live, tmp_path, capsys, monkeypatch):
    key = approval(single, capsys)
    assert approval(single, capsys) == key
    for extra in (
        ["--stage"],
        ["--grace", "30"],
        ["--no-trial", "--allow-single-display-unsupervised"],
        ["--backup-dir", str(tmp_path / "other")],
    ):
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
    monkeypatch.setattr(sys, "stdin", Mock(isatty=Mock(return_value=True)))
    monkeypatch.setattr(system, "await_confirmation", lambda *_: True)
    assert main([*single, "--confirm"]) == 0
    assert live.active.read_bytes() == live.device.previous


def test_trial_uses_the_decoded_bytes_checked_once_and_the_effective_options(single, live, capsys, monkeypatch):
    key = approval([*single, "--grace", "15"], capsys)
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
    monkeypatch.setattr(system, "await_confirmation", lambda seconds, word: (seconds, word) == (15, "KEEP"))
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
    assert main([*args, *key]) == 74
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
    ("single", ["--no-trial", "--allow-single-display-unsupervised"], "write_edid_to_drm"),
    ("single", [], "write_trial"),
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
    assert main([*args, *key]) == 65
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
        assert main([*args, "--dry-run"]) == 77
        assert "--review-sha256" not in capsys.readouterr().out
        changed.setattr(os, "geteuid", lambda: 1000)
        output, key = review_output(args, capsys)
        assert f"{DP} override unreadable" in output and "requires an empty override slot" in output
        assert "repeat --dry-run as administrator" in output
        assert f"{DP} existing override: empty" not in output
        changed.setattr(os, "geteuid", lambda: 0)
        assert main([*args, *key]) == 77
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
        assert main([*args, *key]) == 65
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
        assert main([*single, "--dry-run"]) == 65
        assert "--review-sha256" not in capsys.readouterr().out
    assert not device.commands and not live.notices and not device.backup.exists()


def test_persist_binds_resolved_method_paths_flags_and_edids(lab, capsys, monkeypatch):
    args = ["persist", PORT, str(lab.file)]
    key = approval(args, capsys)
    assert approval([*args, "--method", "systemd"], capsys) == key
    for extra in (
        ["--no-grace", "--allow-untested", "--allow-single-display-unsupervised"],
        ["--oneshot"],
        ["--previous-installation-id", "a" * 32],
    ):
        assert main([*args, *extra, *key]) == 64
    with monkeypatch.context() as changed:
        changed.setattr(persist, "auto_select_method", lambda connector: ("udev", None, None, False))
        assert main([*args, *key]) == 64
        changed.setattr(persist, "planned_paths", lambda *a, **kw: [Path("/different")])
        assert main([*args, "--method", "systemd", *key]) == 64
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
    assert persist.installed_method(PORT) == "systemd"


@pytest.mark.parametrize("method", test_cli_persist.METHODS)
def test_persist_review_does_not_replace_the_owner_check_under_lock(lab, capsys, method):
    args = ["persist", PORT, str(lab.file), "--method", method]
    vacant = approval(args, capsys)
    first = lab.install(method, display_variant(2))
    record = lab.roots.record(PORT)
    original_owner = record.read_bytes()
    assert main([*args, *vacant]) == 1
    output, replacement = review_output(args, capsys)
    assert replacement != vacant
    assert str(first.path) in output and f"--previous-installation-id {first.installation_id}" in output
    prior = ["--previous-installation-id", first.installation_id]
    assert main([*args, *prior, *vacant]) == 64
    assert first.path.read_bytes() == display_variant(2) and record.read_bytes() == original_owner
    # Stage 6 F1.6/E3.19: a matching replacement digest pins the active owner even without --previous-installation-id.
    assert main([*args, *replacement]) == 0
    new_owner = record.read_bytes()
    assert json.loads(new_owner)["installation_id"] != first.installation_id
    assert first.path.read_bytes() == display_variant()
    assert main([*args, *prior, *replacement]) == 1
    assert record.read_bytes() == new_owner and first.path.read_bytes() == display_variant()


@pytest.mark.parametrize("route", ["persist", "persist-model", "web"])
def test_firmware_approval_rechecks_boot_targets_inside_transaction(lab, capsys, monkeypatch, route):
    transaction = lab.image.transaction

    @contextmanager
    def changed_selection(path):
        with transaction(path):
            lab.image.releases = ("6.18.2-lab",)
            yield

    monkeypatch.setattr(lab.image, "transaction", changed_selection)
    if route == "web":
        pytest.importorskip("flask")
        from edid_wizard.web.app import create_app
        from tests.web_helpers import authenticated_client, device_delivery

        client = authenticated_client(create_app())
        payload = {**device_delivery(client, monkeypatch, DISPLAY), "method": "firmware"}
        preview = client.post("/api/persist", json={**payload, "confirm": False, "dry_run": True})
        assert preview.status_code == 200 and preview.json["boot_targets"] == ["Linux release 6.18.0-lab"]
        result = client.post("/api/persist", json={**payload, "review_sha256": preview.json["review_sha256"]})
        assert result.status_code == 409 and "boot targets changed" in result.json["error"]
    else:
        if route == "persist-model":
            monkeypatch.setattr(_cli_model, "Paths", lambda: lab.roots)
            original = lab.file.with_name("original.bin")
            original.write_bytes(DISPLAY)
            selector = str(original)
        else:
            selector = PORT
        args = [route, selector, str(lab.file), "--method", "firmware"]
        preview_text, approval_args = review_output(args, capsys)
        assert "Linux release 6.18.0-lab" in preview_text
        assert main([*args, *approval_args]) == 1
        output = capsys.readouterr()
        assert "boot targets changed" in output.out + output.err
    assert lab.image.regenerate_calls == 0 and not lab.image.registered
    assert not lab.loader.args and not lab.loader.installed_with
    assert not lab.roots.journal(PORT).exists() and not lab.roots.record(PORT).exists()
    assert not lab.roots.primary(PORT, "firmware")[0].exists()
    assert not list((Path(lab.roots.state) / "backups").glob("*.json"))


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
