"""Reviewable CRU transfers, extension replacement and explicit offline file recovery."""

from __future__ import annotations

import hashlib
import io
import json
import shlex

import pytest

from edid_wizard import cli, interchange
from edid_wizard.editor import edit_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import copy_resolutions, set_base_features
from edid_wizard.modifier.transfer import cru_file_copy
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests import browser_workspace, test_cli_review
from tests.test_cru_interchange_parity import (
    _DTD,
    _DUMMY,
    _MARKER,
    _NAME,
    _SERIAL,
    _block,
    _cta,
    _dat,
    _edid,
    _extension_table,
    _nested,
    _reg,
)
from tests.test_direct_transactions import DP, HDMI

browser = browser_workspace.browser
display_page = browser_workspace.display_page
live = test_cli_review.live
recovery = test_cli_review.recovery
single = test_cli_review.single


def _established(raw: bytes, bits: str) -> bytes:
    return checksum_block(raw[:35] + bytes.fromhex(bits) + raw[38:128]) + raw[128:]


def _rows(fmt: str, raw: bytes, *indices: int) -> bytes:
    if fmt == "dat":
        return _extension_table(raw, *indices)
    return b"\r\n".join(_reg(i, raw[128 * i:128 * (i + 1)]) for i in reversed(indices))


def _damaged(raw: bytes, *indices: int) -> bytes:
    result = bytearray(raw)
    for index in indices:
        result[index * 128 + 127] ^= 1
    return bytes(result)


@pytest.mark.parametrize(("bits", "expected"), [
    ("ff ff ff", "2f cf 00"), ("d0 30 80", "00 00 00"), ("2f cf 00", "2f cf 00"), ("01 01 7f", "01 01 00"),
])
def test_cru_selective_mask_is_optional_and_applies_to_self_copy(bits, expected):
    original = _established(_edid(), "00 00 55")
    foreign = _NAME.replace(b"Local", b"Other")
    donor = _established(_edid(descriptors=foreign + _DUMMY * 2, foreign=True), bits)
    default = copy_resolutions(parse_edid(original), donor).raw
    assert default[35:37] == donor[35:37] and default[37] == (donor[37] & 128) | 0x55
    assert default[72:126] == original[72:126]
    target = _established(_edid(descriptors=_NAME + _DUMMY * 2), expected)
    assert copy_resolutions(parse_edid(original), donor, cru_mask=True).raw == target
    assert copy_resolutions(parse_edid(donor), donor, cru_mask=True).raw == _established(donor, expected)
    assert edit_document(original, [
        {"type": "copy_resolutions", "params": {"source": donor.hex(), "cru_mask": True}},
    ]).raw == target
    with pytest.raises(ValueError, match="boolean"):
        copy_resolutions(parse_edid(original), donor, cru_mask=1)


def test_cru_file_layout_preserves_donor_bytes_before_display_normalization():
    local = bytearray(_edid(_cta("65 03 0c 00 10 00")))
    local[20], local[24], local[37] = 0xA5, 0, 0x2A
    original = checksum_block(local[:128]) + bytes(local[128:])
    foreign = _SERIAL.replace(b"Local", b"Other")
    source = bytearray(_edid(_cta("65 03 0c 00 20 00"), descriptors=foreign + _DUMMY * 2, foreign=True))
    source[20], source[24] = 0xB2, 0x1A
    source[35:38] = bytes.fromhex("d0 30 55")
    source[66:69] = bytes.fromhex("20 c2 31")
    donor = checksum_block(source[:128]) + bytes(source[128:])

    expected = bytearray(original[:128])
    expected[20], expected[24] = 0xB5, 0x18
    expected[35:72] = donor[35:72]
    expected[72:126] = _SERIAL + _DUMMY * 2
    draft = cru_file_copy(original, donor)
    assert draft == checksum_block(expected) + donor[128:]
    assert cru_file_copy(draft, donor) == draft
    normalized = copy_resolutions(parse_edid(original), donor, cru_mask=True).raw
    assert normalized[24] == 0x1A and normalized[35:38] == bytes(3)
    assert normalized[66:69] == original[66:69] and normalized[128:] == original[128:]


def test_cru_file_copy_clears_reserved_depth_and_keeps_the_recipient_interface():
    local, donor = bytearray(_edid()), bytearray(_edid(foreign=True))
    local[20], donor[20] = 0xA5, 0xF2
    draft = cru_file_copy(checksum_block(local), checksum_block(donor))
    local[20] = 0x85
    assert draft == checksum_block(local)


def test_cru_file_layout_rewrites_local_text_padding_and_omits_empty_fields():
    name = _NAME[:5] + b"Local panel\0\0"
    serial = _SERIAL[:5] + bytes(13)
    original = _edid(descriptors=serial + name + _DUMMY)
    assert cru_file_copy(original, _edid(foreign=True)) == _edid(descriptors=_NAME + _DUMMY * 2)


def test_cru_file_layout_restores_only_local_text_requested_by_the_donor():
    serial_only = _edid(descriptors=_SERIAL + _DUMMY * 2)
    donor = _edid(descriptors=(_NAME + _SERIAL).replace(b"Local", b"Other") + _DUMMY, foreign=True)
    saved = _NAME.replace(b"Local", b"Saved")
    assert cru_file_copy(serial_only, donor, retained_name="Saved panel") == _edid(descriptors=saved + _SERIAL + _DUMMY)
    hidden = _edid(descriptors=_DUMMY * 3)
    assert cru_file_copy(hidden, serial_only, retained_name="Saved panel", retained_serial="Local 123") == serial_only
    assert cru_file_copy(hidden, donor) == hidden
    with pytest.raises(ValueError, match="already present"):
        cru_file_copy(serial_only, donor, retained_serial="Overwrite")
    with pytest.raises(ValueError, match="ASCII printable"):
        cru_file_copy(hidden, donor, retained_name="Bad\nname")


@pytest.mark.parametrize("fmt", ["inf", "dat", "bin"])
def test_cru_partial_file_copy_keeps_exclusions_and_repeated_slots(fmt):
    vtb = _block(b"\x10\x01")
    first, third = _cta("41 04"), _cta("41 13")
    target = _edid(first, _cta("41 10"), third, _cta("41 1f"), descriptors=_SERIAL + _DUMMY * 2)
    other = _NAME.replace(b"Local", b"Other")
    donor = _established(_edid(first, vtb, third, vtb, descriptors=other + _DUMMY * 2, foreign=True), "d0 30 55")
    source = donor[:128] + bytes(128) + vtb + bytes(128) + vtb if fmt == "bin" else _rows(fmt, donor, 0, 2, 4)
    saved = _NAME.replace(b"Local", b"Saved")
    expected = _established(_edid(first, vtb, third, vtb, descriptors=saved + _DUMMY * 2), "d0 30 55")
    copy = interchange.cru_file_transfer(target, source, retained_name="Saved panel")
    assert copy.declared_count == 4 and copy.copied_blocks == (2, 4) and copy.default_extensions == (1, 3)
    assert copy.draft == expected[:128] + bytes(128) + vtb + bytes(128) + vtb
    assert copy.donor is None and copy.model_profile is None
    assert interchange.resolve_defaults(target, copy.draft) == (expected, (1, 3))
    with pytest.raises(ValueError):
        interchange.resolve_defaults(donor, copy.draft)
    with pytest.raises(ValueError, match="already present"):
        interchange.cru_file_transfer(target, source, retained_serial="Overwrite")
    with pytest.raises(ValueError):
        interchange.import_edid(source)


def test_cru_partial_file_copy_obeys_only_the_donor_count_and_trims_defaults():
    vtb = _block(b"\x10\x01")
    first = _cta("e2 78 04 41 10 65 03 0c 00 20 00")
    target = _edid(_cta("e2 78 03 41 04"), vtb, vtb, count=1)
    donor = _edid(first, count=1, foreign=True)
    copy = interchange.cru_file_transfer(target, donor)
    assert copy.draft == _edid(first, count=1)
    assert copy.declared_count == 4 and copy.copied_blocks == (1,) and copy.default_extensions == (2, 3, 4)
    assert interchange.cru_file_transfer(target, donor + bytes(3 * 128)) == copy
    # A donor without a first CTA never borrows the recipient's HDMI count.
    blank = interchange.cru_file_transfer(target, _edid(count=2, foreign=True))
    assert blank.draft == _edid(count=2) and blank.default_extensions == (1, 2) and not blank.copied_blocks
    assert interchange.cru_file_transfer(target, _edid(foreign=True)).draft == _edid()


def test_cru_partial_file_copy_validates_the_supplied_base_blocks_and_links():
    vtb = _block(b"\x10\x01")
    target = _edid(_cta("41 04"), vtb)
    valid = _edid(vtb, count=2, foreign=True)
    mapped = _edid(_block(b"\xf0\x10\x10"), bytes(128), vtb, rev=3)
    assert interchange.cru_file_transfer(_edid(rev=3), mapped).draft == mapped
    # A 1.3 first slot must be a map. The same omitted slot on 1.4 could supply earlier VICs.
    second = _cta("41 04 e2 0f 01")
    known_map = _edid(bytes(128), second, rev=3)
    assert interchange.cru_file_transfer(_edid(rev=3), known_map).draft == known_map
    with pytest.raises(ValueError, match="another block"):
        interchange.cru_file_transfer(_edid(rev=3), _edid(bytes(128), second))
    for invalid in (
        valid[:-1], _damaged(valid, 0), _damaged(valid, 1), _edid(vtb, count=2, rev=2),
        _edid(count=8), _edid(bytes(128), vtb, count=1), _edid(_cta("e2 78 04"), count=2),
        _edid(_cta("e2 78 02"), bytes(128), vtb, count=1), _edid(_cta("e2 78 08"), count=1),
        _edid(_block(b"\xf0\x10\x02"), bytes(128), vtb), _edid(bytes(128), _cta("e2 0d 04")),
        _edid(bytes(128), _cta("e2 0f 01")), _edid(_cta("e2 0d 82"), count=2),
        _rows("inf", _edid(bytes(128), count=2), 0, 1), _rows("inf", target, 1),
        _rows("inf", valid, 0, 1, 1), _rows("dat", valid, 0, 1)[:-10],
    ):
        with pytest.raises(ValueError):
            interchange.cru_file_transfer(target, invalid)
    with pytest.raises(ValueError, match="block map"):
        interchange.cru_file_transfer(_edid(rev=3), valid)
    bad_timing = bytearray(_edid(count=2))
    bad_timing[63] = 0
    with pytest.raises(ValueError, match="timing geometry"):
        interchange.cru_file_transfer(target, checksum_block(bad_timing))


@pytest.mark.parametrize("fmt", ["dat", "inf", "bin"])
@pytest.mark.parametrize("output_format", interchange.DEFAULT_EXPORT_FORMATS)
def test_cli_cru_partial_file_copy_reviews_exact_output_and_resolves_later(tmp_path, capsys, fmt, output_format):
    local, foreign = _cta("65 03 0c 00 10 00"), _cta("65 03 0c 00 20 00")
    vtb = _block(b"\x10\x01")
    original = _edid(local, vtb, _cta("41 10"))
    source, donor, output = tmp_path / "local.dat", tmp_path / f"other.{fmt}", tmp_path / "new"
    source.write_bytes(_dat(original))
    full = _edid(foreign, vtb, _cta("41 04"), foreign=True)
    partial = full[:256] if fmt == "bin" else _rows(fmt, full, 0, 1, 3)
    donor.write_bytes(partial)
    args = ["modify", str(source), "-o", str(output), "--copy-resolutions", str(donor), "--cru-file-layout",
            "--draft", "--json", "--output-format", output_format]
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, action]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["cru_file_layout"] and report["draft"] and not report["complete"]
        assert report["declared_count"] == 3 and report["copied_blocks"] == ([1] if fmt == "bin" else [1, 3])
        assert report["default_extensions"] == ([2, 3] if fmt == "bin" else [2])
        assert not report["can_activate"] and not report["can_export"] and "restored_blocks" not in report
        assert report["input_sha256"] == hashlib.sha256(_dat(original)).hexdigest()
        assert report["donor_sha256"] == hashlib.sha256(partial).hexdigest()
        assert report["source_sha256"] == hashlib.sha256(original).hexdigest()
        assert report["written"] == output.exists() == (action == "--confirm")
        if action == "--dry-run":
            preview = report["output_sha256"]
    wire = output.read_bytes()
    assert preview == report["output_sha256"] == hashlib.sha256(wire).hexdigest()
    assert report["output_bytes"] == len(wire)
    expected = _edid(foreign, vtb, _cta("41 10" if fmt == "bin" else "41 04"))
    assert interchange.resolve_defaults(original, wire) == (expected, tuple(report["default_extensions"]))
    assert cli.main([*args, "--confirm"]) != 0 and output.read_bytes() == wire
    assert source.read_bytes() == _dat(original) and donor.read_bytes() == partial


def test_cli_cru_partial_file_copy_requires_an_exclusive_offline_format(tmp_path, capsys):
    source, donor, output = (tmp_path / name for name in ("source.bin", "donor.bin", "draft.bin"))
    source.write_bytes(_edid(_cta("41 04")))
    donor.write_bytes(_edid(count=1, foreign=True))
    args = ["modify", str(source), "-o", str(output), "--copy-resolutions", str(donor), "--confirm", "--json"]
    exact = ["--cru-file-layout", "--draft"]
    for flags in (exact, [*exact, "--output-format", "hex"], ["--cru-file-layout", "--output-format", "cru-bin"],
                  ["--draft", "--output-format", "dat"], [*exact, "--output-format", "inf", "--cru-mask"],
                  [*exact, "--output-format", "txt", "--default-extension", "1"]):
        assert cli.main([*args, *flags]) != 0
        assert json.loads(capsys.readouterr().out)["error"] and not output.exists()


def test_cru_partial_file_endpoint_binds_working_copy_without_authority():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    working = _edid(descriptors=_DUMMY * 3)
    donor = _edid(_block(b"\x10\x01"), descriptors=_NAME + _DUMMY * 2, count=2, foreign=True)
    source = client.post("/api/parse", json={"edid_hex": working.hex()}).json
    packet = {**delivery(source), "retained_name": "Saved panel"}

    def request(context="cru_file_copy", **changes):
        return client.post("/api/import", data={
            "file": (io.BytesIO(donor), "donor.bin"),
            context: (io.BytesIO(json.dumps({**packet, **changes}).encode()), "working.json"),
        })

    assert request(review_token="wrong").status_code == 409
    assert request(retained_name="Bad\nname").status_code == 400
    assert request(confirm=True).status_code == 400
    packet.pop("retained_name")
    assert request("cru_extension_copy", source_index=1).status_code == 400
    report = request(retained_name="Saved panel").json
    assert report["draft_hex"] == _edid(donor[128:], descriptors=_NAME.replace(b"Local", b"Saved") + _DUMMY * 2,
                                        count=2).hex()
    assert report["copied_blocks"] == [1] and report["default_extensions"] == [2] and report["declared_count"] == 2
    assert not report["complete"] and not report["can_activate"]
    assert report["input_sha256"] == hashlib.sha256(donor).hexdigest()
    assert not set(report).intersection({"donor_sha256", "diff", "origin", "connector", "review_token", "edid_hex"})
    assert request(retained_name="Saved panel").json == report


def test_cru_file_layout_accepts_only_complete_inputs_and_never_creates_a_live_edit():
    original = _edid(_cta("41 10"))
    for invalid in (bytearray(original), _damaged(original, 0), _damaged(original, 1), original[:128],
                    _edid(rev=2), _edid(*[_cta("41 04")] * 8)):
        with pytest.raises(ValueError):
            cru_file_copy(invalid, original)
        with pytest.raises(ValueError):
            cru_file_copy(original, invalid)
    params = {"source": original.hex(), "cru_file_layout": True}
    with pytest.raises(ValueError):
        edit_document(original, [{"type": "copy_resolutions", "params": params}])
    with pytest.raises(ValueError):
        edit_document(original, [{"type": "cru_file_copy", "params": {"source": original.hex()}}])


@pytest.mark.parametrize("options", [
    (), ("--cru-mask",), ("--resolve-copy-defaults",), ("--cru-file-layout", "--draft"),
])
def test_cli_rejects_repeated_resolution_donors_before_reading_files(tmp_path, capsys, options):
    output = tmp_path / "copy.bin"
    args = ["modify", str(tmp_path / "unread.bin"), "-o", str(output), "--json", "--copy-resolutions", "one.bin"]
    for action, donor in (("--dry-run", "one.bin"), ("--confirm", "another.bin")):
        with pytest.raises(SystemExit) as exc:
            cli.main([*args, *options, f"--copy-resolutions={donor}", action])
        assert exc.value.code == 2
        assert "Supply a single --copy-resolutions value" in capsys.readouterr().err
        assert not output.exists()


@pytest.mark.parametrize("option", ["--replace-extensions", "--import-complete"])
def test_cli_rejects_multiple_replacement_files_before_opening_them(tmp_path, capsys, option):
    source, output = tmp_path / "source.bin", tmp_path / "out.bin"
    source.write_bytes(_edid())
    args = ["modify", str(source), "-o", str(output), "--confirm", "--json"]
    with pytest.raises(SystemExit) as exc:
        cli.main([*args, option, str(tmp_path / "first"), option, str(tmp_path / "second")])
    assert exc.value.code == 2
    assert f"Supply a single {option} value" in capsys.readouterr().err
    assert not output.exists()


def test_cli_cru_file_layout_reviews_only_an_offline_draft(tmp_path, capsys):
    original = _edid()
    donor = _established(_edid(_cta("65 03 0c 00 20 00"), foreign=True), "d0 30 55")
    source, other, output = (tmp_path / name for name in ("original.bin", "donor.dat", "draft.bin"))
    source.write_bytes(original)
    other.write_bytes(_dat(donor))
    args = ["modify", str(source), "--cru-file-layout", "-o", str(output), "--json"]
    copy = ["--copy-resolutions", str(other)]
    forbidden = [["--draft"], copy]
    for flags in (["--cru-mask"], ["--match-descriptors"], ["--resolve-copy-defaults"], ["--backup"],
                  ["--monitor-name", "Extra"], ["--plan", "other.json"]):
        forbidden.append([*copy, "--draft", *flags])
    for options in forbidden:
        assert cli.main([*args, *options, "--confirm"]) != 0 and not output.exists()
        capsys.readouterr()
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, *copy, "--draft", action]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["cru_file_layout"] and report["draft"] and not report["can_activate"]
        assert "HDMI address" in report["activation_errors"][0]
        assert output.exists() == report["written"] == (action == "--confirm")
    assert cli.main([*args, *copy, "--draft", "--confirm"]) != 0
    assert output.read_bytes() == cru_file_copy(original, donor)
    assert source.read_bytes() == original and other.read_bytes() == _dat(donor)


@pytest.mark.parametrize(("fmt", "output_format"), [("inf", "bin"), ("dat", "cru-bin")])
def test_cli_cru_indexed_copy_preserves_supplied_hdmi_and_reports_both_inputs(tmp_path, capsys, fmt, output_format):
    original = _edid(_cta("42 04 10 65 03 0c 00 10 00"))
    supplied = _cta("41 10 65 03 0c 00 20 00")
    indexed = _rows(fmt, _edid(supplied, foreign=True), 1)
    source, donor, output = tmp_path / "base.dat", tmp_path / f"blocks.{fmt}", tmp_path / "copy.bin"
    source.write_bytes(_dat(original))
    donor.write_bytes(indexed)
    options = ["modify", str(source), "--replace-extensions", str(donor), "--cru-file-layout", "--draft",
               "--output-format", output_format]
    args = [*options, "-o", str(output)]
    expected = original[:128] + supplied
    assert cli.main([*args, "--dry-run"]) == 0
    text = capsys.readouterr().out
    assert f"Output format {output_format}" in text
    assert "Copied extension blocks 1 of 1" in text and "HDMI address" in text and not output.exists()
    assert hashlib.sha256(indexed).hexdigest() in text and hashlib.sha256(expected).hexdigest() in text
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, action, "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["cru_file_layout"] and report["draft"] and report["complete"]
        assert report["copied_blocks"] == [1] and report["default_extensions"] == []
        assert report["previous_count"] == report["declared_count"] == 1
        assert not report["can_activate"] and not report["can_export"]
        assert "HDMI address" in report["activation_errors"][0]
        assert report["input_sha256"] == hashlib.sha256(_dat(original)).hexdigest()
        assert report["source_sha256"] == hashlib.sha256(original).hexdigest()
        assert report["donor_sha256"] == hashlib.sha256(indexed).hexdigest()
        assert report["output_sha256"] == hashlib.sha256(expected).hexdigest() and report["output_bytes"] == 256
        assert output.exists() == report["written"] == (action == "--confirm")
    assert cli.main([*args, "--confirm"]) != 0 and output.read_bytes() == expected
    capsys.readouterr()
    saved = tmp_path / "confirmed.bin"
    assert cli.main([*options, "-o", str(saved), "--confirm"]) == 0
    assert f"Written {len(expected)} bytes to {saved}" in capsys.readouterr().out
    assert saved.read_bytes() == expected
    assert donor.read_bytes() == indexed and source.read_bytes() == _dat(original)


@pytest.mark.parametrize("output_format", interchange.DEFAULT_EXPORT_FORMATS)
def test_cli_cru_indexed_copy_leaves_gaps_unresolved(tmp_path, capsys, output_format):
    original = _edid(_cta("41 01"), _cta("41 04"))
    expected = _edid(_cta("41 10"), _cta("41 04"), _cta("41 13"))
    source, donor, output = tmp_path / "base.bin", tmp_path / "blocks.inf", tmp_path / "template"
    source.write_bytes(original)
    donor.write_bytes(_rows("inf", expected, 1, 3))
    args = ["modify", str(source), "--replace-extensions", str(donor), "--cru-file-layout", "--draft",
            "--output-format", output_format, "-o", str(output)]
    assert cli.main([*args, "--dry-run"]) == 0
    assert "Default extensions 2 of 3" in capsys.readouterr().out and not output.exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["copied_blocks"] == [1, 3] and report["default_extensions"] == [2]
    assert report["previous_count"] == 2 and report["declared_count"] == 3
    assert not report["complete"] and not report["can_activate"] and "restored_blocks" not in report
    wire = output.read_bytes()
    assert report["output_sha256"] == hashlib.sha256(wire).hexdigest()
    assert report["output_bytes"] == len(wire)
    if output_format == "cru-bin":
        assert wire == expected[:256] + bytes(128) + expected[384:]
    with pytest.raises(ValueError):
        interchange.import_edid(wire)
    assert interchange.resolve_defaults(original, wire) == (expected, (2,))


@pytest.mark.parametrize("exact", [False, True])
def test_cli_all_default_dat_reports_no_copied_blocks(tmp_path, capsys, exact):
    source, donor, output = (tmp_path / name for name in ("source.bin", "blocks.dat", "copy.bin"))
    original = _edid(_cta("41 04"), _cta("41 10"))
    source.write_bytes(original)
    donor.write_bytes(_rows("dat", _edid(bytes(128), bytes(128)), 1, 2))
    args = ["modify", str(source), "-o", str(output), "--replace-extensions", str(donor), "--draft"]
    if exact:
        args += ["--cru-file-layout", "--output-format", "cru-bin"]
    fmt = "cru-bin" if exact else "bin"
    assert cli.main([*args, "--dry-run"]) == 0
    preview = capsys.readouterr().out
    assert f"Output format {fmt}" in preview and "Copied extension blocks none of 2" in preview
    assert ("Default extensions 1, 2 of 2" if exact else "Restored extension blocks 1, 2") in preview
    assert not output.exists()
    assert cli.main([*args, "--confirm", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["output_format"] == fmt and report["copied_blocks"] == []
    assert report["default_extensions" if exact else "restored_blocks"] == [1, 2]
    assert output.read_bytes() == (original[:128] if exact else original)


def test_cli_cru_indexed_copy_requires_an_exclusive_draft_and_complete_binary(tmp_path, capsys):
    source, donor, output = tmp_path / "base.bin", tmp_path / "blocks.dat", tmp_path / "copy.bin"
    source.write_bytes(_edid())
    rows = _edid(_cta("41 04"), _cta("41 10"))
    donor.write_bytes(_rows("dat", rows, 1))
    args = ["modify", str(source), "--replace-extensions", str(donor), "--cru-file-layout",
            "-o", str(output), "--confirm", "--json"]
    for flags in ([], ["--draft", "--copy-resolutions", str(source)], ["--draft", "--backup"],
                  ["--draft", "--replace-extensions", str(donor)], ["--draft", "--default-extension", "1"],
                  ["--draft", "--output-format", "hex"], ["--draft", "--gamma", "2.3"],
                  ["--draft", "--cru-template", "--default-extension", "1", "--output-format", "inf"]):
        if "--replace-extensions" in flags:
            with pytest.raises(SystemExit) as exc:
                cli.main([*args, *flags])
            assert exc.value.code == 2
            assert "Supply a single --replace-extensions value" in capsys.readouterr().err
            assert not output.exists()
        else:
            assert cli.main([*args, *flags]) == 64
            assert "error" in json.loads(capsys.readouterr().out) and not output.exists()
    donor.write_bytes(_rows("dat", rows, 2))
    assert cli.main([*args, "--draft"]) != 0 and not output.exists()
    assert "error" in json.loads(capsys.readouterr().out)
    assert cli.main([*args, "--draft", "--output-format", "cru-bin"]) == 0
    assert json.loads(capsys.readouterr().out)["default_extensions"] == [1]
    assert output.read_bytes() == rows[:128] + bytes(128) + rows[256:]


def test_cru_serial_only_moves_to_first_free_slot_without_replacing_local_text():
    original = _edid()
    foreign = _SERIAL.replace(b"Local", b"Other")
    donor = _edid(descriptors=foreign + _DUMMY * 2, foreign=True)
    kept = copy_resolutions(parse_edid(original), donor, match_descriptors=True)
    assert kept.raw[72:126] == _DUMMY + _SERIAL + _DUMMY
    packed = copy_resolutions(parse_edid(original), donor, cru_mask=True)
    assert packed.raw == _edid(descriptors=_SERIAL + _DUMMY * 2)
    assert copy_resolutions(kept, kept.raw, cru_mask=True).raw == packed.raw


def test_cru_property_pack_preserves_timing_and_prioritizes_range_name_serial():
    limits = bytes.fromhex("00 00 00 fd 00 30 78 1e 8c 1e 01 0a 20 20 20 20 20 20")
    original = _edid(descriptors=_SERIAL + _NAME + limits)
    packed = copy_resolutions(parse_edid(original), original, cru_mask=True)
    expected = bytearray(_edid(descriptors=limits + _NAME + _SERIAL))
    expected[24] |= 1
    assert packed.raw == checksum_block(bytes(expected))
    assert copy_resolutions(packed, packed.raw, cru_mask=True).raw == packed.raw
    duplicate = _edid(descriptors=_NAME + _NAME + _DUMMY)
    with pytest.raises(ValueError, match=r"^Ambiguous base descriptor \(Monitor Name\) in slots 2, 3\."):
        copy_resolutions(parse_edid(duplicate), duplicate, cru_mask=True)


@pytest.mark.parametrize(("source", "target"), [(3, 4), (4, 3)])
def test_cru_copy_encodes_five_range_limits_for_target_revision(source, target):
    def limits(rev):
        return bytes.fromhex("00 00 00 fd 00 30 78 1e 8c 1e") + bytes([int(rev == 4)]) + b"\n      "

    donor = _edid(rev=source, descriptors=limits(source) + _NAME + _SERIAL, foreign=True)
    local = parse_edid(_edid(rev=target))
    copied = copy_resolutions(local, donor, cru_mask=True)
    assert copied.raw[8:24] == local.raw[8:24]
    assert copied.raw[24] & 3 == (3 if target == 4 else 2)
    assert copied.raw[72:126] == limits(target) + _NAME + _SERIAL
    assert cru_file_copy(local.raw, donor) == copied.raw
    assert not sum(copied.raw) & 255
    if target == 3:
        with pytest.raises(ValueError, match="require EDID 1.4"):
            copy_resolutions(local, donor)
    else:
        assert copy_resolutions(local, donor).raw[72:90] == limits(source)


def test_cru_transfer_marks_a_preferred_timing_only_on_explicit_request():
    raw = _edid()
    original = checksum_block(raw[:24] + b"\x00" + raw[25:])
    local = parse_edid(original)
    assert copy_resolutions(local, original).raw == original
    assert copy_resolutions(local, original, cru_mask=True).raw == raw


def test_cru_copy_never_rounds_a_cvt_clock_or_wraps_extended_rates():
    def document(limits):
        raw = bytearray(_edid(descriptors=bytes.fromhex(limits) + _NAME + _SERIAL))
        raw[24] |= 1
        return checksum_block(raw)

    extended = document("00 00 00 fd 02 30 2d 1e 8c 1e 01 0a 20 20 20 20 20 20")
    with pytest.raises(ValueError, match="max_v_rate_hz"):
        copy_resolutions(parse_edid(_edid(rev=3)), extended, cru_mask=True)
    assert copy_resolutions(parse_edid(_edid()), extended, cru_mask=True).raw == extended
    cvt = document("00 00 00 fd 00 30 78 1e 8c 1e 04 11 04 00 80 08 00 3c")
    with pytest.raises(ValueError, match="multiple of 10"):
        copy_resolutions(parse_edid(cvt), cvt, cru_mask=True)
    exact = document("00 00 00 fd 00 30 78 1e 8c 1e 04 11 00 00 80 08 00 3c")
    expected = document("00 00 00 fd 00 30 78 1e 8c 1e 01 0a 20 20 20 20 20 20")
    assert copy_resolutions(parse_edid(exact), exact, cru_mask=True).raw == expected
    assert copy_resolutions(parse_edid(exact), exact).raw == exact


def test_cli_plan_resets_only_from_opened_file(tmp_path, capsys):
    source, plan, output = (tmp_path / name for name in ("local.bin", "edits.json", "result.bin"))
    original = _edid(_cta("65 03 0c 00 10 00 41 04"))
    source.write_bytes(original)
    other = _edid(_cta("65 03 0c 00 20 00 41 10"), foreign=True)
    params = {"group": "extensions", "action": "reset", "source": other.hex()}
    steps = [{"type": "set_monitor_name", "params": {"name": "Saved panel"}},
             {"type": "edit_list", "params": params}]
    args = ["modify", str(source), "--plan", str(plan), "-o", str(output), "--draft", "--confirm", "--json"]
    plan.write_text(json.dumps(steps), encoding="utf-8")
    assert cli.main(args) != 0 and not output.exists()
    assert "opened for editing" in json.loads(capsys.readouterr().out)["error"]
    params["source"] = original.hex()
    plan.write_text(json.dumps(steps), encoding="utf-8")
    assert cli.main(args) == 0
    descriptors = _NAME.replace(b"Local", b"Saved") + _SERIAL + _DUMMY
    assert output.read_bytes() == _edid(original[128:], descriptors=descriptors)
    assert source.read_bytes() == original


def _mixed_default_copy():
    first, vtb, last = _cta("41 04"), _block(b"\x10\x01"), _cta("41 13")
    fixed = _block(b"\x02\x03\x04\x00" + _NAME)
    moved = _block(b"\x02\x03\x04\x00" + _SERIAL)
    original = _edid(first, vtb, fixed, moved, last)
    # After the type swap only the serial moves. The name in slot 3 must
    # not be offered to the new CTA at slot 2. Slot 5 is a trailing default.
    partial = _edid(first, _cta("41 10"), bytes(128), vtb, count=5)
    localized = _block(b"\x02\x03\x06\x00\x41\x10" + _SERIAL)
    return original, partial, _edid(first, localized, fixed, vtb, last)


@pytest.mark.parametrize("mask", [False, True])
def test_copy_resolutions_reserves_interior_and_trailing_defaults(tmp_path, capsys, mask):
    original, partial, expected = _mixed_default_copy()
    base, donor, output = (tmp_path / name for name in ("base.bin", "override.bin", "new.bin"))
    base.write_bytes(original)
    donor.write_bytes(partial)
    args = ["modify", str(base), "-o", str(output), "--copy-resolutions", str(donor), "--resolve-copy-defaults",
            "--draft", "--confirm", "--json"]
    if mask:
        args.append("--cru-mask")
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["restored_blocks"] == [3, 5]
    assert output.read_bytes() == expected
    assert base.read_bytes() == original and donor.read_bytes() == partial


def test_resolved_copy_requires_the_same_recipient_slots_and_references():
    original, partial, _ = _mixed_default_copy()
    source, restored = interchange.resolve_defaults(original, partial)
    assert restored == (3, 5)
    other = _edid(*(original[i:i + 128] for i in range(128, len(original), 128)), foreign=True)
    for changed in (other, original[:-128] + _cta("41 1f")):
        with pytest.raises(ValueError, match="recipient identity and restored extensions"):
            copy_resolutions(parse_edid(changed), source, restored_blocks=list(restored))
    for positions in ([], [0], [6], [True], [3, 3]):
        with pytest.raises(ValueError, match="distinct restored extensions"):
            copy_resolutions(parse_edid(original), original, restored_blocks=positions)
    mapping = _cta("e2 0f 01")
    before = _edid(_cta("42 04 10"), mapping)
    after = _edid(_cta("42 10 04"), mapping)
    with pytest.raises(ValueError, match="redirect"):
        copy_resolutions(parse_edid(before), after, restored_blocks=[2])


@pytest.mark.e2e
def _open_import_menu(page):
    details = page.locator("#organizer details.ew-menu").filter(
        has=page.locator("> summary", has_text="Import / Copy / Plan…"),
    )
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


def _open_export_cru(page):
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    details = page.locator("#modal-root[open] details.export-cru-details")
    details.wait_for()
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


def test_browser_resolved_copy_protects_physical_defaults_across_a_type_change(display_page):
    from tests import test_organizer_browser as expert

    original, partial, expected = _mixed_default_copy()
    page = expert.start(display_page, original)
    _open_import_menu(page)
    expert.control(page, "copy_resolutions").click()
    dialog = expert.dialog(page)
    dialog.locator('input[type="file"]').set_input_files({
        "name": "partial.bin", "mimeType": "application/octet-stream", "buffer": partial,
    })
    dialog.locator("details.ew-cru-details > summary").click()
    dialog.locator("#copy-cru-mask").check()
    dialog.locator("#copy-resolve-defaults").check()
    assert "Source extensions filled from the original before copying · 3, 5" in expert.review(page)
    operation, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert operation["params"]["restored_blocks"] == [3, 5]
    assert expert.current(page) == original
    expert.accept(page, draft=dialog.get_by_role("button", name="Keep as offline draft").is_visible())
    assert expert.current(page) == expected
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [None, None, 3, None, 5]
    assert not display_page.bodies("/api/write")


def test_cli_distinguishes_complete_and_selective_partial_files(tmp_path, capsys):
    first = _cta("41 10")
    original = _edid(first)
    selective = _established(_edid(first, descriptors=_NAME + _DUMMY * 2), "d0 30 80")
    complete = _edid(first, foreign=True)
    base, donor, output = (tmp_path / name for name in ("base.bin", "override.dat", "new.bin"))
    base.write_bytes(original)
    args = ["modify", str(base), "-o", str(output), "--draft", "--confirm", "--json"]
    donor.write_bytes(_dat(selective[:128]))
    copy = [*args, "--copy-resolutions", str(donor), "--cru-mask"]
    assert cli.main(copy) != 0 and not output.exists()
    capsys.readouterr()
    assert cli.main([*copy, "--resolve-copy-defaults"]) == 0
    assert json.loads(capsys.readouterr().out)["restored_blocks"] == [1]
    assert output.read_bytes() == _established(selective, "00 00 00")
    another = tmp_path / "full.bin"
    donor.write_bytes(_dat(complete))
    assert cli.main(["modify", str(base), "-o", str(another), "--draft", "--confirm",
                     "--import-complete", str(donor)]) == 0
    assert another.read_bytes() == complete and base.read_bytes() == original


@pytest.mark.parametrize("fmt", ["inf", "dat"])
@pytest.mark.parametrize("revision", [1, 2])
def test_legacy_cea_indexed_copy_and_replacement_preserve_reserved_area(fmt, revision):
    # This would not be a valid revision 3 data collection. Preserve it as-is.
    block = _block(bytes([2, revision, 8, 0]) + b"\xe0\x02\x34\x56" + _DTD)
    target = _edid(_block(bytes([2, revision, 4, 0])))
    expected = _edid(block)
    rows = _rows(fmt, expected, 1)
    assert interchange.copy_indexed_extensions(target, rows) == (expected, (1,))
    assert interchange.replace_indexed_extensions(_edid(), rows) == (expected, (1,), ())
    if fmt == "inf":
        assert interchange.inf_extension_source(target, rows, 1) == expected
    with pytest.raises(ValueError, match="type and version"):
        interchange.copy_indexed_extensions(_edid(_cta("")), rows)
    damaged = _rows(fmt, _damaged(expected, 1), 1)
    with pytest.raises(ValueError, match="checksum"):
        interchange.replace_indexed_extensions(target, damaged)


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_indexed_replacement_grows_shrinks_and_fills_only_from_original(fmt):
    first, middle, last = _cta("41 04"), _cta("41 10"), _cta("41 13")
    source = _edid(first, middle, last)
    wire = _rows(fmt, source, 1)
    replace = interchange.replace_indexed_extensions
    assert replace(_edid(), wire) == (_edid(first), (1,), ())
    assert replace(source, wire) == (_edid(first), (1,), ())
    # Adding one physical position is unambiguous. Filling a missing original is not.
    sparse = _rows(fmt, source, 1, 3)
    assert replace(_edid(middle, middle), sparse, fmt) == (source, (1, 3), (2,))
    with pytest.raises(ValueError, match="extension 2"):
        replace(_edid(first), sparse)
    with pytest.raises(ValueError):
        interchange.copy_indexed_extensions(_edid(), wire)
    working = set_base_features(parse_edid(_edid(last, last, last)), gamma=2.3).raw
    result, supplied, restored = replace(source, sparse, current=working)
    assert result == working[:128] + source[128:] and supplied == (1, 3) and restored == (2,)
    with pytest.raises(ValueError, match="identity"):
        replace(source, sparse, current=_edid(foreign=True))


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_indexed_type_change_preserves_a_default_before_matching_local_metadata(fmt):
    vtb = _block(b"\x10\x01")
    fixed = _block(b"\x02\x03\x04\x00" + _NAME)
    moved = _block(b"\x02\x03\x04\x00" + _SERIAL)
    source = _edid(_cta("41 10"), fixed, vtb)
    rows = _rows(fmt, source, 1, 3)
    replace = interchange.replace_indexed_extensions
    assert replace(_edid(vtb, fixed), rows) == (source, (1, 3), (2,))
    localized = _block(b"\x02\x03\x06\x00\x41\x10" + _SERIAL)
    assert replace(_edid(vtb, fixed, moved), rows) == (_edid(localized, fixed, vtb), (1, 3), (2,))


@pytest.mark.parametrize("fmt", ["inf", "dat"])
@pytest.mark.parametrize("nested", [False, True])
def test_indexed_replacement_reserves_default_hardware_before_matching_carriers(fmt, nested):
    vtb = _block(b"\x10\x01")
    first = _nested("41 13") if nested else _cta("41 13")

    def section(rows):
        return _nested(rows, use=0) if nested else _cta(rows)

    def panel(vic, name, address=None):
        hdmi = f"65 03 0c 00 {address} 00" if address else ""
        return section(f"41 {vic} {hdmi} eb 21 00 0c 03 00 {name.encode().hex()} 00")

    replace = interchange.replace_indexed_extensions
    fixed = panel("04", "Fixed", "10")
    incoming = _rows(fmt, _edid(first, panel("10", "Other"), fixed, vtb), 2, 4)
    original = _edid(first, vtb, fixed)
    # A new block must discard the donor product even when a sibling declares one.
    assert replace(original, incoming) == (_edid(first, section("41 10"), fixed, vtb), (2, 4), (1, 3))
    with_hdmi = _rows(fmt, _edid(first, panel("10", "Other", "30"), fixed, vtb), 2, 4)
    with pytest.raises(ValueError, match="physical address"):
        replace(original, with_hdmi)
    # Local records can follow a supplied block across a default, without
    # swapping either the product name or the HDMI address with the default.
    moved = _edid(first, vtb, fixed, panel("1f", "Moved", "20"))
    expected = _edid(first, panel("10", "Moved", "20"), fixed, vtb)
    assert replace(moved, with_hdmi) == (expected, (2, 4), (1, 3))


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_indexed_replacement_preserves_maps_override_count_and_cec(fmt):
    first, second = _cta("41 04"), _cta("41 13")
    replace = interchange.replace_indexed_extensions
    before = _edid(first, second)
    override = _edid(_cta("e2 78 02 41 04"), second, count=1)
    assert replace(before, _rows(fmt, override, 1)) == (override, (1,), (2,))
    assert replace(override, _rows(fmt, override, 2)) == (override, (2,), (1,))
    with pytest.raises(ValueError, match="count"):
        replace(override, _rows(fmt, _edid(first, second, first), 3))
    mapped = _edid(_block(b"\xf0\x02\x02"), first, second, rev=3)
    assert replace(_edid(rev=3), _rows(fmt, mapped, 1, 2, 3)) == (mapped, (1, 2, 3), ())
    with pytest.raises(ValueError, match="map"):
        replace(_edid(rev=3), _rows(fmt, before, 1, 2))
    local = _edid(_cta("42 04 10 65 03 0c 00 10 00"))
    foreign = _edid(_cta("41 10 65 03 0c 00 20 00"))
    result = _edid(_cta("41 10 65 03 0c 00 10 00"))
    assert replace(local, _rows(fmt, foreign, 1))[0] == result
    with pytest.raises(ValueError, match="HDMI"):
        replace(local, _rows(fmt, before, 1))


@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_indexed_replacement_rejects_ambiguous_or_broken_blocks(fmt):
    first, last = _cta("41 04"), _cta("41 13")
    before = _edid(first, _cta("e2 0f 01"), last)
    after = _edid(last, _cta("e2 0f 01"), first)
    for wire in (
        _rows(fmt, after, 1, 3),  # The unchanged 4:2:0 link would redirect to a different VIC.
        _rows(fmt, after, 2),  # Its own source VIC is missing.
        _rows(fmt, _damaged(after, 3), 1, 2, 3),
        _rows(fmt, after, 1, 1),
        _rows(fmt, after, 0, 1),
        _rows(fmt, after, 1)[:-12],
    ):
        with pytest.raises(ValueError):
            interchange.replace_indexed_extensions(before, wire)


@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_replacement_accepts_type_change_only_when_hardware_fields_survive(fmt):
    old = _edid(_block(b"\x10\x01"))
    result = _edid(_cta("41 04"))
    wire = _rows(fmt, result, 1)
    with pytest.raises(ValueError, match="type"):
        interchange.copy_indexed_extensions(old, wire)
    assert interchange.replace_indexed_extensions(old, wire) == (result, (1,), ())
    local = _edid(_cta("41 04 65 03 0c 00 10 00"))
    with pytest.raises(ValueError, match="HDMI"):
        interchange.replace_indexed_extensions(local, _rows(fmt, old, 1))


def test_indexed_dat_zero_fill_and_inf_omitted_rows_are_distinct():
    first, second = _cta("41 04"), _cta("41 10")
    original = _edid(first, second)
    blank = _edid(bytes(128), second)
    assert interchange.replace_indexed_extensions(original, _rows("dat", blank, 1, 2)) == (original, (2,), (1,))
    with pytest.raises(ValueError, match="zero"):
        interchange.replace_indexed_extensions(original, _rows("inf", blank, 1, 2))


def test_inf_default_export_omits_rows_and_keeps_physical_keys(tmp_path, capsys):
    original = _edid(_cta("41 04"), _cta("41 10"), _cta("41 13"))
    partial = interchange.encode_default_export(original, original, [3, 1], "inf")
    assert [r for r in partial.splitlines() if r.startswith(b"HKR,")] == [
        _reg(0, original[:128]), _reg(2, original[256:384]),
    ]
    assert interchange.resolve_defaults(original, partial) == (original, (1, 3))
    with pytest.raises(ValueError):
        interchange.import_edid(partial)
    base, output = tmp_path / "original.bin", tmp_path / "partial.inf"
    base.write_bytes(original)
    assert cli.main(["modify", str(base), "-o", str(output), "--output-format", "inf",
                     "--default-extension", "1", "--default-extension", "3", "--confirm", "--json"]) == 0
    assert not json.loads(capsys.readouterr().out)["can_activate"]
    assert output.read_bytes() == partial


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_cli_replace_reports_extent_and_never_overwrites(tmp_path, capsys, fmt):
    first, last = _cta("41 04"), _cta("41 10")
    original, expected = _edid(first), _edid(first, last)
    source, donor, output = (tmp_path / name for name in ("original.bin", "extensions." + fmt, "draft.bin"))
    source.write_bytes(original)
    donor.write_bytes(_rows(fmt, expected, 2))
    args = ["modify", str(source), "--replace-extensions", str(donor), "--draft", "--json", "-o", str(output)]
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, action]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["copied_blocks"] == [2] and report["restored_blocks"] == [1]
        assert (report["previous_count"], report["replacement_count"]) == (1, 2)
        assert output.exists() == report["written"] == (action == "--confirm")
    assert cli.main([*args, "--confirm"]) != 0
    assert source.read_bytes() == original and output.read_bytes() == expected


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize(("broken", "fixed", "issue"), [
    ("79 00 38", "79 07 38", "sample rate"),
    ("09 07 00", "09 07 01", "bit depth"),
    ("09 00 01", "09 07 01", "sample rate"),
])
def test_empty_cru_audio_selection_can_be_repaired_only_offline(embedded, broken, fixed, issue):
    def document(sad):
        row = "23 " + sad
        return _edid(_nested(row) if embedded else _block(bytes.fromhex("02 03 08 40 " + row)))

    source, repaired = document(broken), document(fixed)
    validate_draft(source)
    # D3.3: repairing an untouched factory quirk succeeds; introducing a defect still blocks.
    validate_export(source, repaired)
    with pytest.raises(ValueError, match=issue):
        validate_export(repaired, source)
    with pytest.raises(ValueError, match=issue):
        validate_candidate(repaired, source)
    with pytest.raises(ValueError, match="Speaker Allocation"):
        validate_export(repaired, document("0f 00 00"))


@pytest.mark.parametrize("extensions", [1, 2])
def test_missing_final_extension_checksum_is_a_separate_draft(extensions):
    expected = _edid(*[_block(b"\x10\x01")] * extensions)
    data = expected[:-1]
    report, draft = interchange.review_file_recovery(data)
    assert draft == expected
    assert report["kind"] == "missing-checksum" and report["copies"] == 1
    assert report["checksums"] == [
        {"block": extensions, "offset": len(data), "stored": None, "computed": expected[-1]},
    ]
    assert report["complete_blocks"] == extensions and report["trailing_bytes"] == 127
    assert report["input_sha256"] == report["decoded_sha256"] == hashlib.sha256(data).hexdigest()
    assert report["draft_sha256"] == hashlib.sha256(expected).hexdigest()
    assert report["can_repair"] and not report["can_activate"]
    assert interchange.review_recovery(data)[1] is None
    with pytest.raises(ValueError):
        interchange.import_edid(data)


@pytest.mark.parametrize("count", [0, 1])
def test_repeated_base_recovers_only_the_complete_unextended_document(count):
    expected = _edid()
    data = _edid(count=count) + expected
    report, draft = interchange.review_file_recovery(data, "bin")
    assert draft == expected and report["first_extension_count"] == count
    assert report["kind"] == "duplicate-base" and report["copies"] == 2
    assert report["checksums"] == report["issues"] == []
    assert report["input_bytes"] == 256 and report["size_bytes"] == 128
    assert report["decoded_sha256"] == report["draft_sha256"] == hashlib.sha256(expected).hexdigest()
    assert report["input_sha256"] == hashlib.sha256(data).hexdigest() and not report["can_activate"]
    with pytest.raises(ValueError, match="base EDID"):
        interchange.import_edid(data)


@pytest.mark.parametrize("encoding", ["ascii", "utf-8-sig", "utf-16"])
def test_matching_inf_documents_require_exact_repetition(encoding):
    raw = _edid(_cta("41 04"))
    one = interchange.export_edid(raw, "inf").decode("ascii").encode(encoding)
    report, draft = interchange.review_file_recovery(one * 3, "inf")
    assert draft == raw and report["kind"] == "repeated-inf" and report["copies"] == 3
    assert report["input_sha256"] == hashlib.sha256(one * 3).hexdigest()
    assert report["decoded_sha256"] == report["draft_sha256"] == hashlib.sha256(raw).hexdigest()
    assert not report["can_activate"] and report["can_repair"] and not report["checksums"]
    with pytest.raises(ValueError):
        interchange.import_edid(one * 3)
    with pytest.raises(ValueError):
        interchange.review_copy_recovery(one + one[:-1])


def test_recovery_requires_matching_complete_declared_cru_slots():
    raw = _edid(_block(b"\x10\x01"))
    data = b"MZ" + _MARKER + raw.ljust(1024, b"\0") + _MARKER + raw.ljust(1024, b"~") + bytes(8)
    report, draft = interchange.review_file_recovery(data)
    assert draft == raw and report["kind"] == "repeated-slot" and report["copies"] == 2
    assert not report["can_activate"] and report["checksums"] == []
    assert report["input_sha256"] == hashlib.sha256(data).hexdigest()
    assert report["draft_sha256"] == hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="single CRU"):
        interchange.import_edid(data)


def test_copy_recovery_never_guesses_missing_data_or_picks_a_conflicting_copy():
    base = _edid()
    other = _edid(foreign=True)
    raw = _edid(_cta("41 04"))
    inf = interchange.export_edid(raw, "inf")
    slot = _MARKER + raw.ljust(1024, b"\0")
    for data in (
        base[:-1], raw[:-2], _damaged(raw, 0)[:-1], _edid(count=2) + raw[128:-1],
        _edid(bytes(128))[:-1], raw, base + other, base + base + base,
        _edid(count=2) + base, _damaged(base, 0) + base, base + _damaged(base, 0),
        inf, inf + interchange.export_edid(other, "inf"), inf + inf.replace(b"Provider", b"provider"),
        (_reg(0, base) + b"\r\n") * 2, b"MZ" + slot, b"MZ" + slot + slot[:-1],
        b"MZ" + slot + _MARKER + other.ljust(1024, b"\0"), b"MZ" + slot + slot + _MARKER,
        b"MZ" + slot[:500] + slot, b"MZ" + (_MARKER + _damaged(raw, 1).ljust(1024, b"~")) * 2,
    ):
        with pytest.raises(ValueError):
            interchange.review_copy_recovery(data)
    for data, fmt in [(base * 2, "inf"), (inf * 2, "bin"), (b"MZ" + slot * 2, "dat"), (raw[:-1], "bad")]:
        with pytest.raises(ValueError):
            interchange.review_copy_recovery(data, fmt)
    for data in (_damaged(raw, 1), raw, raw[:-2], base + other):
        assert interchange.review_file_recovery(data) == interchange.review_recovery(data)


@pytest.mark.parametrize("kind", ["missing-checksum", "duplicate-base", "repeated-inf", "repeated-slot"])
def test_copy_recovery_cli_is_an_exclusive_offline_operation(tmp_path, capsys, kind):
    data, expected, _ = _repeated_input(kind)
    source, target = tmp_path / "input", tmp_path / "recovered.bin"
    source.write_bytes(data)
    assert cli.main(["inspect", str(source), "--recovery"]) == 0
    summary = capsys.readouterr().out
    assert hashlib.sha256(data).hexdigest() in summary and hashlib.sha256(expected).hexdigest() in summary
    assert cli.main(["inspect", str(source), "--recovery", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["kind"] == kind and report["can_repair"] and not report["can_activate"]
    args = ["modify", str(source), "-o", str(target), "--recover-copy", "--json"]
    for flags in (
        [], ["--draft", "--backup"], ["--draft", "--output-format", "dat"], ["--draft", "--default-extension", "1"],
        ["--draft", "--repair-checksums"], ["--draft", "--repair-speakers"], ["--draft", "--cru-mask"],
    ):
        assert cli.main([*args, *flags, "--confirm"]) != 0 and not target.exists()
        capsys.readouterr()
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, "--draft", action]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["draft_sha256"] == report["draft_sha256"] and not result["can_activate"]
        assert result["written"] == target.exists() == (action == "--confirm")
    assert cli.main([*args, "--draft", "--confirm"]) != 0
    assert source.read_bytes() == data and target.read_bytes() == expected


@pytest.mark.parametrize("fmt", ["bin", "inf", "dat", "hex", "txt", "csv"])
def test_recovery_decodes_exact_blocks_and_only_changes_checksum_bytes(fmt):
    raw = _edid(_cta("41 04"), _cta("41 10"))
    damaged = _damaged(raw, 0, 2)
    if fmt == "inf":
        wire = _rows(fmt, damaged, 0, 1, 2)
    else:
        wire = damaged if fmt == "bin" else interchange._encode_text(damaged, fmt)
    report, draft = interchange.review_recovery(wire)
    assert draft == raw
    assert report["input_sha256"] == hashlib.sha256(wire).hexdigest()
    assert report["decoded_sha256"] == hashlib.sha256(damaged).hexdigest()
    assert report["draft_sha256"] == hashlib.sha256(raw).hexdigest() and not report["can_activate"]
    assert report["checksums"] == [
        {"block": i, "offset": pos, "stored": damaged[pos], "computed": raw[pos]} for i, pos in ((0, 127), (2, 383))
    ]
    with pytest.raises(ValueError):
        interchange.import_edid(wire)


def test_recovery_rejects_partial_nested_ambiguous_or_already_valid_data():
    valid = _edid(_cta("41 04"))
    nested = bytearray(_nested("41 04"))
    nested[5 + nested[2]] ^= 1
    for raw in (
        valid[:-1], valid + b"\0", _damaged(_edid(_edid()), 1), _edid(bytes(nested)),
        _damaged(_edid(bytes(128)), 0), _damaged(_edid(count=1), 0),
    ):
        report, draft = interchange.review_recovery(raw)
        assert draft is None and not report["can_repair"] and report["issues"]
    report, draft = interchange.review_recovery(valid)
    assert not report["issues"] and draft is None
    with pytest.raises(ValueError, match="at most 256 blocks"):
        interchange.review_recovery(_edid(*[_cta("")] * 255) + _cta(""))
    for wire in (b"MZ" + valid, _reg(0, valid[:128]) + b"\n" + _reg(0, valid[:128]), _dat(valid)[:-10]):
        with pytest.raises(ValueError):
            interchange.review_recovery(wire)


@pytest.mark.parametrize("condition", ["disconnected", "damaged-slot", "missing-edid"])
def test_cli_clear_reports_offline_capture_without_suggesting_replay(single, live, capsys, condition):
    device = live.device
    disconnected = condition == "disconnected"
    missing = condition == "missing-edid"
    prior = device.previous if missing else device.previous[:91]
    device.node().write_bytes(prior)
    if disconnected:
        live.status.write_bytes(b"disconnected\n")
    if missing:
        live.active.write_bytes(b"")
    args = ["clear-override", DP, "--disconnected" if disconnected else "--rescan"]
    preview, key = test_cli_review.review_output(args, capsys)
    assert hashlib.sha256(prior).hexdigest() in preview
    assert ("Recovery will remain unverified" in preview) is missing
    assert not device.commands and not live.notices and not device.backup.exists()

    assert cli.main([*args, *key]) == (1 if missing else 0)
    output = capsys.readouterr()
    capture, = device.backup.glob("*.recovery.json")
    assert json.loads(capture.read_bytes()) == {
        "connector": DP, "offline_only": True, "override_hex": prior.hex(),
        "edid_hex": "" if disconnected or missing else device.original.hex(),
    }
    assert "restore-override" not in output.out + output.err
    if missing:
        assert "Recovery unverified. The override was cleared." in output.err
        assert "Check the display and override-status" in output.err and str(capture) in output.err
    elif disconnected:
        assert f"Cleared the disconnected override on {DP}. No mode scan." in output.out
        assert f"offline inspection only at {str(capture)!r}" in output.out
        assert "Startup settings remain in place" in output.out
    else:
        assert f"Backup: {capture}" in output.out and "Override SHA-256: none" in output.out
        assert "The live slot is empty. Check the picture." in output.out
    assert device.commands == [b"reset"] and not device.node().read_bytes()
    assert live.notices == ([] if disconnected else [DP])


@pytest.mark.parametrize("ports", [(DP,), (HDMI, DP)])
def test_cli_kept_reprobe_prints_a_working_undo_for_each_display(single, recovery, tmp_path, capsys, ports):
    device = recovery.device
    slots = {DP: device.previous, HDMI: device.candidate}
    for port in ports:
        device.node(port).write_bytes(slots[port])
    args = ["reprobe", *ports, "--backup-dir", str(tmp_path / "display backups")]
    assert cli.main([*args, *test_cli_review.approval(args, capsys)]) == 0
    output = capsys.readouterr().out
    assert output.count("Type KEEP") == 1 and "within 30s" in output
    assert recovery.notices == list(ports) and not device.commands
    previews = [shlex.split(line)[-3:] for line in output.splitlines() if line.startswith("Preview recovery with ")]
    undos = [shlex.split(line)[-3:] for line in output.splitlines() if line.startswith("To undo: ")]
    for port, preview, undo in zip(ports, previews, undos, strict=True):
        assert f"{port}  connected=True  override active=True" in output
        assert f"DRM property SHA-256: {hashlib.sha256(slots[port]).hexdigest()}" in output
        assert preview == ["restore-override", undo[1], "--dry-run"]
        assert undo == ["restore-override", preview[1], "--confirm"]
        assert cli.main(preview) == 0
        plan = capsys.readouterr().out
        assert f"Dry run for {port}." in plan and "--review-sha256" in plan
        assert (device.drm / port / "edid").read_bytes() == slots[port]
        assert cli.main(undo) == 0
        assert f"Restored the previous override state on {port}." in capsys.readouterr().out
        assert (device.drm / port / "edid").read_bytes() == device.original
        assert device.node(port).read_bytes() == slots[port]


def test_recovery_cli_distinguishes_clean_truncated_and_repairable_files(tmp_path, capsys):
    raw = _edid(_cta("41 04"))
    source, output = tmp_path / "panel.bin", tmp_path / "repaired.bin"
    for data, expected in ((raw, "No checksum corrections"), (raw[:-2], "No available file repair")):
        source.write_bytes(data)
        assert cli.main(["inspect", str(source), "--recovery"]) == 0
        summary = capsys.readouterr().out
        assert expected in summary and "Offline draft SHA-256" not in summary
    damaged = _damaged(raw, 1)
    source.write_bytes(damaged)
    args = ["modify", str(source), "--repair-checksums", "--draft", "-o", str(output), "--confirm"]
    assert cli.main(args) == 0
    summary = capsys.readouterr().out
    assert f"Block 1 at byte 255: 0x{damaged[-1]:02X} -> 0x{raw[-1]:02X}" in summary
    assert hashlib.sha256(raw).hexdigest() in summary and f"Written {len(raw)} bytes to {output}" in summary
    assert source.read_bytes() == damaged and output.read_bytes() == raw


def test_recovery_cli_requires_explicit_binary_draft_and_confirmation(tmp_path, capsys):
    raw = _edid(_cta("41 04"))
    damaged = _dat(_damaged(raw, 0, 1))
    source, target = tmp_path / "damaged.dat", tmp_path / "draft.bin"
    source.write_bytes(damaged)
    assert cli.main(["inspect", str(source), "--recovery", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["can_repair"] and not report["can_activate"]
    args = ["modify", str(source), "-o", str(target), "--repair-checksums", "--json"]
    for flags in ([], ["--draft", "--backup"], ["--draft", "--output-format", "dat"], ["--draft", "--cru-mask"]):
        assert cli.main([*args, *flags, "--confirm"]) != 0 and not target.exists()
        capsys.readouterr()
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, "--draft", action]) == 0
        written = json.loads(capsys.readouterr().out)
        assert written["draft_sha256"] == report["draft_sha256"]
        assert target.exists() == written["written"] == (action == "--confirm")
    assert source.read_bytes() == damaged and target.read_bytes() == raw


def test_reviewed_replacement_requires_current_ticket_and_recovery_never_issues_one():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    original = _edid(_cta("41 04"))
    expected = _edid(_cta("41 04"), _cta("41 10"))
    source = client.post("/api/parse", json={"edid_hex": original.hex()}).json

    def request(**changes):
        packet = {**delivery(source), **changes}
        return client.post("/api/import", data={
            "file": (io.BytesIO(_reg(2, expected[256:])), "rows.inf"),
            "replace_extensions": (io.BytesIO(json.dumps(packet).encode()), "current.json"),
        })

    assert request(review_token="wrong").status_code == 409
    assert request(edid_hex=expected.hex()).status_code == 409
    assert request(original_hex=expected.hex()).status_code == 409
    review = request().json
    assert review["origin"] == source["origin"] and review["edid_hex"] == expected.hex()
    assert review["restored_blocks"] == [1] and review["copied_blocks"] == [2]
    damaged = _damaged(original, 0)
    result = client.post("/api/import/recovery", data={"file": (io.BytesIO(damaged), "bad.bin")}).json
    assert result["draft_hex"] == original.hex() and not result["can_activate"]
    assert not set(result).intersection({"origin", "review_token", "connector", "edid_hex"})


@pytest.mark.e2e
@pytest.mark.parametrize("clipboard", [False, True], ids=["file", "paste"])
def test_browser_cru_mask_file_and_paste_have_the_same_review(display_page, clipboard):
    from tests import test_organizer_browser as expert

    target = _edid()
    expected = _edid(descriptors=_NAME + _DUMMY * 2)
    other = _NAME.replace(b"Local", b"Other")
    donor = _established(_edid(descriptors=other + _DUMMY * 2, foreign=True), "d0 30 80")
    page = expert.start(display_page, donor if clipboard else target)
    if clipboard:
        _open_import_menu(page)
        page.locator("#copy-resolution-set").click()
        display_page.upload(target)
        page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
        page.get_by_label("Pasted established timings").select_option("cru")
        page.locator("#paste-resolution-set").click()
    else:
        _open_import_menu(page)
        expert.control(page, "copy_resolutions").click()
        dialog = expert.dialog(page)
        dialog.locator('input[type="file"]').set_input_files({
            "name": "source.dat", "mimeType": "text/plain", "buffer": _dat(donor),
        })
        dialog.locator("details.ew-cru-details > summary").click()
        dialog.locator("#copy-cru-mask").check()
        assert dialog.get_by_label("Name and serial text", exact=True).is_disabled()
    text = expert.review(page, direct=clipboard)
    assert "11 standard preset modes" in text and hashlib.sha256(expected).hexdigest() in text
    assert expert.current(page) == target
    expert.accept(page)
    assert expert.current(page) == expected and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_browser_replacement_fills_gaps_from_original_and_keeps_edited_base(display_page, fmt):
    from tests import test_organizer_browser as expert

    first, last = _cta("42 04 10"), _cta("42 01 13")
    original = _edid(first, last)
    edited = set_base_features(parse_edid(original), gamma=2.3).raw
    expected = edited[:128] + first + _cta("41 13")
    page = expert.start(display_page, original)
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([{type:"set_base_features",params:{gamma:2.3}}]));
    }""")
    _open_import_menu(page)
    page.get_by_role("button", name="Replace overrides", exact=True).click()
    expert.dialog(page).get_by_label("Extension-only INF or DAT file").set_input_files({
        "name": "rows." + fmt, "mimeType": "text/plain", "buffer": _rows(fmt, expected, 2),
    })
    summary = expert.review(page)
    assert "Original blocks restored · 1" in summary and "Supplied blocks · 2" in summary
    assert expert.current(page) == edited
    expert.accept(page)
    assert expert.current(page) == expected
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, None]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == original.hex()
    assert not display_page.bodies("/api/write")


def test_cru_partial_binary_export_requires_a_review_and_eligible_defaults():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    catalog = client.get("/api/catalog").json
    assert "cru-bin" in catalog["default_export_formats"] and "cru-bin" not in catalog["export_formats"]
    original = _edid(_cta("41 10"), _cta("41 04"), _cta("41 01"))
    edited = _edid(_cta("41 10"), _cta("41 13"), _cta("41 01"))
    source = client.post("/api/modify", json={
        "edid_hex": original.hex(),
        "modifications": [{"type": "set_video_mode", "extension": 2, "params": {"index": 0, "vic": 19}}],
    }).json
    ticket = delivery(source, original.hex())

    def export(**options):
        return client.post("/api/export", json={**ticket, "format": "cru-bin", **options})

    assert export().status_code == 400
    assert export(default_extensions=[]).status_code == 400
    assert export(default_extensions=[2]).status_code == 400
    assert export(default_extensions=[1], draft=True).status_code == 400
    assert export(default_extensions=[1], format="bin").status_code == 400
    assert export(default_extensions=[1], review_token="wrong").status_code == 409
    result = export(default_extensions=[3, 1])
    assert result.status_code == 200 and result.mimetype == "application/octet-stream"
    assert result.headers["Content-Disposition"] == "attachment; filename=edid-cru-defaults.bin"
    assert result.data == edited[:128] + bytes(128) + edited[256:384]
    assert interchange.resolve_defaults(original, result.data) == (edited, (1, 3))
    assert export(format="bin").data == edited
    assert client.post("/api/export", json=ticket).data == edited


@pytest.mark.e2e
def test_browser_partial_binary_requires_explicit_selection_and_keeps_ordinary_bin_complete(display_page):
    from tests import test_organizer_browser as expert

    original = _edid(_cta("41 10"), _cta("41 04"), _cta("41 01"))
    page = expert.start(display_page, original)
    selector = page.locator("#mod-export-format")
    panel = page.locator("#mod-export-defaults")
    action = page.locator("#export-download")
    draft = page.locator("#mod-export-draft")
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    draft.check()
    selector.select_option("cru-bin")
    assert panel.is_visible() and action.is_disabled() and draft.is_disabled() and not draft.is_checked()
    assert "cannot be installed on Linux" in panel.inner_text()
    first, last = (panel.locator(f"#mod-export-default-{index}") for index in (1, 3))
    first.check()
    assert action.is_enabled()
    first.uncheck()
    assert action.is_disabled()
    first.check()
    selector.select_option("bin")
    assert panel.is_hidden() and not draft.is_disabled() and action.is_enabled()
    selector.select_option("cru-bin")
    assert action.is_disabled() and not first.is_checked()
    first.check()
    last.check()
    status = panel.get_by_role("status").inner_text()
    assert "Block 1 will be blank." in status and "Block 3 will be omitted." in status
    assert "384 bytes" in status and "Resolve defaults" in status
    assert not display_page.bodies("/api/export")
    with page.expect_download() as partial:
        action.click()
    assert partial.value.suggested_filename == "edid-cru-defaults.bin"
    saved = partial.value.path().read_bytes()
    assert saved == original[:128] + bytes(128) + original[256:384]
    assert interchange.resolve_defaults(original, saved) == (original, (1, 3))
    sent, = display_page.bodies("/api/export")
    assert sent["format"] == "cru-bin" and sent["default_extensions"] == [1, 3] and not sent["draft"]
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    assert selector.input_value() == "bin" and panel.is_hidden()
    with page.expect_download() as complete:
        action.click()
    assert complete.value.suggested_filename == "edid-modified.bin"
    assert complete.value.path().read_bytes() == original
    assert "default_extensions" not in display_page.bodies("/api/export")[-1]
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_partial_binary_rejects_an_unblanked_default_block(display_page):
    from tests import test_organizer_browser as expert

    original = _edid(_cta("41 10"), _cta("41 04"))
    page = expert.start(display_page, original)
    page.route("**/api/export", lambda route: route.fulfill(content_type="application/octet-stream", body=original))
    downloads = []
    page.on("download", downloads.append)
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    page.locator("#mod-export-format").select_option("cru-bin")
    page.locator("#mod-export-default-1").check()
    page.locator("#export-download").click()
    page.locator("#warning-text", has_text="did not match the reviewed EDID").wait_for()
    assert not downloads and expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_copies_partial_override_then_exports_the_same_physical_inf_rows(display_page):
    from tests import test_organizer_browser as expert

    first, last = _cta("41 10"), _cta("41 01")
    original = _edid(first, _cta("42 04 13"), last)
    expected = _edid(first, _cta("41 13"), last, descriptors=_NAME + _DUMMY * 2)
    donor = _established(expected, "d0 30 80")
    page = expert.start(display_page, original)
    _open_import_menu(page)
    expert.control(page, "copy_resolutions").click()
    dialog = expert.dialog(page)
    dialog.locator('input[type="file"]').set_input_files({
        "name": "partial.inf", "mimeType": "text/plain", "buffer": _rows("inf", donor, 0, 2),
    })
    dialog.locator("details.ew-cru-details > summary").click()
    dialog.locator("#copy-cru-mask").check()
    dialog.locator("#copy-resolve-defaults").check()
    review = expert.review(page)
    assert "Source extensions filled from the original before copying · 1, 3" in review
    assert expert.current(page) == original
    expert.accept(page)
    assert expert.current(page) == expected
    _open_export_cru(page)
    page.locator("#mod-export-format").select_option("inf")
    for index in (1, 3):
        page.locator(f"#mod-export-default-{index}").check()
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert download.value.suggested_filename == "edid-cru-defaults.inf"
    saved = download.value.path().read_bytes()
    assert [line for line in saved.splitlines() if line.startswith(b"HKR,")] == [
        _reg(0, expected[:128]), _reg(2, expected[256:384]),
    ]
    assert interchange.resolve_defaults(original, saved) == (expected, (1, 3))
    assert expert.current(page) == expected and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_recovery_download_leaves_the_active_document_untouched(display_page):
    from tests import test_organizer_browser as expert

    original = _edid()
    page = expert.start(display_page, original)
    raw = _edid(_cta("41 10"), foreign=True)
    with page.expect_file_chooser() as picker:
        browser_workspace.open_header_menu_item(page, "#recover-file-btn")
    picker.value.set_files({"name": "bad.dat", "mimeType": "text/plain", "buffer": _dat(_damaged(raw, 0, 1))})
    page.locator("#download-recovery").wait_for()
    review = page.locator("#modal-body").inner_text()
    assert "byte 127" in review and "byte 255" in review and hashlib.sha256(raw).hexdigest() in review
    with page.expect_download() as download:
        page.locator("#download-recovery").click()
    assert download.value.path().read_bytes() == raw
    assert download.value.suggested_filename == "edid-recovered-draft.bin"
    assert expert.current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/modify")


def test_cru_file_copy_requires_current_review_and_returns_only_an_offline_draft():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    target = _edid(_cta("65 03 0c 00 10 00"))
    donor = _edid(_cta("65 03 0c 00 20 00"), foreign=True)
    expected = target[:128] + donor[128:]
    source = client.post("/api/parse", json={"edid_hex": target.hex()}).json

    def request(raw=donor, **changes):
        packet = {**delivery(source), **changes}
        return client.post("/api/import", data={
            "file": (io.BytesIO(_dat(raw)), "source.dat"),
            "cru_file_copy": (io.BytesIO(json.dumps(packet).encode()), "working.json"),
        })

    assert request(review_token="wrong").status_code == 409
    assert request(edid_hex=donor.hex()).status_code == 409
    assert request(original_hex=donor.hex()).status_code == 409
    assert request(confirm=True).status_code == 400
    assert request(retained_name="Overwrite").status_code == 400
    assert request(_damaged(donor, 1)).status_code == 400
    report = request().json
    assert report["draft_hex"] == expected.hex() and report["can_activate"] is False
    assert not set(report).intersection({"origin", "review", "review_token", "connector", "edid_hex"})
    for key, data in (("input", _dat(donor)), ("target", target), ("donor", donor), ("draft", expected)):
        assert report[key + "_sha256"] == hashlib.sha256(data).hexdigest()
    assert [row["offset"] for row in report["diff"]["byte_changes"]] == ["0x0088", "0x00FF"]
    assert request().json == report  # The working review remains usable.


def _choose_cru_file(page, donor):
    _open_export_cru(page)
    with page.expect_file_chooser() as picker:
        page.get_by_role("button", name="CRU file copy…", exact=True).click()
    picker.value.set_files({"name": "source.dat", "mimeType": "text/plain", "buffer": _dat(donor)})


@pytest.mark.e2e
def test_browser_cru_file_copy_restores_edited_hidden_text_only_in_the_download(display_page):
    from tests import test_organizer_browser as expert

    page = expert.start(display_page, _edid())
    donor = _edid(descriptors=(_NAME + _SERIAL).replace(b"Local", b"Other") + _DUMMY, foreign=True)
    hidden = _edid(descriptors=_DUMMY * 3)
    expected = _edid(descriptors=_NAME.replace(b"Local", b"Saved") + _SERIAL.replace(b"Local", b"Typed") + _DUMMY)
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([{type:"set_property_inclusion",
            params:{include:[], name:"Saved panel", text_serial:"Typed 123"}}]));
    }""")
    assert expert.current(page) == hidden
    before = page.evaluate("EDIDWIZ.workspace.snapshot()")
    _choose_cru_file(page, donor)
    page.locator("#download-cru-file").wait_for()
    body = page.locator("#modal-body")
    text = body.inner_text()
    assert "Saved panel" in text and "Typed 123" in text
    assert "Other panel" not in text and "Other 123" not in text
    assert hashlib.sha256(expected).hexdigest() in text
    body.get_by_text("See every changed byte", exact=True).click()
    assert body.locator(".diff-byte-pane").inner_text().splitlines() == [
        f"0x{i:04X}  0x{old:02X} → 0x{new:02X}"
        for i, (old, new) in enumerate(zip(hidden, expected, strict=True)) if old != new
    ]
    with page.expect_download() as download:
        page.locator("#download-cru-file").click()
    assert download.value.path().read_bytes() == expected
    assert page.evaluate("EDIDWIZ.workspace.snapshot()") == before
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_cru_file_copy_cannot_follow_a_change_of_display(display_page):
    from tests import test_organizer_browser as expert

    page = expert.start(display_page, _edid())
    display_page.delay.add("/api/import")
    with page.expect_request("**/api/import"):
        _choose_cru_file(page, _edid(_cta("41 10"), foreign=True))
    page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", browser_workspace.ALT)
    with page.expect_response("**/api/import") as response:
        display_page.release()
    assert response.value.ok
    assert page.locator("#modal-root").is_hidden()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == browser_workspace.ALT
    assert expert.current(page) == display_page.devices[browser_workspace.ALT]
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_cru_file_copy_preserves_the_bound_display_and_edited_document(display_page):
    from tests import test_organizer_browser as expert

    original = _edid(_cta("65 03 0c 00 10 00"))
    donor = _edid(_cta("65 03 0c 00 20 00"), foreign=True)
    edited = set_base_features(parse_edid(original), gamma=2.3).raw
    expected = edited[:128] + donor[128:]
    display_page.devices[browser_workspace.PORT] = original
    display_page.page.evaluate("() => EDIDWIZ.workspace.refreshConnectors(true)")
    page = expert.start(display_page, original, live=True)
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([{type:"set_base_features",params:{gamma:2.3}}]));
    }""")
    current = "EDIDWIZ.workspace.snapshot()"
    before = page.evaluate(current)
    assert expert.current(page) == edited
    modifications = len(display_page.bodies("/api/modify"))

    _choose_cru_file(page, donor)
    page.locator("#download-cru-file").wait_for()
    body = page.locator("#modal-body")
    text = body.inner_text()
    assert "timings and their image sizes" in text and "manufacturer timing bits" in text
    assert "complete extensions" in text and "HDMI physical address" in text
    assert "2 changed bytes" in text
    for raw in (_dat(donor), donor, edited, expected):
        assert hashlib.sha256(raw).hexdigest() in text
    body.get_by_text("See every changed byte", exact=True).click()
    assert "0x0088  0x10 → 0x20" in body.locator(".diff-byte-pane").inner_text()
    footer = page.locator("#modal-footer")
    assert footer.locator("button").all_text_contents() == ["Cancel", "Download offline draft"]
    footer.get_by_role("button", name="Cancel", exact=True).click()
    page.locator("#download-cru-file").wait_for(state="detached")
    assert page.evaluate(current) == before
    _choose_cru_file(page, donor)
    with page.expect_download() as download:
        page.locator("#download-cru-file").click()
    assert download.value.suggested_filename == "edid-cru-copy-draft.bin"
    assert download.value.path().read_bytes() == expected
    assert page.evaluate(current) == before and page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert all(not body["modifications"] for body in display_page.bodies("/api/modify")[modifications:])
    assert not display_page.bodies("/api/write")


def _repeated_input(kind: str) -> tuple[bytes, bytes, str]:
    raw = _edid(_cta("41 10"), foreign=True)
    if kind == "missing-checksum":
        return raw[:-1], raw, "bin"
    if kind == "duplicate-base":
        return raw[:128] + _edid(foreign=True), _edid(foreign=True), "bin"
    if kind == "repeated-inf":
        return interchange.export_edid(raw, "inf") * 2, raw, "inf"
    assert kind == "repeated-slot"
    slot = _MARKER + raw.ljust(1024, b"\0")
    return b"MZ" + slot * 2, raw, "exe"


@pytest.mark.parametrize("kind", ["missing-checksum", "duplicate-base", "repeated-inf", "repeated-slot"])
def test_recover_copy_review_supplies_no_delivery_authority(kind):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())
    data, raw, ext = _repeated_input(kind)
    row = client.post("/api/import/recovery", data={"file": (io.BytesIO(data), "file." + ext)}).json
    assert row["kind"] == kind and row["input_sha256"] == hashlib.sha256(data).hexdigest()
    assert row["draft_hex"] == raw.hex() and row["draft_sha256"] == hashlib.sha256(raw).hexdigest()
    assert row["can_repair"] and not row["can_activate"]
    assert not set(row).intersection({"origin", "review_token", "connector", "edid_hex", "original_hex"})


@pytest.mark.e2e
@pytest.mark.parametrize(("kind", "notice"), [
    ("missing-checksum", "Missing final checksum"),
    ("duplicate-base", "Matching base blocks"),
    ("repeated-inf", "Repeated monitor INF copies"),
    ("repeated-slot", "The installer was never run"),
])
def test_browser_extracts_one_complete_copy_without_replacing_the_active_edid(display_page, kind, notice):
    from tests import test_organizer_browser as expert

    original = _edid()
    page = expert.start(display_page, original)
    data, raw, ext = _repeated_input(kind)
    with page.expect_file_chooser() as picker:
        browser_workspace.open_header_menu_item(page, "#recover-file-btn")
    picker.value.set_files({"name": "input." + ext, "mimeType": "application/octet-stream", "buffer": data})
    page.locator("#download-recovery").wait_for()
    review = page.locator("#modal-body").inner_text()
    assert notice in review and hashlib.sha256(data).hexdigest() in review and hashlib.sha256(raw).hexdigest() in review
    assert ("byte 255" if kind == "missing-checksum" else "2 found") in review
    with page.expect_download() as download:
        page.locator("#download-recovery").click()
    assert download.value.path().read_bytes() == raw
    assert expert.current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/modify")


def test_stage3a_rollback_replays_previous_override_on_policy_warning(live, monkeypatch, caplog):
    import logging

    from edid_wizard import system

    device = live.device
    device.node().write_bytes(device.previous)
    real_validate = system.validate_connector_candidate
    block_policy = False

    def check_policy(connector, original, candidate, **kwargs):
        if block_policy and candidate == device.previous:
            raise ValueError("strict 0.5.2 policy check")
        return real_validate(connector, original, candidate, **kwargs)

    monkeypatch.setattr(system, "validate_connector_candidate", check_policy)
    with (
        caplog.at_level(logging.WARNING),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
    ):
        block_policy = True
    assert device.node().read_bytes() == device.previous
    assert live.active.read_bytes() == device.original
    assert any("Replaying previous working override" in r.message for r in caplog.records)


def test_stage3a_rollback_still_clears_slot_on_capacity_failure(live, monkeypatch):
    from edid_wizard import system

    device = live.device
    device.node().write_bytes(device.previous)
    real_capacity = system.validate_driver_capacity
    block_capacity = False

    def check_capacity(connector, data, **kwargs):
        if block_capacity and data == device.previous:
            raise ValueError("override exceeds driver capacity")
        return real_capacity(connector, data, **kwargs)

    monkeypatch.setattr(system, "validate_driver_capacity", check_capacity)
    with (
        pytest.raises((ValueError, system.OverrideRollbackError)),
        system.write_trial(DP, device.candidate, confirm=True, activate=True, **device.options),
    ):
        block_capacity = True
    assert device.node().read_bytes() == b""
