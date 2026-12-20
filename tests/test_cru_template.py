"""Incomplete CRU slot templates must remain distinct from checked default exports."""

import hashlib
import json

import pytest

from edid_wizard import cli, interchange
from edid_wizard.validation import validate_draft
from tests.test_cru_interchange_parity import _DTD, _block, _cru_text, _cta, _edid, _nested, _reg


@pytest.mark.parametrize("fmt", interchange.DEFAULT_EXPORT_FORMATS)
def test_template_packs_existing_and_appended_defaults_then_resolves_exactly(fmt):
    known = _edid(_cta("41 10"), _cta("41 04"))
    original = _edid(_cta("41 13"), _cta("41 04"), _cta("41 10"), _cta("41 04"))
    expected = original[:128] + bytes(128) + known[256:]
    wire = interchange.encode_default_template(known, [4, 1, 3], fmt)
    if fmt == "cru-bin":
        assert wire == expected
    elif fmt == "inf":
        assert [r for r in wire.splitlines() if r.startswith(b"HKR,")] == [
            _reg(0, expected[:128]), _reg(2, expected[256:]),
        ]
    else:
        assert wire == _cru_text(expected, fmt)
    with pytest.raises(ValueError):
        interchange.import_edid(wire)
    assert interchange.resolve_defaults(original, wire) == (original, (1, 3, 4))


@pytest.mark.parametrize("fmt", interchange.DEFAULT_EXPORT_FORMATS)
def test_existing_default_keeps_the_next_edit_and_the_original_count(fmt):
    original = _edid(_cta("41 04"), _cta("41 10"))
    edited = _edid(_cta("41 13"), _cta("41 01"))
    wire = interchange.encode_default_template(edited, [1], fmt, edited_from=original)
    expected = edited[:128] + bytes(128) + edited[256:]
    if fmt == "cru-bin":
        assert wire == expected
    elif fmt == "inf":
        assert [row for row in wire.splitlines() if row.startswith(b"HKR,")] == [
            _reg(0, edited[:128]), _reg(2, edited[256:]),
        ]
    else:
        assert wire == _cru_text(expected, fmt)
    assert interchange.resolve_defaults(original, wire) == (original[:256] + edited[256:], (1,))
    with pytest.raises(ValueError):
        interchange.import_edid(wire)
    with pytest.raises(ValueError, match="cannot be a CRU default"):
        interchange.encode_default_export(original, edited, [1], fmt)


def test_existing_defaults_respect_required_and_optional_map_positions():
    wildcard = _cta("41 10 e1 0f")
    mapping = _block(b"\xf0\x02")
    required = _edid(mapping, wildcard, rev=3)
    wire = interchange.encode_default_template(required, [1], "cru-bin")
    assert wire == required[:128] + bytes(128) + wildcard
    assert interchange.resolve_defaults(required, wire) == (required, (1,))
    # The same omission in 1.4 could introduce modes before the wildcard map.
    with pytest.raises(ValueError, match="source blocks"):
        interchange.encode_default_template(_edid(mapping, wildcard), [1], "cru-bin")
    # A retained physical map fixes the omitted slot's type. A VTB cannot add CTA video.
    known = _edid(_block(b"\xf0\x02\x10"), wildcard, _block(b"\x10\x01"), rev=3)
    wire = interchange.encode_default_template(known, [3], "cru-bin")
    assert wire == known[:-128] and interchange.resolve_defaults(known, wire) == (known, (3,))
    wrong = _edid(_block(b"\xf0\x02\x02"), wildcard, _cta("41 13"), rev=3)
    with pytest.raises(ValueError, match="Block map"):
        interchange.resolve_defaults(wrong, wire)
    with pytest.raises(ValueError, match="source blocks"):
        interchange.encode_default_template(wrong, [3], "cru-bin")


def test_mapped_displayid_default_preserves_earlier_embedded_video():
    first = _nested("41 10 e2 0f 01", use=3, extra=1)
    last = _nested("41 04", use=0)
    source = _edid(_block(b"\xf0\x70\x70"), first, last)
    original = source[:-128] + _nested("41 13", use=0)
    wire = interchange.encode_default_template(source, [3], "cru-bin")
    assert wire == source[:-128]
    assert interchange.resolve_defaults(original, wire) == (original, (3,))

    # A later physical CTA could add a Linux mode before the first embedded one.
    mixed = _edid(_block(b"\xf0\x70\x70\x02"), first, last, _cta(""))
    with pytest.raises(ValueError, match="Linux"):
        interchange.encode_default_template(mixed, [3, 4], "cru-bin")


def test_mapped_displayid_default_cannot_shift_a_physical_cta_dtd():
    linked = _block(b"\x02\x03\x07\x00\xe2\x0d\x82" + _DTD)
    section = _nested("41 04")
    mapping = _block(b"\xf0\x70\x02")
    source = _edid(mapping, section, linked)
    original = _edid(mapping, _nested("41 10"), linked)
    wire = interchange.encode_default_template(source, [2], "cru-bin")
    assert wire == source[:256] + bytes(128) + linked
    assert interchange.resolve_defaults(original, wire) == (original, (2,))

    # A missing physical CTA before the target could take the second DTD position.
    mixed = _edid(_block(b"\xf0\x70\x02\x02"), section, _cta(""), linked)
    with pytest.raises(ValueError, match="video preference"):
        interchange.encode_default_template(mixed, [2, 3], "cru-bin")


def test_existing_default_preserves_the_effective_hdmi_count_and_slot_limit():
    single = _edid(_cta("e2 78 01"))
    assert interchange.encode_default_template(single, [1], "cru-bin") == single[:128]
    with pytest.raises(ValueError, match="HDMI extension count"):
        interchange.encode_default_template(single, [1, 2], "cru-bin")
    multi = _edid(_cta("e2 78 03"), _cta("41 04"), _cta("41 10"), count=1)
    wire = interchange.encode_default_template(multi, [2], "cru-bin")
    assert wire == multi[:256] + bytes(128) + multi[384:]
    assert interchange.resolve_defaults(multi, wire) == (multi, (2,))
    with pytest.raises(ValueError, match="HDMI extension count"):
        interchange.encode_default_template(multi, [1], "inf")
    seven = _edid(*[_cta("")] * 7)
    wire = interchange.encode_default_template(seven, [7, 2], "cru-bin")
    assert wire == seven[:256] + bytes(128) + seven[384:-128]
    assert interchange.resolve_defaults(seven, wire) == (seven, (2, 7))
    with pytest.raises(ValueError, match="seven extensions"):
        interchange.encode_default_template(_edid(*[_cta("")] * 8), [1], "cru-bin")


def test_cli_template_existing_default_reports_the_total_even_when_the_last_slot_is_explicit(tmp_path, capsys):
    source, output = tmp_path / "edited.bin", tmp_path / "partial.bin"
    document = _edid(_cta("41 13"), _cta("41 01"))
    source.write_bytes(document)
    args = ["modify", str(source), "-o", str(output), "--cru-template", "--draft", "--output-format", "cru-bin",
            "--default-extension", "1"]
    assert cli.main([*args, "--dry-run"]) == 0
    assert "Default extensions 1 of 2" in capsys.readouterr().out and not output.exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["previous_count"] == report["declared_count"] == 2
    assert report["default_extensions"] == [1] and not report["can_activate"] and not report["complete"]
    assert output.read_bytes() == document[:128] + bytes(128) + document[256:]
    assert source.read_bytes() == document


def test_template_base_only_can_declare_all_seven_slots_without_inventing_any_bytes():
    source = _edid()
    slots = list(range(1, 8))
    original = _edid(*[_cta("")] * 7)
    wire = interchange.encode_default_template(source, slots, "cru-bin")
    assert wire == original[:128] and wire[:126] == source[:126]
    assert interchange.resolve_defaults(original, wire) == (original, tuple(slots))
    with pytest.raises(ValueError, match="no extension 1"):
        interchange.resolve_defaults(source, wire)
    with pytest.raises(ValueError, match="identity"):
        interchange.resolve_defaults(_edid(*[_cta("")] * 7, foreign=True), wire)
    with pytest.raises(ValueError):
        validate_draft(wire)
    with pytest.raises(ValueError):
        interchange.encode_default_export(source, source, slots, "cru-bin")


def test_template_updates_the_visible_hdmi_count_and_its_checksum():
    before = _edid(_cta("e2 78 02 41 04"), _cta("41 10"), count=1)
    original = _edid(_cta("e2 78 03 41 04"), _cta("41 10"), _cta("41 13"), count=1)
    wire = interchange.encode_default_template(before, [3], "cru-bin")
    assert wire == original[:-128] and wire[:128] == before[:128]
    assert interchange.resolve_defaults(original, wire) == (original, (3,))
    with pytest.raises(ValueError, match="HDMI extension count"):
        interchange.encode_default_template(before, [1, 3], "cru-bin")


@pytest.mark.parametrize("revision", [3, 4])
def test_template_requires_a_matching_map_from_the_original_for_unknown_tags(revision):
    known = _edid(_block(b"\xf0\x02"), _cta("41 04"), rev=revision)
    original = _edid(_block(b"\xf0\x02\x02"), _cta("41 04"), _cta("41 10"), rev=revision)
    other = _edid(_block(b"\xf0\xff\x02"), _block(b"\xff"), _cta("41 10"), rev=revision)
    with pytest.raises(ValueError, match="block map"):
        interchange.encode_default_template(known, [3], "cru-bin")
    wire = interchange.encode_default_template(known, [1, 3], "cru-bin")
    assert wire == original[:128] + bytes(128) + known[256:]
    assert interchange.resolve_defaults(original, wire) == (original, (1, 3))
    with pytest.raises(ValueError, match="Block map"):
        interchange.resolve_defaults(other, wire)


@pytest.mark.parametrize("link", ["e2 0f 01", "6b 03 0c 00 10 00 00 44 20 80 01 00"])
def test_template_requires_explicit_video_targets_in_edid_and_linux_order(link):
    video = _cta("42 10 04")
    source = _edid(video, _cta(link))
    # Supplying a different VDB at position 1 could move bit 0 from VIC 16 to VIC 4.
    for omitted in ([1], [1, 3]):
        with pytest.raises(ValueError, match="source blocks"):
            interchange.encode_default_template(source, omitted, "cru-bin")
    # Even an appended physical CTA could precede the embedded modes on Linux.
    with pytest.raises(ValueError, match="Linux"):
        interchange.encode_default_template(_edid(_nested("41 10 " + link)), [2], "dat")
    complete = _edid(video, _cta(link), _cta("41 13"))
    wire = interchange.encode_default_template(source, [3], "cru-bin")
    assert interchange.resolve_defaults(complete, wire) == (complete, (3,))


def test_template_cannot_extend_a_wildcard_map_to_unseen_modes():
    with pytest.raises(ValueError, match="source blocks"):
        interchange.encode_default_template(_edid(_cta("41 04 e1 0f")), [2], "inf")


def test_template_distinguishes_supplied_base_and_missing_extension_timing():
    detailed = _block(b"\x02\x03\x04\x00" + _DTD)
    for ref in ("81", "82"):
        source = _edid(_cta("e2 0d " + ref), detailed)
        if ref == "82":
            with pytest.raises(ValueError, match="preference"):
                interchange.encode_default_template(source, [2, 3], "txt")
        else:
            complete = _edid(_cta("e2 0d 81"), _cta("41 04"), _cta("41 10"))
            wire = interchange.encode_default_template(source, [2, 3], "txt")
            assert interchange.resolve_defaults(complete, wire) == (complete, (2, 3))


def test_template_requires_the_named_420_only_target_but_allows_an_earlier_gap():
    source = _edid(_cta("e2 0e 84"), _cta("e2 0d 04"))
    with pytest.raises(ValueError, match="matching VIC"):
        interchange.encode_default_template(source, [1, 3], "csv")
    retained = _cta("e2 0e 84 e2 0d 04")
    complete = _edid(_cta("41 10"), retained, _cta("41 13"))
    wire = interchange.encode_default_template(_edid(_cta(""), retained), [1, 3], "csv")
    assert interchange.resolve_defaults(complete, wire) == (complete, (1, 3))


def test_template_required_map_keeps_positions_and_cannot_become_a_video_block():
    supplied = _cta("41 10 e2 0f 01")
    source = _edid(_block(b"\xf0\x02"), supplied, rev=3)
    wire = interchange.encode_default_template(source, [1, 3], "inf")
    original = _edid(_block(b"\xf0\x02\x02"), supplied, _cta("41 13"), rev=3)
    assert interchange.resolve_defaults(original, wire) == (original, (1, 3))
    without_map = _edid(_cta("41 04"), supplied, _cta("41 13"), rev=4)
    with pytest.raises(ValueError, match="block map"):
        interchange.resolve_defaults(without_map, wire)
    inherited = _edid(_cta("41 04"), supplied, _cta("41 13"), rev=3)
    assert interchange.default_extension_indices(inherited, inherited) == [2, 3]


def test_template_refuses_gaps_corrupt_sources_or_an_ordinary_complete_encoding():
    source = _edid(_cta(""))
    for selected in ([], [3], [2, 4], [2, 2], [True, 2], [0, 2], [2.0], ["2"], (2,), list(range(2, 9))):
        with pytest.raises(ValueError):
            interchange.encode_default_template(source, selected, "cru-bin")
    with pytest.raises(ValueError, match="block map"):
        interchange.encode_default_template(_edid(_cta(""), rev=3), [2], "cru-bin")
    with pytest.raises(ValueError, match="checksum"):
        interchange.encode_default_template(source[:-1] + bytes([source[-1] ^ 1]), [2], "dat")
    for fmt in ("bin", "hex", None):
        with pytest.raises(ValueError):
            interchange.encode_default_template(source, [2], fmt)


def test_cli_template_preview_and_save_report_the_actual_bytes_and_resolve_later(tmp_path, capsys):
    source, output, display, complete = [tmp_path / f for f in ("base.dat", "template.bin", "full.bin", "resolved.bin")]
    base, original = _edid(), _edid(_cta("41 04"), _cta("41 10"))
    source.write_bytes(interchange.export_edid(base, "dat"))
    args = ["modify", str(source), "-o", str(output), "--cru-template", "--draft", "--output-format", "cru-bin",
            "--default-extension", "2", "--default-extension", "1"]
    expected_hash = hashlib.sha256(original[:128]).hexdigest()
    assert cli.main([*args, "--dry-run"]) == 0
    summary = capsys.readouterr().out
    assert "Output format cru-bin" in summary
    assert "Incomplete CRU template" in summary and expected_hash in summary and not output.exists()
    for phase in ("--dry-run", "--confirm"):
        assert cli.main([*args, phase, "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["draft"] and report["cru_template"] and report["default_extensions"] == [1, 2]
        assert not report["complete"] and not report["can_activate"] and not report["can_export"]
        assert report["previous_count"] == 0 and report["declared_count"] == 2
        assert report["input_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        assert report["source_sha256"] == hashlib.sha256(base).hexdigest()
        assert report["output_sha256"] == expected_hash and report["output_bytes"] == 128
        assert report["written"] == output.exists() == (phase == "--confirm")
    assert cli.main([*args, "--confirm"]) != 0
    assert output.read_bytes() == original[:128]
    display.write_bytes(original)
    assert cli.main(["modify", str(display), "-o", str(complete), "--resolve-defaults", str(output), "--confirm"]) == 0
    assert complete.read_bytes() == original


def test_cli_template_requires_its_own_explicit_offline_operation(tmp_path, capsys):
    source, output = tmp_path / "base.bin", tmp_path / "partial.inf"
    source.write_bytes(_edid())
    args = ["modify", str(source), "--cru-template", "-o", str(output), "--json", "--confirm"]
    fmt, slots = ["--output-format", "inf"], ["--default-extension", "1"]
    for options in (
        [*fmt, *slots], ["--draft", *fmt], ["--draft", *slots], ["--draft", *slots, *fmt, "--backup"],
        ["--draft", *slots, *fmt, "--plan", "unused"], ["--draft", *slots, *fmt, "--resolve-defaults", "unused"],
        ["--draft", *slots, *fmt, "--cru-mask"], ["--draft", *slots, *fmt, "--repair-checksums"],
    ):
        assert cli.main([*args, *options]) == 64
        assert "error" in json.loads(capsys.readouterr().out) and not output.exists()
