"""One bad timing must remain visible without hiding other, independent wire slots."""

from __future__ import annotations

import pytest

from edid_wizard.diagnostics import drm_mode_issues, observations
from edid_wizard.editor import inspect_document
from edid_wizard.layout import EDID_HEADER, checksum_block, encode_cta, encode_displayid, pack_displayid
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.signals import Inventory, displayid_signals, inventory
from edid_wizard.validation import validate_candidate, validate_export
from edid_wizard.video_formats import decode_video_formats, video_format_signals

_DTD = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
_BAD_DTD = _DTD[:8] + b"\xff" + _DTD[9:]
_TYPE_VII = bytes.fromhex("134402 84 7f07 1701 5780 2b00 3704 2c00 0380 0400")
_CVT = bytes.fromhex("1b 24 28")


def _base() -> bytearray:
    base = bytearray(128)
    base[:10] = EDID_HEADER + b"\x1e\x6d"
    base[18:21] = bytes([1, 4, 128])
    base[38:54] = b"\x01\x01" * 8
    base[54:72] = _DTD
    return base


def _document(extension: bytes) -> EdidData:
    base = _base()
    base[126] = 1
    return parse_edid(checksum_block(base) + extension)


def _section(*records: bytes) -> bytes:
    return pack_displayid(bytes.fromhex("70 20 00 02").ljust(128, b"\0"), records)


def _cta(records: bytes, *, nested: bool = False, tail: bytes = b"") -> EdidData:
    if nested:
        return _document(_section(encode_displayid(0x81, 0, records)))
    header = bytes([2, 3, 4 + len(records), 0])
    return _document(checksum_block((header + records + tail).ljust(128, b"\0")))


def _incomplete(doc: EdidData) -> Inventory:
    before = doc.raw
    found = inventory(doc)
    assert found.unresolved
    report = inspect_document(doc)
    assert report["unresolved"] == found.unresolved and len(report["modes"]) == len(found.modes)
    assert doc.raw == before
    with pytest.raises(ValueError, match="Cannot verify all video modes"):
        found.require_complete()
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError):
            check(before, before)
    return found


def test_invalid_standard_code_does_not_hide_base_timings() -> None:
    base = _base()
    base[19] = 3
    base[38:42] = bytes.fromhex("01 20 61 40")
    base[72:90] = _DTD
    found = _incomplete(parse_edid(checksum_block(base)))
    assert [(m.source, m.record) for m in found.modes] == [("Standard", 1), ("DTD", 0), ("DTD", 1)]
    assert len(found.unresolved) == 1
    assert "byte 38 (01 20)" in found.unresolved[0] and "GTF" in found.unresolved[0]


def test_zero_front_porch_in_legacy_standard_code_is_visible() -> None:
    base = _base()
    base[19] = 3
    base[38:40] = bytes.fromhex("01 ff")
    doc = parse_edid(checksum_block(base))
    mode, dtd = inventory(doc).modes
    assert mode.source == "Standard" and mode.signal.sync[0] == 0
    assert dtd.source == "DTD"
    assert any("front porch of zero" in warning for warning in observations(doc))


def test_duplicate_native_and_ordinary_vics_retain_distinct_capability_positions() -> None:
    doc = _cta(bytes.fromhex("43 90 04 10 e2 0f 04"))
    assert doc.cta is not None
    assert [s.y420_capable for s in doc.cta.video_data_block] == [False, False, True]
    warnings = observations(doc)
    assert any("byte 7 repeats CTA VIC 16" in w and "byte 5" in w for w in warnings)
    assert not any("maps 4:2:0" in w for w in warnings)
    validate_candidate(doc.raw, doc.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_map_positions_include_unknown_slots_and_warn_when_out_of_bounds(nested: bool) -> None:
    for bit, warning in [(4, False), (8, True)]:
        doc = _cta(bytes.fromhex("43 10 00 04 e2 0f") + bytes([bit]), nested=nested)
        assert any("maps 4:2:0 support to video entry 4" in w for w in observations(doc)) is warning
    empty = _cta(bytes.fromhex("e1 0f"), nested=nested)
    assert any("without any regular CTA video entries" in w for w in observations(empty))


def test_invalid_descriptors_keep_subsequent_slots_and_preserve_all_errors() -> None:
    base = _base()
    base[54:90] = _BAD_DTD + _DTD
    base[90:108] = bytes.fromhex("00 00 00 fa 00 00 42 61 40") + b"\x01\x01" * 4 + b"\n"
    base[108:126] = bytes.fromhex("00 00 00 f8 00 01 00 00 80") + _CVT + bytes(6)
    found = _incomplete(parse_edid(checksum_block(base)))
    assert [(m.source, m.record, m.slot) for m in found.modes] == [
        ("DTD", 1, 0), ("Additional standard", 2, 1), ("CVT", 3, 11),
    ]
    assert len(found.unresolved) == 3
    for pos, issue in zip((54, 95, 114), found.unresolved, strict=True):
        assert "Block 0" in issue and f"byte {pos}" in issue


@pytest.mark.parametrize("nested", [False, True])
def test_bad_svd_preserves_vics_hdmi_and_dtd_positions(nested: bool) -> None:
    video = encode_cta(2, bytes.fromhex("01 00 61 ff 5f"))
    only_420 = encode_cta(7, bytes.fromhex("0e ff 5d"))
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 00 20 00 40 ff 01"))
    tail = b"" if nested else _BAD_DTD + _DTD
    found = _incomplete(_cta(video + only_420 + hdmi, nested=nested, tail=tail))
    assert [(m.record, m.slot, m.code) for m in found.modes if m.block and m.code] == [
        (0, 0, 1), (0, 2, 97), (0, 4, 95), (1, 1, 93), (2, 1, 1),
    ]
    assert len(found.unresolved) == (4 if nested else 5)
    assert f"CTA byte {8 if nested else 4}, VIC slot 1" in found.unresolved[0]
    assert "VIC slot 3" in found.unresolved[1]
    assert "4:2:0 only slot 0" in found.unresolved[2]
    assert "HDMI VIC slot 0" in found.unresolved[3]
    if not nested:
        assert found.modes[-1].source == "DTD" and found.modes[-1].record == 1


@pytest.mark.parametrize("nested", [False, True])
def test_bad_video_format_and_embedded_displayid_retain_their_own_slot_numbers(nested: bool) -> None:
    formats = bytes.fromhex("00 00 08")
    records = encode_cta(6, formats) + encode_cta(7, bytes.fromhex("23 01 ff 04")) + encode_cta(2, b"\x10")
    found = _incomplete(_cta(records, nested=nested))
    assert [(m.record, m.slot, m.code, m.signal.rate) for m in found.modes if m.block] == [
        (0, 1, 8, 30), (0, 1, 8, 60), (1, 1, 4, 60), (2, 0, 16, 60),
    ]
    assert len(found.unresolved) == 2
    assert "Video Format Descriptor slot 0" in found.unresolved[0]
    assert "DisplayID 0x23, slot 0" in found.unresolved[1]
    with pytest.raises(ValueError, match="RID"):
        decode_video_formats(formats)
    with pytest.raises(ValueError, match="RID"):
        tuple(video_format_signals(formats))


def test_displayid_recovers_detailed_formula_and_code_entries_without_reindexing() -> None:
    records = [
        (0x22, 0, bytes(20) + _TYPE_VII),
        (0x24, 0, bytes.fromhex("07 7f07 3704 3b 02 7f07 3704 3b")),
        (0x23, 0x49, bytes.fromhex("ffff 1000")),
    ]
    found = _incomplete(_document(_section(*(encode_displayid(*r) for r in records))))
    assert [(m.record, m.slot, m.signal.width) for m in found.modes if m.block] == [
        (0, 1, 1920), (1, 1, 1920), (2, 1, 1920),
    ]
    assert len(found.unresolved) == 3
    for (tag, flags, data), issue in zip(records, found.unresolved, strict=True):
        assert f"DisplayID 0x{tag:02X}, slot 0" in issue
        with pytest.raises(ValueError):
            tuple(displayid_signals(tag, flags, data))


def test_nested_boundary_failure_stops_at_own_record() -> None:
    nested = encode_displayid(0x81, 0, bytes.fromhex("41 10 44 61"))
    following = encode_displayid(0x22, 0, _TYPE_VII)
    found = _incomplete(_document(_section(nested, following)))
    assert [(m.source, m.code) for m in found.modes if m.block] == [("Nested 0 VIC", 16), ("DisplayID 22", None)]
    assert len(found.unresolved) == 1 and "offset 10" in found.unresolved[0]
    assert "boundary 12" in found.unresolved[0]


def test_vtb_faults_are_local_to_declared_sections_and_slots() -> None:
    body = bytes([16, 1, 2, 2, 2]) + _BAD_DTD + _DTD + b"\0\0\x80" + _CVT + bytes.fromhex("00 42 61 40")
    found = _incomplete(_document(checksum_block(body.ljust(128, b"\0"))))
    assert [(m.source, m.record) for m in found.modes if m.block] == [
        ("DTD", 1), ("VTB CVT", 1), ("VTB standard", 1),
    ]
    assert len(found.unresolved) == 3
    for pos, issue in zip((5, 41, 47), found.unresolved, strict=True):
        assert "Block 1" in issue and f"byte {pos}" in issue


def test_vtb_counted_slots_cannot_be_monitor_descriptors_or_padding() -> None:
    monitor = bytes.fromhex("00 00 00 fa 00 61 40").ljust(18, b"\0")
    body = bytes([16, 1, 1, 1, 2]) + monitor + bytes(3) + bytes.fromhex("01 01 61 40")
    found = _incomplete(_document(checksum_block(body.ljust(128, b"\0"))))
    assert [(m.source, m.record) for m in found.modes if m.block] == [("VTB standard", 1)]
    assert len(found.unresolved) == 3
    for pos, issue in zip((5, 23, 26), found.unresolved, strict=True):
        assert "Block 1" in issue and f"byte {pos}" in issue


def _legacy(revision: int, *, pair: bytes = b"\1\1", descriptor: bytes = b"") -> bytes:
    base = _base()
    base[19] = revision
    base[38:40] = pair
    base[54:126] = descriptor.ljust(72, b"\0")
    return checksum_block(base)


@pytest.mark.parametrize(("rev", "pair", "descriptor", "reason"), [
    (1, "71 40", "", "without a DMT match"),
    (2, "20 20", "", "legacy padding"),
    (4, "01 01", "00 00 00 fa 00 20 20", "legacy padding"),
    (0, "01 01", "00 00 00 fa 00 61 40", "Additional standard"),
    (0, "01 01", "00 00 00 f7 00 0a 80", "Established III"),
    (2, "01 01", "00 00 00 f8 00 01 1b 24 28", "before EDID 1.3"),
    (4, "01 01", "00 00 00 f8 00 01 1b 24 21", "reduced-blanking bit"),
])
def test_ignored_declarations_cannot_authorize_a_modeless_override(
    rev: int, pair: str, descriptor: str, reason: str,
) -> None:
    raw = _legacy(rev, pair=bytes.fromhex(pair), descriptor=bytes.fromhex(descriptor))
    doc = parse_edid(raw)
    found = inventory(doc)
    assert len(found.modes) == 1
    errors, warnings = drm_mode_issues(doc, found)
    assert errors and any(reason in warning for warning in warnings)
    validate_export(raw, raw)
    with pytest.raises(ValueError, match="No advertised video mode"):
        validate_candidate(raw, raw)


@pytest.mark.parametrize("raw", [
    _legacy(1, pair=bytes.fromhex("61 40")),
    _legacy(1, pair=bytes.fromhex("8b c0")),  # DRM's 1366x768 special case precedes DMT lookup.
    _legacy(2, pair=bytes.fromhex("71 40")),
    _legacy(4, descriptor=bytes.fromhex("00 00 00 f8 00 01 1b 24 29")),
])
def test_drm_usable_standard_and_cvt_modes_remain_eligible(raw: bytes) -> None:
    validate_candidate(raw, raw)
