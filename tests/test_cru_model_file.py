"""Portable model profiles are only data. Each recipient still needs a fresh review."""

import json
import os
import stat
from pathlib import Path

import pytest

from edid_wizard import _cli_model, interchange, system
from edid_wizard.cli import main
from edid_wizard.interchange import export_edid
from edid_wizard.modifier import set_base_features, set_monitor_name
from edid_wizard.parser import parse_edid
from edid_wizard.persist._state import digest, read_installation
from tests import test_cli_model as model
from tests.persist_lab import PORT
from tests.test_cli_model import SECOND, _panel, _panel_with_slots, _review
from tests.test_cru_interchange_parity import _cta, _reg

room = model.room


def _profile(original, candidate, defaults=()):
    return {
        "format": "edid-wizard-model-v1", "original_hex": original.hex(), "candidate_hex": candidate.hex(),
        "default_extensions": list(defaults),
    }


def _export(lab, target, *flags):
    return ["export-model", str(lab.original), str(lab.candidate), "-o", str(target), *flags]


def _forbid(*args, **kwargs):
    pytest.fail("An offline operation or rejected profile reached display discovery or installation")


def _offline_profile():
    original = _panel_with_slots()
    candidate = _panel_with_slots(reduced=True)
    wire = json.dumps(_profile(original, candidate, (2, 3))).encode()
    info = {
        "model": "ACM1234", "original_sha256": digest(original), "candidate_sha256": digest(candidate),
        "default_extensions": [2, 3],
    }
    return original, candidate, wire, info


def test_open_document_recognizes_only_checked_profiles_in_auto_mode():
    original, candidate, wire, info = _offline_profile()
    assert interchange.open_document(b" \r\n\t" + wire) == (candidate, info)
    assert interchange.open_document(candidate) == (candidate, None)
    assert interchange.open_document(export_edid(original, "dat"), "dat") == (original, None)
    with pytest.raises(ValueError):
        interchange.import_edid(wire)
    for fmt in ("bin", "dat", "inf", "profile"):
        with pytest.raises(ValueError):
            interchange.open_document(wire, fmt)
    for change in (
        {"connector": PORT}, {"default_extensions": [1]}, {"default_extensions": [True]},
        {"candidate_hex": original.hex()}, {"candidate_hex": _panel_with_slots(9, reduced=True).hex()},
        {"original_hex": original[:-1].hex()}, {"format": "edid-wizard-model-v2"},
    ):
        with pytest.raises(ValueError):
            interchange.open_document(json.dumps({**json.loads(wire), **change}).encode())
    with pytest.raises(ValueError):
        interchange.open_document(b'{"format":"edid-wizard-model-v1",' + wire[1:])


def test_cli_reopens_exported_profile_as_an_offline_candidate(room, tmp_path, capsys, monkeypatch):
    for name in ("list_drm_connectors", "read_edid_from_drm", "require_root"):
        monkeypatch.setattr(system, name, _forbid)
    monkeypatch.setattr(_cli_model, "_discover", _forbid)
    original, candidate, _, info = _offline_profile()
    room.original.write_bytes(original)
    room.candidate.write_bytes(candidate)
    path, output = tmp_path / "profile.json", tmp_path / "copy.bin"
    assert main(_export(room, path, "--default-extension", "3", "--default-extension", "2", "--confirm")) == 0
    raw = path.read_bytes()
    capsys.readouterr()
    assert main(["inspect", str(path)]) == 0
    text = capsys.readouterr().out
    assert "ACM1234" in text and "Profile default extensions 2, 3" in text
    assert main(["inspect", str(path), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["model_profile"] == info and report["sha256"] == digest(candidate)
    for first, second, side, same in (
        (path, room.candidate, "first", True), (room.original, path, "second", False),
    ):
        assert main(["diff", str(first), str(second), "--json"]) == 0
        comparison = json.loads(capsys.readouterr().out)
        assert comparison["identical"] is same and comparison[side + "_model_profile"] == info

    assert main(["modify", str(path), "--gamma", "2.3", "-o", str(output), "--dry-run"]) == 0
    summary = capsys.readouterr().out
    assert "Input model profile ACM1234" in summary and "Offline profile edit" in summary
    assert digest(candidate) in summary and not output.exists()
    args = ["modify", str(path), "--gamma", "2.3", "--json", "-o"]
    assert main([*args, str(path), "--confirm"]) != 0
    assert json.loads(capsys.readouterr().out)["error"] and path.read_bytes() == raw
    expected = set_base_features(parse_edid(candidate), gamma=2.3).raw
    for phase in ("--dry-run", "--confirm"):
        assert main([*args, str(output), phase]) == 0
        edit = json.loads(capsys.readouterr().out)
        assert edit["model_profile"] == info and edit["original_sha256"] == digest(candidate)
        assert edit["sha256"] == digest(expected) and not edit["can_activate"]
        assert edit["written"] == output.exists() == (phase == "--confirm")
    assert output.read_bytes() == expected and path.read_bytes() == raw
    assert not Path(room.roots.state).exists() and not room.writes


def test_cli_profile_input_can_reserve_defaults_but_cannot_supply_them(tmp_path, capsys):
    _, candidate, wire, info = _offline_profile()
    profile, partial, indexed = tmp_path / "panel.json", tmp_path / "blank.bin", tmp_path / "rows.inf"
    output = tmp_path / "result.bin"
    profile.write_bytes(wire)
    partial.write_bytes(candidate[:256] + bytes(128) + candidate[384:])
    indexed.write_bytes(_reg(3, candidate[384:]))
    assert interchange.resolve_defaults(candidate, partial.read_bytes()) == (candidate, (2,))
    args = ["modify", str(profile), "--confirm", "--json", "-o", str(output)]
    for action in (
        ["--resolve-defaults", str(partial)],
        ["--copy-resolutions", str(partial), "--resolve-copy-defaults"],
        ["--replace-extensions", str(indexed)],
    ):
        assert main([*args, *action]) == 64
        assert "independent original" in json.loads(capsys.readouterr().out)["error"] and not output.exists()

    omit = ["--output-format", "cru-bin", "--default-extension", "1"]
    assert main([*args, *omit]) == 64
    assert "complete EDID" in json.loads(capsys.readouterr().out)["error"] and not output.exists()
    assert main([*args, *omit, "--cru-template", "--draft"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["model_profile"] == info and report["default_extensions"] == [1]
    assert not report["complete"] and not report["can_activate"]
    assert output.read_bytes() == candidate[:128] + bytes(128) + candidate[256:]
    assert profile.read_bytes() == wire


def test_cli_profile_donor_preserves_the_selected_copy_semantics(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(system, "read_edid_from_drm", _forbid)
    monkeypatch.setattr(_cli_model, "_discover", _forbid)
    _, candidate, wire, info = _offline_profile()
    # Reverse the recipient's last two blocks. The defaults describe model deployment only.
    receiver = _panel_with_slots(9, "20", "1f", "13")
    local, profile = tmp_path / "local.bin", tmp_path / "profile.json"
    local.write_bytes(receiver)
    profile.write_bytes(wire)
    common = ["modify", str(local), "--draft", "--confirm", "--json"]
    copy = ["--copy-resolutions", str(profile)]
    for name, action, expected in (
        ("local", copy, _panel_with_slots(9, "20", reduced=True)),
        ("exact", [*copy, "--cru-file-layout"], receiver[:128] + candidate[128:]),
        ("whole", ["--import-complete", str(profile)], candidate),
    ):
        output = tmp_path / f"{name}-copy.bin"
        assert main([*common, *action, "-o", str(output)]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["donor_model_profile"] == info and report["original_sha256"] == digest(receiver)
        assert not report["can_activate"] and output.read_bytes() == expected
    rejected = tmp_path / "rejected.bin"
    for action in (["--resolve-defaults", str(profile)], [*copy, "--resolve-copy-defaults"]):
        assert main([*common, *action, "-o", str(rejected)]) != 0
        assert json.loads(capsys.readouterr().out)["error"] and not rejected.exists()
    assert profile.read_bytes() == wire and local.read_bytes() == receiver
    profile.write_text(json.dumps({**json.loads(wire), "connector": PORT}))
    assert main([*common, *copy, "-o", str(rejected)]) != 0
    assert json.loads(capsys.readouterr().out)["error"] and not rejected.exists()


def test_export_model_is_private_deterministic_offline_and_exclusive(room, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(_cli_model, "_discover", _forbid)
    monkeypatch.setattr(system, "require_root", _forbid)
    monkeypatch.setattr(system, "list_drm_connectors", _forbid)
    monkeypatch.setattr(system, "read_edid_from_drm", _forbid)
    target = tmp_path / "share.json"
    args = _export(room, target)
    assert main(args) == 64
    assert main([*args, "--confirm", "--dry-run"]) == 64
    assert not target.exists()
    capsys.readouterr()
    assert main([*args, "--dry-run", "--json"]) == 0
    preview = json.loads(capsys.readouterr().out)
    assert not target.exists() and preview["dry_run"] and not preview["written"]
    assert "serial numbers" in preview["warning"] and "review_sha256" not in preview
    assert main([*args, "--confirm", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {**preview, "dry_run": False, "written": True}
    raw = target.read_bytes()
    assert result["output_bytes"] == len(raw) and result["output_sha256"] == digest(raw)
    assert result["original_sha256"] == digest(_panel()) and result["source_sha256"] == digest(_panel(reduced=True))
    assert json.loads(raw) == _profile(_panel(), _panel(reduced=True))
    if os.name == "posix":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600
    other = tmp_path / "other.json"
    assert main([*_export(room, other), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "original monitor data" in out and digest(raw) in out and not other.exists()
    assert main([*_export(room, other), "--confirm"]) == 0
    assert other.read_bytes() == raw
    room.candidate.write_bytes(_panel(gamma=125))
    assert main([*args, "--confirm"]) != 0 and target.read_bytes() == raw
    assert not Path(room.roots.state).exists() and not room.writes


def test_profile_install_and_detached_removal_match_the_separate_edid_reviews(room, tmp_path, capsys):
    path = tmp_path / "screen.json"
    assert main([*_export(room, path), "--confirm"]) == 0
    capsys.readouterr()
    direct, _ = _review(room.install_args, capsys)
    request = ["persist-model", "--profile", str(path), "--json"]
    plan, approval = _review(request, capsys)
    assert plan == direct and plan["mode"] == "atomic group"
    assert main(approval) == 0
    capsys.readouterr()
    for port, expected in ((PORT, _panel(reduced=True)), (SECOND, _panel(2, address="20", reduced=True))):
        record = read_installation(port, room.roots.state)
        assert record.baseline() == room.displays[port] and record.grace and record.primary[0].read_bytes() == expected
    room.displays.clear()
    removal, _ = _review(room.remove_args, capsys)
    room.original.unlink()
    room.candidate.unlink()
    action = ["unpersist-model", "--profile", str(path), "--json"]
    reviewed, approve_removal = _review(action, capsys)
    assert reviewed == removal and len(reviewed["displays"]) == 2
    assert main(approve_removal) == 0
    assert [row["outcome"] for row in json.loads(capsys.readouterr().out)["displays"]] == ["removed", "removed"]
    assert main([*action, "--dry-run"]) == 0
    empty = json.loads(capsys.readouterr().out)
    assert not empty["displays"] and empty["review_sha256"] is None and not room.writes and not room.restores


def test_model_profile_preserves_recipient_default_slots_and_nonbinary_input(room, tmp_path, capsys):
    original, candidate = _panel_with_slots(), _panel_with_slots(reduced=True)
    room.original.write_bytes(original)
    room.candidate.write_bytes(export_edid(candidate, "dat"))
    peers = {PORT: (2, "20", "03", "12"), SECOND: (3, "30", "02", "11")}
    room.displays = {port: _panel_with_slots(*values) for port, values in peers.items()}
    flags = ["--input-format", "dat", "--default-extension", "3", "--default-extension", "2"]
    profile = tmp_path / "partial.json"
    assert main([*_export(room, profile, *flags), "--confirm"]) == 0
    assert "own original extension blocks 2, 3" in capsys.readouterr().out
    assert json.loads(profile.read_bytes()) == _profile(original, candidate, [2, 3])
    direct, _ = _review([*room.install_args, *flags, "--method", "systemd"], capsys)
    args = ["persist-model", "--profile", str(profile), "--method", "systemd", "--json"]
    plan, approve = _review(args, capsys)
    assert plan == direct and plan["default_extensions"] == [2, 3]
    assert main(approve) == 0
    for port, values in peers.items():
        record = read_installation(port, room.roots.state)
        assert record.primary[0].read_bytes() == _panel_with_slots(*values, reduced=True)
        assert record.baseline() == room.displays[port]


@pytest.mark.parametrize("linked", [False, True])
def test_property_only_defaults_preserve_receiver_timings_in_both_model_inputs(room, tmp_path, capsys, linked):
    def rename(raw):
        return set_monitor_name(parse_edid(raw), "Studio panel").raw

    original = _panel_with_slots()
    peer = _panel_with_slots(2, "20", "03", "12", reduced=True)
    if linked:
        # The peer's map selects VIC 16 in its own first block. The donor starts with VIC 4.
        peer = peer[:256] + _cta("e2 0f 01") + peer[384:]
    room.displays = {PORT: original, SECOND: peer}
    room.original.write_bytes(original)
    room.candidate.write_bytes(rename(original))
    target = tmp_path / "rename.json"
    flags = ["--default-extension", "2"]
    assert main([*_export(room, target, *flags), "--confirm"]) == 0
    capsys.readouterr()
    assert main(["persist-model", "--profile", str(target), "--dry-run"]) == 0
    shown = capsys.readouterr().out.splitlines()
    assert "Keep each display's own original extension blocks 2." in shown
    plain, _ = _review(room.install_args, capsys)
    direct, _ = _review([*room.install_args, *flags], capsys)
    profile, approval = _review(["persist-model", "--profile", str(target), "--json"], capsys)
    assert profile == direct and profile["default_extensions"] == [2]
    assert profile["displays"] == plain["displays"] and profile["review_sha256"] != plain["review_sha256"]
    assert main(approval) == 0
    for port, raw in room.displays.items():
        record = read_installation(port, room.roots.state)
        assert record.primary[0].read_bytes() == rename(raw)
        assert record.baseline() == raw


@pytest.mark.parametrize("issue", ["missing", "invalid-map"])
def test_property_only_defaults_require_valid_recipient_slots_in_both_model_inputs(room, tmp_path, capsys, issue):
    original = _panel_with_slots()
    peer = _panel(2, address="20")
    if issue == "invalid-map":
        peer = _panel_with_slots(2, "20")
        peer = peer[:256] + _cta("e2 0f 80") + peer[384:]
    room.displays = {PORT: original, SECOND: peer}
    room.original.write_bytes(original)
    room.candidate.write_bytes(set_monitor_name(parse_edid(original), "Studio panel").raw)
    target = tmp_path / "rename.json"
    flags = ["--default-extension", "2"]
    assert main([*_export(room, target, *flags), "--confirm"]) == 0
    capsys.readouterr()
    for args in ([*room.install_args, *flags], ["persist-model", "--profile", str(target), "--json"]):
        assert main([*args, "--dry-run"]) == 1
        plan = json.loads(capsys.readouterr().out)
        assert not plan["review_sha256"]
        assert [row["outcome"] for row in plan["displays"]] == ["reviewed", "blocked"]
        assert plan["displays"][1]["connector"] == SECOND
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("change", ["candidate", "original", "recipient", "defaults"])
def test_profile_changes_are_rechecked_before_staging(room, tmp_path, capsys, change):
    room.displays = {PORT: _panel_with_slots(), SECOND: _panel_with_slots(2, "20")}
    original, candidate = _panel_with_slots(), _panel_with_slots(reduced=True)
    path = tmp_path / "profile.json"
    contents = _profile(original, candidate, [2])
    path.write_text(json.dumps(contents))
    args = ["persist-model", "--profile", str(path), "--json"]
    _, approval = _review(args, capsys)
    if change == "candidate":
        contents["candidate_hex"] = _panel_with_slots(reduced=True, last="1e").hex()
    elif change == "original":
        contents["original_hex"] = _panel_with_slots(3).hex()
    elif change == "defaults":
        contents["default_extensions"] = [3]
    else:
        room.displays[SECOND] = _panel_with_slots(4, "20")
    path.write_text(json.dumps(contents))
    assert main(approval) != 0 and json.loads(capsys.readouterr().out)["error"]
    assert not Path(room.roots.state).exists() and not room.writes


@pytest.mark.parametrize("command", ["persist-model", "unpersist-model"])
def test_profile_rejects_malformed_data_paths_commands_and_claimed_authority_before_discovery(
    room, tmp_path, capsys, monkeypatch, command,
):
    monkeypatch.setattr(_cli_model, "_discover", _forbid)
    valid = _profile(_panel(), _panel(reduced=True))
    data = json.dumps(valid).encode()
    path = tmp_path / "profile.json"
    request = [command, "--profile", str(path), "--json", "--dry-run"]
    malformed = [
        b"", b"\xff", b"[]", b"{" + b'"format":"other",' + data[1:], b'{"original_hex":NaN}',
        b"[" * 2000 + b"]" * 2000, data + bytes(_cli_model._PROFILE_LIMIT), data + b"{}",
        json.dumps({key: value for key, value in valid.items() if key != "default_extensions"}).encode(),
    ]
    damaged = bytearray(_panel(reduced=True))
    damaged[-1] ^= 1
    for field, values in {
        "format": ["edid-wizard-model-v2", {}],
        "original_hex": [None, str(room.original), "00", "A" * (2 * 32768 + 256)],
        "candidate_hex": [
            True, _panel().hex(), _panel(9).hex(), damaged.hex(), _panel()[:128].hex(), "  " + _panel().hex()[2:],
        ],
        "default_extensions": [False, 1, {}, "1", [0], [True], [2.0], [1], [2, 2], [8], [[1]]],
        "review_sha256": ["a" * 64], "confirm": [True], "command": ["persist-model"], "method": ["systemd"],
        "path": [str(room.candidate)], "connector": [PORT],
    }.items():
        malformed.extend(json.dumps({**valid, field: value}).encode() for value in values)
    for wire in malformed:
        path.write_bytes(wire)
        assert main(request) != 0
        assert json.loads(capsys.readouterr().out)["error"]
    assert not Path(room.roots.state).exists() and not room.writes


def test_model_profile_mode_rejects_ambiguous_inputs_or_unreviewed_changes(room, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(_cli_model, "_discover", _forbid)
    profile = tmp_path / "model.json"
    profile.write_text(json.dumps(_profile(_panel(), _panel(reduced=True))))
    option = ["--profile", str(profile)]
    for command in ("persist-model", "unpersist-model"):
        for flags in ([], [str(room.original), *option]):
            assert main([command, *flags, "--dry-run"]) == 64
        with pytest.raises(SystemExit) as exc:
            main([command, *option, *option, "--dry-run"])
        assert exc.value.code == 2
        assert "Supply a single --profile value" in capsys.readouterr().err
        for flags in ([], ["--confirm"], ["--dry-run", "--confirm"], ["--review-sha256", "a" * 64]):
            assert main([command, *option, *flags]) == 64
    for mixed in (["--default-extension", "1"], ["--input-format", "auto"], ["--input-format", "bin"]):
        assert main(["persist-model", *option, *mixed, "--dry-run"]) == 64
    assert main(["persist-model", str(room.original), "--dry-run"]) == 64
    assert not Path(room.roots.state).exists() and not room.writes


def test_export_model_rejects_invalid_defaults_and_unsafe_or_incomplete_candidates(room, tmp_path):
    output = tmp_path / "invalid.json"
    args = _export(room, output, "--confirm")
    for flags in (["--default-extension", "1"], ["--default-extension", "1"] * 2, ["--default-extension", "2"]):
        assert main([*args, *flags]) != 0
    for invalid in (_panel(), _panel(9, reduced=True), _panel(reduced=True)[:-128]):
        room.candidate.write_bytes(invalid)
        assert main(args) != 0
    assert not output.exists() and not Path(room.roots.state).exists() and not room.writes
