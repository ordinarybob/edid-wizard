"""Cross-command checks for EDID file delivery, launcher and live override controls."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import webbrowser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from edid_wizard import cli, system
from edid_wizard._cli_files import encode_output
from edid_wizard.interchange import EXPORT_FORMATS, load_edid
from edid_wizard.parser import parse_edid
from tests.persist_lab import DISPLAY, PORT, display_variant
from tests.test_cru_interchange_parity import _DTD, _cta, _dat, _edid, _nested, _reg
from tests.test_cta_records import _cta as _cta_with_dtd


@pytest.fixture()
def source(tmp_path):
    path = tmp_path / "source.bin"
    path.write_bytes(DISPLAY)
    return str(path)


@pytest.fixture()
def target(tmp_path):
    return str(tmp_path / "new.bin")


def as_json(capsys):
    def reject(value):
        pytest.fail(f"Unexpected non-finite number {value}")

    return json.loads(capsys.readouterr().out, parse_constant=reject)


def test_inspect_explains_effective_extension_count_without_changing_the_base_count(tmp_path, capsys):
    target = tmp_path / "two-extensions.bin"
    target.write_bytes(_edid(_cta("e2 78 02"), _cta("41 04"), count=1))
    assert cli.main(["inspect", str(target)]) == 0
    report = capsys.readouterr().out
    assert "Extension count: 1\nChecksum:" in report
    assert "Effective extension count (HF-EEODB): 2" in report
    assert cli.main(["inspect", str(target), "--json"]) == 0
    document = as_json(capsys)
    assert document["base"]["extension_count"] == 1
    assert document["effective_extension_count"] == document["extension_override"] == 2


def test_inspect_formula_clocks_share_a_physical_slot(tmp_path, capsys):
    from edid_wizard.layout import encode_displayid
    from tests.test_delivery import _with_displayid

    target = tmp_path / "two-rates.bin"
    target.write_bytes(_with_displayid(encode_displayid(0x2A, 0x20, bytes.fromhex("12 7f07 3704 3b 00 01"))))
    assert cli.main(["inspect", str(target)]) == 0
    report = capsys.readouterr().out
    assert "Record 1 · Slot 1" in report and "59.940 Hz at 131.868 MHz" in report
    assert "300 µs requested, 303.030 µs calculated" in report
    assert cli.main(["inspect", str(target), "--json"]) == 0
    base, formula = as_json(capsys)["modes"]
    assert not {"fractional_signal", "requested_vblank_us", "formula_summary"}.intersection(base)
    assert formula["signal"]["pixel_clock_khz"] == 132000
    assert formula["fractional_signal"]["pixel_clock_khz"] == 131868
    assert formula["requested_vblank_us"] == 300 and formula["formula_summary"] in report


def test_catalog_matches_editor_and_exposes_formats(capsys):
    assert cli.main(["catalog", "--json"]) == 0
    result = as_json(capsys)
    assert "set_base_features" in result["operations"]
    assert "gamma" in result["operations"]["set_base_features"]["params"]
    assert "video_formats" in result
    assert result["export_formats"] == list(EXPORT_FORMATS)
    assert "exe" in result["import_formats"] and "exe" not in result["export_formats"]
    assert "cvt-rb2" in result["timing_methods"]


@pytest.mark.parametrize("encoding", EXPORT_FORMATS)
def test_plan_order_and_exact_roundtrip_for_every_encoding(source, target, tmp_path, capsys, encoding):
    plan = tmp_path / "edits.json"
    plan.write_text(json.dumps([
        {"type": "set_base_features", "params": {"gamma": value}} for value in (2.4, 2.3)
    ]))
    command = ["modify", source, "-o", target, "--plan", str(plan), "--output-format", encoding, "--json"]
    assert cli.main([*command, "--dry-run"]) == 0
    preview = as_json(capsys)
    assert not preview["written"] and preview["changed"] and not Path(target).exists()
    assert cli.main([*command, "--yes"]) == 0
    saved = as_json(capsys)
    assert saved["written"] and saved["can_activate"]
    assert saved["output_bytes"] == Path(target).stat().st_size
    candidate = load_edid(target, encoding)
    assert saved["sha256"] == preview["sha256"] == hashlib.sha256(candidate).hexdigest()
    assert parse_edid(candidate).base.features.gamma == 2.3
    assert load_edid(source) == DISPLAY
    assert cli.main(["inspect", target, "--input-format", encoding, "--json"]) == 0
    report = as_json(capsys)
    assert report["sha256"] == saved["sha256"]
    assert len(report["extensions"]) == 3 and report["modes"]
    assert cli.main(["validate", target, "--input-format", encoding, "--original", source, "--json"]) == 0
    assert as_json(capsys)["ok"]
    assert cli.main(["diff", source, target, "--json"]) == 0
    diff = as_json(capsys)
    assert not diff["identical"]
    assert {int(entry["offset"], 0) for entry in diff["byte_changes"]} == {23, 127}
    assert diff["total_byte_changes"] == 2


@pytest.mark.parametrize("plan", [
    "{", "null", '[{"type":"set_model_code","type":"set_serial_number"}]',
    '[{"type":"set_base_features","params":{"gamma":NaN}}]',
    '[{"type":"set_base_features","params":{"gamma":1e400}}]',
    '[{"type":"set_model_code","params":{"model_code":true}}]',
    '[{"type":"set_model_code","params":{"model_code":1}},{"type":"no_such_operation"}]',
    '[{"type":"set_base_features","params":{"unknown":1}}]',
    '[{"type":"set_base_features","params":{"gamma":2.4,"gamma":2.2}}]',
    '[{"type":"set_base_features","params":null}]',
    "[]" * 524289,
], ids=["syntax", "null", "duplicate", "nan", "infinite", "bool", "later", "unknown", "nested", "params", "large"])
def test_invalid_plan_never_publishes_an_earlier_step(source, target, monkeypatch, plan, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO(plan))
    assert cli.main(["modify", source, "-o", target, "--plan", "-", "--json", "--yes"]) != 0
    assert "error" in as_json(capsys)
    assert not Path(target).exists()
    assert Path(source).read_bytes() == DISPLAY


@pytest.mark.parametrize("flag", [
    ["--gamma", "2.4"], ["--extension", "2"], ["--target", "base"], ["--method", "cvt-rb2"],
    ["--interlaced"], ["--video-optimized"], ["--profile", "0"], ["--format-flags", "0x00"],
])
def test_legacy_flags_cannot_mix_with_plan(source, target, flag, monkeypatch, capsys):
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))
    assert cli.main(["modify", source, "-o", target, "--plan", "-", "--yes", *flag]) == 64
    assert "--plan cannot be combined" in capsys.readouterr().err
    assert not Path(target).exists()


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_copy_extensions_previews_sparse_slots_and_preserves_receiver(tmp_path, target, capsys, fmt):
    local = _cta("42 04 10 65 03 0c 00 10 00")
    incoming = _cta("41 10 65 03 0c 00 30 00")
    middle = _cta("41 1f")
    last = _cta("41 13")
    original = _edid(local, middle, _cta("42 01 13"))
    expected = _edid(_cta("41 10 65 03 0c 00 10 00"), middle, last)
    source = tmp_path / "receiver.bin"
    source.write_bytes(original)
    donor = tmp_path / ("extensions." + fmt)
    if fmt == "inf":
        rows = _reg(3, last) + b"\n" + _reg(1, incoming)
    else:
        table = _dat(_edid(incoming, middle, last)).splitlines(keepends=True)
        rows = b"".join(row for row in table if b"|" not in row or int(row.split(b"|")[0], 16) // 128 in (1, 3))
    donor.write_bytes(rows)
    args = ["modify", str(source), "--copy-extensions", str(donor), "-o", target, "--output-format", "dat"]
    assert cli.main([*args, "--dry-run"]) == 0
    notice = capsys.readouterr().out
    assert "Copied extension blocks 1, 3" in notice and "cannot identify the source display" in notice
    assert cli.main([*args, "--dry-run", "--json"]) == 0
    preview = as_json(capsys)
    assert not preview["written"] and preview["copied_blocks"] == [1, 3]
    assert preview["sha256"] == hashlib.sha256(expected).hexdigest()
    assert not Path(target).exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    result = as_json(capsys)
    assert result["written"] and result["copied_blocks"] == [1, 3] and "restored_blocks" not in result
    assert load_edid(target, "dat") == expected and result["sha256"] == preview["sha256"]
    assert donor.read_bytes() == rows and source.read_bytes() == original


@pytest.mark.parametrize("single", [False, True], ids=["copy-extensions", "copy-inf-extension"])
def test_cli_indexed_copy_reports_direct_and_embedded_timing_updates(tmp_path, target, capsys, single):
    before = _edid(_cta(""), _cta_with_dtd("e3 0d 81 83", tail=_DTD * 2), _nested("e2 08 83"))
    incoming = _cta_with_dtd(tail=_DTD)
    expected = _edid(incoming, _cta_with_dtd("e3 0d 81 84", tail=_DTD * 2), _nested("e2 08 84"))
    source, donor = tmp_path / "receiver.bin", tmp_path / "one.inf"
    source.write_bytes(before)
    donor.write_bytes(_reg(1, incoming))
    mode = ["--copy-inf-extension", str(donor), "1"] if single else ["--copy-extensions", str(donor)]
    args = ["modify", str(source), *mode, "--draft", "-o", target]
    assert cli.main([*args, "--dry-run"]) == 0
    summary = capsys.readouterr().out
    assert f"Copied extension block 1 from {donor}" in summary
    assert "Updated timing references in blocks 2, 3" in summary and not Path(target).exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    report = as_json(capsys)
    assert report["copied_blocks"] == [1] and report["relinked_blocks"] == [2, 3]
    assert Path(target).read_bytes() == expected and source.read_bytes() == before


def test_copy_extensions_reports_a_localized_noop(tmp_path, target, capsys):
    original = _edid(_cta("41 10 65 03 0c 00 10 00"))
    source = tmp_path / "receiver.bin"
    donor = tmp_path / "one.inf"
    source.write_bytes(original)
    donor.write_bytes(_reg(1, _cta("41 10 65 03 0c 00 30 00")))
    args = ["modify", str(source), "--copy-extensions", str(donor), "-o", target, "--dry-run"]
    assert cli.main(args) == 0
    assert "Copied extension block 1" in capsys.readouterr().out
    assert cli.main([*args, "--json"]) == 0
    result = as_json(capsys)
    assert result["copied_blocks"] == [1] and not result["changed"] and not result["written"]
    assert result["relinked_blocks"] == []
    assert result["sha256"] == hashlib.sha256(original).hexdigest() and not Path(target).exists()


@pytest.mark.parametrize("other", [
    ["--gamma", "2.3"], ["--plan", "-"], ["--copy-resolutions", "donor"], ["--copy-inf-extension", "row", "2"],
    ["--copy-extensions", "second"], ["--resolve-defaults", "override"], ["--match-descriptors"],
])
def test_copy_extensions_is_an_exclusive_action(source, target, other, capsys):
    args = ["modify", source, "--copy-extensions", "first", "-o", target, "--yes", "--json"]
    if other == ["--copy-extensions", "second"]:
        with pytest.raises(SystemExit) as exc:
            cli.main([*args, *other])
        assert exc.value.code == 2
        assert "Supply a single --copy-extensions value" in capsys.readouterr().err
    else:
        assert cli.main([*args, *other]) == 64
        assert "--copy-extensions" in as_json(capsys)["error"]
    assert not Path(target).exists()


def test_copy_extensions_invalid_later_slot_never_writes_even_a_draft(tmp_path, target, capsys):
    source = tmp_path / "receiver.bin"
    source.write_bytes(_edid(_cta("42 04 10"), _cta("41 01")))
    donor = tmp_path / "mixed.inf"
    donor.write_bytes(_reg(1, _cta("41 10")) + b"\n" + _reg(3, _cta("41 01")))
    for flags in (["--copy-extensions", str(donor)], ["--copy-inf-extension", str(donor), "1"]):
        assert cli.main(["modify", str(source), *flags, "-o", target, "--confirm", "--json", "--draft"]) == 65
        assert "error" in as_json(capsys) and not Path(target).exists()


@pytest.mark.parametrize("encoding", ["dat", "txt", "csv"])
def test_default_extension_previews_both_digests_and_resolves_exactly(source, tmp_path, capsys, encoding):
    plan = tmp_path / "gamma.json"
    plan.write_text('[{"type":"set_base_features","params":{"gamma":2.3}}]')
    partial = tmp_path / f"cru.{encoding}"
    desired = display_variant(130)
    slots = desired[:128] + bytes(128) + desired[256:384]
    if encoding == "dat":
        expected = _dat(slots)
    else:
        stride, sep = (16, " ") if encoding == "txt" else (128, ",")
        expected = b"".join(
            slots[i:i + stride].hex(sep).upper().encode("ascii") + b"\r\n"
            for i in range(0, len(slots), stride)
        )
    message = f"Partial CRU {encoding.upper()}"
    args = ["modify", source, "--plan", str(plan), "-o", str(partial), "--output-format", encoding,
            "--default-extension", "3", "--default-extension", "1"]
    assert cli.main([*args, "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "CRU default extensions 1, 3" in output and message in output
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, action, "--json"]) == 0
        info = as_json(capsys)
        assert info["default_extensions"] == [1, 3] and info["resolved_can_activate"]
        assert info["valid_export"] and not info["can_activate"] and message in info["activation_errors"][0]
        assert info["written"] == partial.exists() == (action == "--confirm")
        assert info["output_sha256"] == hashlib.sha256(expected).hexdigest()
        assert info["sha256"] == hashlib.sha256(desired).hexdigest()
    assert partial.read_bytes() == expected
    final = tmp_path / "resolved.bin"
    assert cli.main(["modify", source, "--resolve-defaults", str(partial), "-o", str(final), "--yes", "--json"]) == 0
    assert as_json(capsys)["restored_blocks"] == [1, 3]
    assert final.read_bytes() == desired and Path(source).read_bytes() == DISPLAY
    assert cli.main(["validate", str(partial), "--json"]) != 0
    assert not as_json(capsys)["ok"]


@pytest.mark.parametrize("options", [
    [], ["--output-format", "bin"], ["--output-format", "hex"],
    ["--output-format", "inf", "--draft"], ["--output-format", "txt", "--draft"],
    ["--output-format", "dat", "--draft"],
    ["--output-format", "dat", "--default-extension", "3"],
    ["--output-format", "dat", "--default-extension", "4"],
    ["--output-format", "dat", "--default-extension", "0"],
    ["--output-format", "dat", "--default-extension", "1.0"],
    ["--output-format", "dat", "--default-extension", "+1"],
    ["--output-format", "dat", "--resolve-defaults", "partial.dat"],
])
def test_default_extension_invalid_request_never_writes(source, target, tmp_path, capsys, options):
    backup = tmp_path / "backups"
    args = ["modify", source, "-o", target, "--default-extension", "3", "--backup", "--backup-dir", str(backup)]
    for action in ("--dry-run", "--yes"):
        assert cli.main([*args, *options, action, "--json"]) != 0
        assert as_json(capsys)["error"]
        assert not Path(target).exists() and not backup.exists()


def test_resolve_defaults_reports_provenance_and_preserves_both_inputs(tmp_path, target, capsys):
    original = tmp_path / "original.dat"
    original.write_bytes(encode_output(DISPLAY, "dat"))
    expected = display_variant(130)
    override = tmp_path / "partial.inf"
    # CRU omits the block map and trailing DisplayID row when both use display defaults.
    partial = b"".join(
        line for line in encode_output(expected, "inf").splitlines(keepends=True)
        if not line.startswith((b'HKR,EDID_OVERRIDE,"1",', b'HKR,EDID_OVERRIDE,"3",'))
    )
    override.write_bytes(partial)
    args = [
        "modify", str(original), "--input-format", "dat", "--resolve-defaults", str(override),
        "-o", target, "--output-format", "csv", "--backup", "--backup-dir", str(tmp_path / "backups"),
    ]
    assert cli.main([*args, "--dry-run"]) == 0
    assert "Restored extension blocks 1, 3" in capsys.readouterr().out
    assert cli.main([*args, "--dry-run", "--json"]) == 0
    preview = as_json(capsys)
    assert preview["restored_blocks"] == [1, 3] and not preview["written"]
    assert not Path(target).exists() and not (tmp_path / "backups").exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    saved = as_json(capsys)
    assert saved["restored_blocks"] == [1, 3] and saved["written"] and saved["can_activate"]
    assert saved["sha256"] == preview["sha256"] == hashlib.sha256(expected).hexdigest()
    assert load_edid(target, "csv") == expected
    assert Path(saved["backup_path"]).read_bytes() == load_edid(original) == DISPLAY
    assert override.read_bytes() == partial


@pytest.mark.parametrize("other", [
    ["--gamma", "2.3"], ["--serial", "0"], ["--plan", "-"], ["--copy-resolutions", "source"],
    ["--match-descriptors"], ["--resolve-defaults", "second"],
])
def test_resolve_defaults_is_an_exclusive_action(source, target, other, capsys):
    args = ["modify", source, "--resolve-defaults", "first", "-o", target, "--yes", "--json"]
    if other == ["--resolve-defaults", "second"]:
        with pytest.raises(SystemExit) as exc:
            cli.main([*args, *other])
        assert exc.value.code == 2
        assert "Supply a single --resolve-defaults value" in capsys.readouterr().err
    else:
        assert cli.main([*args, *other]) == 64
        assert "--resolve-defaults" in as_json(capsys)["error"]
    assert not Path(target).exists()


def test_resolving_defaults_does_not_grant_new_hardware_limits(source, target, tmp_path, capsys):
    # A real change in the supplied CTA block must not become the validation baseline.
    changed = bytearray(DISPLAY)
    changed[341] = 31  # HDMI Forum DSC maximum chunk size of 32 KiB
    changed[383] = -sum(changed[256:383]) & 255
    override = tmp_path / "partial.bin"
    override.write_bytes(changed[:128] + bytes(128) + changed[256:])
    args = ["modify", source, "--resolve-defaults", str(override), "-o", target, "--confirm", "--json"]
    assert cli.main(args) == 65
    assert "DSC chunk" in as_json(capsys)["error"]
    assert not Path(target).exists()
    assert cli.main([*args, "--draft"]) == 0
    result = as_json(capsys)
    assert result["restored_blocks"] == [1] and result["draft"] and not result["can_activate"]
    assert Path(target).read_bytes() == changed


@pytest.mark.parametrize("flag", [
    ["--extension", "2"], ["--target", "base"], ["--method", "cvt-rb2"], ["--interlaced"],
    ["--video-optimized"], ["--profile", "0"], ["--format-flags", "0"], ["--format-code-extension", "11"],
    ["--bit-depths", "16"], ["--bitrate", "128"], ["--level", "1"], ["--backup-dir", "other"],
])
def test_orphan_options_cannot_be_silently_ignored(source, target, flag):
    assert cli.main(["modify", source, "-o", target, "--yes", *flag]) != 0
    assert not Path(target).exists()


def test_audio_channels_none_and_codec_flags_are_typed(source, target):
    from edid_wizard.modifier import dispatch

    handler = next(spec for spec in dispatch.iter_modifier_specs() if spec.name == "add_audio_format")
    args = cli.build_parser().parse_args([
        "modify", source, "-o", target, "--add-audio", "15", "none", "44.1,48",
        "--format-code-extension", "11", "--level", "1", "--profile", "2", "--format-flags", "0x08",
    ])
    values = handler.cli_apply(args, parse_edid(DISPLAY))
    assert values["channels"] is None and values["sample_rates_khz"] == [44.1, 48.0]
    assert values["format_code_extension"] == 11
    assert (values["level"], values["profile"], values["format_flags"]) == (1, 2, 8)


def test_explicit_displayid_target_and_physical_section(source, target, tmp_path):
    destination = str(tmp_path / "restored.bin")
    args = ["--target", "displayid", "--extension", "3", "--draft", "--confirm"]
    assert cli.main(["modify", source, "-o", target, "--add-resolution", "1920x1080@60", *args]) == 0
    parsed = parse_edid(load_edid(target))
    assert parsed.raw[:384] == DISPLAY[:384]
    assert len(parsed.displayid.timings) == len(parse_edid(DISPLAY).displayid.timings) + 1
    last = len(parsed.displayid.timings) - 1
    assert cli.main(["modify", target, "-o", destination, "--remove-dtd", str(last), *args]) == 0
    assert load_edid(destination) == DISPLAY


def test_ordinary_export_cannot_inflate_device_limits_even_with_yes(source, target, monkeypatch, capsys):
    args = ["modify", source, "-o", target, "--dsc-max-chunk", "32", "--yes", "--json"]
    assert cli.main(args) != 0
    assert "exceeds" in as_json(capsys)["error"]
    assert not Path(target).exists()
    assert cli.main([*args, "--draft"]) == 0
    draft = as_json(capsys)
    assert draft["draft"] and draft["written"] and not draft["can_activate"]
    assert draft["activation_errors"][0].startswith("OFFLINE DRAFT")
    assert any("exceeds" in issue for issue in draft["activation_errors"][1:])
    monkeypatch.setattr(system, "read_edid_from_drm", lambda c: DISPLAY)
    assert cli.main(["validate", target, "--connector", PORT, "--json"]) == 1
    assert not as_json(capsys)["ok"]
    assert cli.main(["write", PORT, target, "--dry-run"]) != 0
    assert cli.main(["persist", PORT, target, "--dry-run"]) != 0


@pytest.mark.parametrize("flag", ["--conf", "--ye", "--dra", "--dry"])
def test_abbreviations_cannot_authorize_output(source, target, flag):
    with pytest.raises(SystemExit):
        cli.main(["modify", source, "-o", target, flag])
    assert not Path(target).exists()


def test_modify_checks_backup_directory_before_preview_or_write(source, target, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    occupied = tmp_path / ".edid-wizard"
    occupied.write_bytes(b"occupied")
    args = ["modify", source, "-o", target, "--gamma", "2.4", "--backup", "--json"]
    for directory in (None, str(occupied), str(occupied / "child"), ""):
        extra = [] if directory is None else ["--backup-dir", directory]
        for action in ("--dry-run", "--confirm"):
            assert cli.main([*args, *extra, action]) == 64
            assert "backup" in as_json(capsys)["error"].lower()
            assert not Path(target).exists()
            assert occupied.read_bytes() == b"occupied" and Path(source).read_bytes() == DISPLAY


def test_backup_restore_preserve_exact_bytes_and_never_clobber_existing(source, target, tmp_path, capsys):
    store = tmp_path / "backups"
    args = ["modify", source, "-o", target, "--gamma", "2.4", "--backup", "--backup-dir", str(store)]
    assert cli.main([*args, "--dry-run"]) == 0
    assert not store.exists()
    capsys.readouterr()
    assert cli.main([*args, "--yes", "--json"]) == 0
    backup = as_json(capsys)["backup_path"]
    assert Path(backup).read_bytes() == DISPLAY
    changed = Path(target).read_bytes()
    assert changed != DISPLAY
    assert cli.main(["restore", backup, "-o", target, "--confirm"]) != 0
    assert Path(target).read_bytes() == changed
    copy = tmp_path / "copy.bin"
    assert cli.main(["restore", backup, "-o", str(copy), "--confirm"]) == 0
    assert copy.read_bytes() == DISPLAY


@pytest.mark.parametrize("kind", ["source", "alias", "other"])
def test_existing_files_never_replaced(source, target, kind):
    path = Path(source) if kind == "source" else Path(target)
    if kind == "alias":
        path.hardlink_to(source)
    elif kind == "other":
        path.write_bytes(b"unrelated")
    original = path.read_bytes()
    assert cli.main(["modify", source, "--gamma", "2.3", "-o", str(path), "--confirm"]) != 0
    assert path.read_bytes() == original and Path(source).read_bytes() == DISPLAY


def test_failed_conversion_never_publishes_corrupt_bytes(monkeypatch):
    monkeypatch.setattr("edid_wizard._cli_files.export_edid", lambda data, encoding: display_variant())
    with pytest.raises(ValueError, match="did not preserve"):
        encode_output(DISPLAY, "bin")


def test_read_all_uses_distinct_names_and_prechecks_destinations(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "read_all_edids", lambda **kw: {PORT: DISPLAY, "card0-DP-1": DISPLAY})
    first, last = tmp_path / "card0-DP-1.bin", tmp_path / f"{PORT}.bin"
    last.write_bytes(b"keep")
    assert cli.main(["read-all", "--format", "binary", "-o", str(tmp_path)]) != 0
    assert not first.exists() and last.read_bytes() == b"keep"
    assert cli.main(["read-all", "--format", "binary"]) != 0


def test_live_staging_and_recovery_are_bound_to_the_exact_snapshot(source, target, tmp_path, monkeypatch, capsys):
    backup = tmp_path / "saved display.bin"
    snapshot = system.OverrideSnapshot(PORT, DISPLAY, display_variant(), backup, DISPLAY)
    monkeypatch.setattr(system, "require_root", lambda operation: None)
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: DISPLAY)
    monkeypatch.setattr(system, "override_status", lambda connector: system.OverrideStatus(True, DISPLAY, None))
    write = Mock(return_value=snapshot)
    reset = Mock(return_value=snapshot)
    restore = Mock()
    load = Mock(return_value=snapshot)
    monkeypatch.setattr(system, "write_edid_to_drm", write)
    monkeypatch.setattr(system, "reset_override", reset)
    monkeypatch.setattr(system, "load_override_snapshot", load)
    monkeypatch.setattr(system, "restore_override", restore)
    warning = "Linux may report the new EDID immediately."
    with pytest.raises(SystemExit) as help_exit:
        cli.build_parser().parse_args(["write", "--help"])
    assert help_exit.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert warning in help_text and "one mode scan even if the EDID already matches" in help_text
    assert cli.main(["write", PORT, source, "--grace", "30", "--dry-run"]) == 0
    live = capsys.readouterr().out
    assert "one mode scan" in live and "without another scan" in live and warning not in live
    assert cli.main(["write", PORT, source, "--stage", "--dry-run"]) == 0
    write.assert_not_called()
    preview = capsys.readouterr().out
    assert warning in preview and "skips the mode scan" in preview
    assert cli.main(["write", PORT, source, "--stage", "--confirm", "--backup-dir", str(tmp_path)]) == 0
    write.assert_called_once_with(PORT, DISPLAY, activate=False, confirm=True,
                                  backup_dir=str(tmp_path), expected_original=DISPLAY, expected_override=None)
    staged = capsys.readouterr().out
    assert warning in staged and "Check the picture" in staged and f"override-status {PORT}" in staged
    with pytest.raises(SystemExit) as undo_help:
        cli.build_parser().parse_args(["restore-override", "--help"])
    assert undo_help.value.code == 0
    assert "scans again without rewriting matching bytes" in " ".join(capsys.readouterr().out.split())
    assert cli.main(["restore-override", str(backup)]) != 0
    load.assert_not_called()
    assert cli.main(["restore-override", str(backup), "--confirm", "--activate"]) == 0
    restore.assert_called_once_with(snapshot, confirm=True, activate=True)
    assert "Linux reports the previous EDID" in capsys.readouterr().out
    assert cli.main(["clear-override", PORT]) != 0
    reset.assert_not_called()
    monkeypatch.setattr(system, "override_status", lambda connector: system.OverrideStatus(True, DISPLAY, DISPLAY))
    assert cli.main(["clear-override", PORT, "--confirm"]) == 0
    reset.assert_called_once_with(
        PORT, confirm=True, backup_dir=None, expected_original=DISPLAY, expected_override=DISPLAY,
    )
    assert cli.main(["read", PORT, "-o", target, "--confirm"]) == 0
    assert Path(target).read_bytes() == DISPLAY


@pytest.mark.parametrize("override", [None, DISPLAY, display_variant()])
def test_override_status_never_prints_edid_bytes(override, monkeypatch, capsys):
    status = system.OverrideStatus(True, DISPLAY, override)
    monkeypatch.setattr(system, "override_status", lambda connector, *, allow_empty: status)
    assert cli.main(["override-status", PORT, "--json"]) == 0
    result = as_json(capsys)
    assert result["active"] is (override == DISPLAY)
    assert result["edid_sha256"] == hashlib.sha256(DISPLAY).hexdigest()
    assert DISPLAY.hex() not in json.dumps(result)
    assert cli.main(["override-status", PORT]) == 0
    output = capsys.readouterr().out
    assert ("Check the picture separately" in output) is (override == DISPLAY)
    assert DISPLAY.hex() not in output


@pytest.fixture()
def server(monkeypatch):
    """Model the GUI dependencies without importing Flask or opening a socket."""
    monkeypatch.setattr(cli.os, "geteuid", lambda: 1000, raising=False)
    events = []
    app = SimpleNamespace(
        config={}, extensions={"edid_wizard_trials": SimpleNamespace(shutdown=lambda: events.append("settled"))},
    )
    handler = object()

    def bind(host, port, target, *, threaded, request_handler):
        assert host == "127.0.0.1" and port == 0 and threaded
        assert target is app and app.config["EDID_WIZARD_AUTH_TOKEN"]
        assert request_handler is handler
        events.append("bind")
        return SimpleNamespace(
            server_port=5051, serve_forever=lambda: events.append("serve"), server_close=lambda: events.append("close"),
        )

    def open_browser(url):
        assert events == ["bind"] and app.config["EDID_WIZARD_PORT"] == 5051
        assert app.config["SESSION_COOKIE_NAME"] == "edid_wizard_session_5051"
        events.append(url)
        return True

    monkeypatch.setitem(sys.modules, "werkzeug.serving", SimpleNamespace(make_server=bind))
    monkeypatch.setitem(sys.modules, "edid_wizard.web.app", SimpleNamespace(
        create_app=lambda: app, LocalRequestHandler=handler,
    ))
    monkeypatch.delenv("EDID_WIZARD_NO_AUTH", raising=False)
    monkeypatch.setattr(webbrowser, "open", open_browser)
    return events, app


@pytest.mark.parametrize("token", [None, "a private launch token containing :/?#%&="])
def test_gui_binds_loopback_before_launch_and_never_logs_token(server, capsys, token):
    events, app = server
    args = ["gui", "--port", "0"]
    if token:
        args.extend(["--auth-token", token])
    assert cli.main(args) == 0
    assert events[0] == "bind" and events[2:] == ["serve", "close", "settled"]
    launch = urlsplit(events[1])
    assert not launch.query and launch.hostname == "127.0.0.1" and launch.port == 5051
    secret = app.config["EDID_WIZARD_AUTH_TOKEN"]
    assert len(secret) >= 32 and (token is None or secret == token)
    assert parse_qs(launch.fragment) == {"token": [secret]}
    captured = capsys.readouterr()
    assert secret not in captured.err + captured.out


def test_gui_rejects_insecure_modes_before_bind(server, monkeypatch):
    events, _ = server
    for flags in (["--insecure-no-auth"], ["--auth-token", "weak"], ["--port", "-1"], ["--port", "65536"]):
        assert cli.main(["gui", *flags]) != 0
    monkeypatch.setenv("EDID_WIZARD_NO_AUTH", "1")
    assert cli.main(["gui"]) != 0
    assert not events


def test_gui_does_not_open_browser_when_binding_fails(server, monkeypatch):
    events, _ = server
    monkeypatch.setattr(sys.modules["werkzeug.serving"], "make_server", Mock(side_effect=SystemExit(1)))
    assert cli.main(["gui", "--port", "0"]) != 0
    assert not events


def test_gui_browser_failure_closes_server_and_hides_secret_from_logs(server, monkeypatch, capsys):
    events, app = server
    monkeypatch.setattr(webbrowser, "open", Mock(return_value=False))
    assert cli.main(["gui", "--port", "0"]) != 0
    assert events == ["bind", "close", "settled"]
    assert app.config["EDID_WIZARD_AUTH_TOKEN"] not in capsys.readouterr().err


def test_validate_file_has_no_independent_baseline(source, tmp_path, monkeypatch, capsys):
    read = Mock(side_effect=OSError("Display unavailable"))
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    args = ["validate", source]
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "PASS - File export checks only. No independent baseline" in output and "Warning:" in output
    assert cli.main([*args, "--json"]) == 0
    result = as_json(capsys)
    assert result["ok"] and result["scope"] == "file" and result["target"] is None and result["warnings"]
    assert "new_warnings" not in result and "existing_warnings" not in result
    read.assert_not_called()

    for scope, value in (("original", str(tmp_path / "missing.bin")), ("connector", PORT)):
        assert cli.main([*args, "--" + scope, value, "--json"]) == 1
        failed = as_json(capsys)
        assert not failed["ok"] and failed["scope"] == scope and failed["target"] == value and failed["issues"]
        assert failed["warnings"] == result["warnings"]
        assert "new_warnings" not in failed and "existing_warnings" not in failed
    read.assert_called_once_with(PORT)


def test_validation_and_serial_help_describe_scope(capsys):
    for command, phrases in (
        ("validate", ("its own baseline", "new warnings", "does not certify standards compliance", "without writing")),
        ("modify", ("numeric EDID serial", "text descriptors and extension identifiers", "offline draft")),
    ):
        with pytest.raises(SystemExit) as exit_info:
            cli.build_parser().parse_args([command, "--help"])
        assert exit_info.value.code == 0
        help_text = " ".join(capsys.readouterr().out.split())
        for phrase in phrases:
            assert phrase in help_text


def test_explicit_draft_never_reports_activation_even_for_a_compatible_edit(source, target, capsys):
    args = ["modify", source, "-o", target, "--gamma", "2.3"]
    assert cli.main([*args, "--dry-run", "--json"]) == 0
    normal = as_json(capsys)
    assert not normal["draft"] and normal["valid_export"] and normal["can_activate"]
    assert cli.main([*args, "--dry-run", "--draft"]) == 0
    preview = capsys.readouterr().out
    assert preview.count("OFFLINE DRAFT") == 1
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, action, "--draft", "--json"]) == 0
        draft = as_json(capsys)
        assert draft["draft"] and draft["valid_export"] and not draft["can_activate"]
        reason, = draft["activation_errors"]
        assert reason.startswith("OFFLINE DRAFT") and reason in preview
        assert draft["sha256"] == normal["sha256"]
        assert draft["written"] == Path(target).exists() == (action == "--confirm")
    assert Path(target).read_bytes() == display_variant(130)
    assert Path(source).read_bytes() == DISPLAY
