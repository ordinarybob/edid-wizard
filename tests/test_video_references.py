"""CTA-861-I §§7.5.12, 7.5.18 and 7.6 across physical and embedded collections."""

import pytest

from edid_wizard._capabilities import check_declarations, declaration_issues
from edid_wizard.layout import checksum_block, cta_records, displayid_records, encode_displayid, pack_displayid
from edid_wizard.modes import DMT_STANDARD_CODES, dmt_id_from_standard
from edid_wizard.modifier.blocks import edit_record, remove_extension
from edid_wizard.modifier.cta import (
    check_reference,
    move_cta_timing,
    remove_cta_timing,
    remove_video_mode,
    set_cta_type7,
    set_cta_type8,
    set_cta_type10,
    set_native_video_resolution,
    set_video_preferences,
    set_y420_video_modes,
)
from edid_wizard.modifier.dtd import remove_detailed_timing
from edid_wizard.modifier.transfer import copy_extension
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export, validated_document
from tests.test_signal_limits_checks import edid as signal_edid
from tests.test_video_formats import _document


def _doc(base: EdidData, *blocks: bytes) -> EdidData:
    header = bytearray(base.base.raw)
    header[19] = 4
    header[126] = len(blocks)
    return parse_edid(checksum_block(header) + b"".join(blocks))


def _cta(records: str, tail: bytes = b"") -> bytes:
    data = bytes.fromhex(records)
    raw = bytes([2, 3, 4 + len(data), 0x40]) + data + tail
    return checksum_block(raw.ljust(128, b"\0"))


def _nested(*groups: str) -> bytes:
    records = [encode_displayid(0x81, 0, bytes.fromhex(group)) for group in groups]
    return pack_displayid(b"\x70\x20\0\x02" + bytes(124), records)


def _filled(base: EdidData) -> EdidData:
    header = bytearray(base.base.raw)
    header[38:54] = bytes.fromhex("31 40 45 40 61 40 71 4f 81 40 81 80 90 40 a9 40")
    return parse_edid(checksum_block(header) + base.raw[128:])


@pytest.mark.parametrize("wire", [
    "83 01 00 00", "a7 00 10 20 30 40 50 60", "e2 00 40", "ff 02" + "00" * 30, "e3 05 00 00",
    "e3 06 01 01", "e2 08 10", "e2 0d 10", "e1 0f", "e3 12 00 00", "e5 13 41 01 00 00",
    "e2 78 02", "e7 79 00 00 01 00 00 00", "e2 7a 01",
])
def test_table_123_counts_extra_instances_across_all_collections(lg_g4, wire):
    # The inspection check runs even for records with separate placement
    # constraints such as HF-EEODB, whose misplaced copies fail framing.
    primary = _cta("41 10 65 030c00 1000 " + wire)
    one = _doc(lg_g4, primary)
    two = _doc(lg_g4, primary, _nested(wire))
    three = _doc(lg_g4, primary, _nested(wire, wire))
    duplicates = [msg for msg in declaration_issues(three) if msg.startswith("Duplicate CTA")]
    assert len(duplicates) == 2 and duplicates[0] == duplicates[1]
    check_declarations(three, two)
    check_declarations(two, one)
    with pytest.raises(ValueError, match="Duplicate CTA"):
        check_declarations(one, two)
    with pytest.raises(ValueError, match="Duplicate CTA"):
        check_declarations(two, three)


@pytest.mark.parametrize("wire", [
    "65 030c00 1000", "67 d85dc4 01 00 00 00", "68 1a0000 01 30 78 01 00",
    "eb 01 46d000 40 00 00 00 00 00 00", "e6 11 46d000 00 00", "e5 01 8b8490 01",
])
def test_known_vendor_secondary_id_is_checked_in_nested_collections(lg_g4, wire):
    primary = _cta("65 030c00 1000 " + wire if wire.startswith("67 d85dc4") else wire)
    source = _doc(lg_g4, primary)
    repeated = _doc(lg_g4, primary, _nested(wire))
    with pytest.raises(ValueError, match="Duplicate CTA"):
        check_declarations(source, repeated)


def test_repeatable_records_and_distinct_vendor_layouts_remain_independent(lg_g4):
    before = _doc(lg_g4, _cta("41 10 e2 0e 61 64 123456 01 eb 01 46d000 40 00 00 00 00 00 00"))
    after = _doc(lg_g4, before.cta.raw, _nested(
        "41 04 e2 0e 60 64 123456 02 e6 11 46d000 00 00",
        "e5 01 8b8490 01 e5 01 8b8490 02",
    ))
    check_declarations(before, after)


@pytest.mark.parametrize(("first", "second"), [
    ("e2 08 10", "e2 08 04"), ("e2 0d 10", "e2 0d 04"), ("e2 0f 01", "e2 0f 02"),
])
def test_new_duplicates_block_delivery_but_allow_inspection_and_repair(lg_g4, first, second):
    before = _doc(lg_g4, _cta("42 10 04 " + first), _nested("41 1f"))
    added = edit_record(before, 2, "add", collection_index=0, wire=bytes.fromhex(second))
    validate_draft(added.raw)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Duplicate CTA"):
            validate(before.raw, added.raw)
        validate(added.raw, added.raw)
        validate(added.raw, before.raw)
    assert edit_record(added, 2, "remove", collection_index=0, position=1).raw == before.raw


def test_svr_uniqueness_is_local_to_the_priority_list(lg_g4):
    from edid_wizard.validation import validate_export_report

    source = _doc(lg_g4, _cta("42 90 04 e2 08 10"), _nested("e3 0d 04 10"))
    duplicate = _doc(lg_g4, source.cta.raw, _nested("e4 0d 10 04 10"))
    validate_export(source.raw, source.raw)
    # D3.16: repeated SVR in VFPDB is a spec_profile warning.
    rep = validate_export_report(source.raw, duplicate.raw)
    assert any(i.tier == "spec_profile" and "Repeated short video reference 16" in i.message for i in rep.warnings)
    with pytest.raises(ValueError, match="Repeated short video reference"):
        set_video_preferences(source.with_cta_collection(2, 0), [16, 4, 16])
    repaired = set_video_preferences(duplicate.with_cta_collection(2, 0), [4, 16])
    assert repaired.raw == source.raw
    validate_export(duplicate.raw, repaired.raw)


@pytest.mark.parametrize("empty", [False, True])
def test_only_first_preference_and_native_records_supply_the_summary(lg_g4, empty):
    first = "e1 0d e1 08" if empty else "e2 0d 10 e2 08 10"
    doc = _doc(lg_g4, _cta("42 10 04 " + first + " e2 0d 04 e2 08 04"))
    assert doc.cta.video_preferences == ([] if empty else [16])
    if empty:
        assert doc.cta.native_video_resolution is None
        assert all(r.error for r in doc.cta.records[1:3])
    else:
        assert doc.cta.native_video_resolution.reference == 16
    assert doc.cta.records[3].decoded == [4]
    assert doc.cta.records[4].decoded.reference == 4
    assert sum(e.startswith("Duplicate CTA") for e in declaration_issues(doc)) == 2


@pytest.mark.parametrize("svr", [0, 128, 131, 145, 161, 176, 192, 220, 253, 254, 255])
@pytest.mark.parametrize("tag", [8, 13])
def test_even_a_draft_needs_real_targets(lg_g4, svr, tag):
    doc = _doc(lg_g4, _cta("41 10"), _nested(bytes([0xE2, tag, svr]).hex()))
    with pytest.raises(ValueError, match="Short video reference"):
        validate_draft(doc.raw)


def test_vic_link_lasts_until_final_regular_or_restricted_occurrence_is_removed(lg_g4):
    source = _doc(lg_g4, _cta("42 90 db"), _nested("41 10 e2 0e 61", "e4 0d 10 61 db e2 08 61"))
    kept = remove_video_mode(source, 16)
    assert displayid_records(kept.extension(2).raw)[1].payload == bytes.fromhex("e4 0d 10 61 db e2 08 61")
    revised = remove_video_mode(kept.with_cta_collection(2, 0), 16)
    assert displayid_records(revised.extension(2).raw)[1].payload == bytes.fromhex("e3 0d 61 db e2 08 61")
    final = set_y420_video_modes(revised.with_cta_collection(2, 0), [])
    assert displayid_records(final.extension(2).raw)[0].payload == bytes.fromhex("e2 0d db")
    validate_draft(final.raw)


def test_last_video_removes_even_an_explicit_zero_bitmap(lg_g4):
    source = _doc(lg_g4, _cta("41 10"), _nested("e2 0f 00 e2 0d 10 e2 08 10"))
    revised = remove_video_mode(source, 16)
    assert not displayid_records(revised.extension(2).raw)
    validate_draft(revised.raw)


def test_reserved_svd_repair_does_not_erase_the_first_type8_reference(lg_g4):
    source = _doc(lg_g4, _cta("42 fe 10"), _nested("e3 23 01 48 e2 08 fe e2 0d fe"))
    fixed = edit_record(source, 1, "replace", position=0, wire=bytes.fromhex("41 10"))
    assert fixed.extension(2).raw == source.extension(2).raw
    validate_draft(fixed.raw)


@pytest.mark.parametrize("replacement", ["e3 23 01 48", "e4 23 29 48 00", "e4 23 01 48 4a"])
def test_only_the_first_dmt_controls_svr_254(lg_g4, replacement):
    source = _doc(lg_g4, _nested("e4 23 01 48 49"), _cta("41 10 e3 0d fe 10 e2 08 fe"))
    revised = edit_record(source, 1, "replace", collection_index=0, position=0, wire=bytes.fromhex(replacement))
    assert revised.extension(2).raw == source.extension(2).raw
    validate_draft(revised.raw)
    changed = edit_record(revised, 1, "replace", collection_index=0, position=0, wire=bytes.fromhex("e3 23 01 49"))
    assert changed.cta.video_preferences == [16] and changed.cta.native_video_resolution is None
    validate_draft(changed.raw)


@pytest.mark.parametrize("first", ["e2 23 01", "e3 23 09 48", "e3 23 41 10", "e3 23 01 ff"])
def test_missing_or_unsupported_first_dmt_cannot_borrow_a_later_code(lg_g4, first):
    source = _doc(lg_g4, _cta(first), _nested("e3 23 01 48"))
    with pytest.raises(ValueError, match="missing mode"):
        check_reference(source, 254)


def test_standard_timing_pairs_match_vesa_dmt_rev_13_table_2_1():
    # Each triplet holds a one-byte ID followed by its two Standard Timing
    # bytes. Table 2-1 and the timing sheet on p. 34 both give 11h = 61 4A.
    table = bytes.fromhex(
        "02 3119 04 3140 05 314c 06 314f 07 3159 09 4540 0a 454c 0b 454f 0c 4559 "
        "10 6140 11 614a 12 614f 13 6159 15 714f 1c 8100 1d 810f 1e 8119 20 8140 "
        "21 8159 23 8180 24 818f 25 8199 2a 9040 2b 904f 2c 9059 2f 9500 30 950f "
        "31 9519 33 a940 34 a945 35 a94a 36 a94f 37 a959 3a b300 3b b30f 3c b319 "
        "3e c140 3f c14f 41 c940 42 c94f 45 d100 46 d10f 47 d119 49 d140 4a d14f "
        "52 d1c0 53 a9c0 54 e1c0 55 81c0"
    )
    assert b"".join(bytes([k]) + pair for k, pair in sorted(DMT_STANDARD_CODES.items())) == table
    assert all(dmt_id_from_standard(v) == k for k, v in DMT_STANDARD_CODES.items())
    assert dmt_id_from_standard(bytes.fromhex("48 00")) is None


@pytest.mark.parametrize("nested", [False, True])
def test_type8_width_change_keeps_the_referenced_mode_and_every_timing(lg_g4, nested):
    t8, links = "e5 23 01 3a 3b 49", "e2 08 fe e2 0d fe"
    cta, child = (links, t8) if nested else (t8, links)
    source = _doc(_filled(lg_g4), _cta(cta), _nested(child))
    if nested:
        source = source.with_cta_collection(2, 0)
    changed = set_cta_type8(source, [58, 59, 73], wide=True)
    row = changed.displayid.nested_cta_records[0] if nested else changed.cta.records[0]
    assert row.payload == bytes.fromhex("23 09 b3 00 b3 0f d1 40")
    assert [(t.code, t.h_active, t.v_active) for t in row.decoded] == [
        (58, 1680, 1050), (59, 1680, 1050), (73, 1920, 1440),
    ]
    assert source.extension(1 if nested else 2).raw == changed.extension(1 if nested else 2).raw
    assert set_cta_type8(changed, [58, 59, 73], wide=False).raw == source.raw
    check_reference(changed, 254)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, changed.raw)


@pytest.mark.parametrize(("wire", "code", "reason"), [
    ("e4 23 09 61 4a", 17, "Established Timings"),
    ("e3 23 01 0f", 15, "Established Timings"),
    ("e4 23 09 d1 c0", 82, "CTA VIC 16"),
    ("e4 23 09 81 c0", 85, "CTA VIC 4"),
    ("e4 23 09 b3 0f", 59, "available base Standard Timing"),
    ("e3 23 01 3b", 59, "available base Standard Timing"),
    ("e4 23 09 48 00", 72, "zero-extended"),
])
def test_type8_preserves_imported_timings_and_guides_new_declarations(lg_g4, wire, code, reason):
    source = _doc(lg_g4, _cta("41 10"))
    issued = _doc(lg_g4, _cta(wire))
    assert issued.cta.displayid_enumerated_timings[0].code == code
    assert set_cta_type8(issued, [code]).raw == issued.raw
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    validate_draft(issued.raw)
    # D3.16: CTA Type VIII slot preferences are spec_profile warnings.
    for report_fn in (validate_export_report, validate_candidate_report):
        assert report_fn(issued.raw, issued.raw).ok
        rep = report_fn(source.raw, issued.raw)
        assert any(i.tier == "spec_profile" and reason in i.message for i in rep.warnings)
    if code == 59:
        check_declarations(_filled(source), _filled(issued))


@pytest.mark.parametrize("revision", [2, 3, 4])
def test_cta_type8_base_slot_advice_requires_the_same_aspect(revision):
    from tests.test_signal_limits_checks import cta, edid

    doc = parse_edid(edid(cta("e4 23 09 95 00"), revision=revision))
    assert doc.cta.displayid_enumerated_timings[0].code == 47
    issues = list(declaration_issues(doc))
    assert any("Use an available base Standard Timing slot for DMT 47" in row for row in issues) == (revision == 4)
    assert any("Linux may select a different timing" in row for row in issues) == (revision == 3)


@pytest.mark.parametrize(("wide", "limit"), [(False, 29), (True, 14)])
def test_type8_uses_all_available_timing_bytes(lg_g4, wide, limit):
    source = _doc(lg_g4, _cta("41 10"))
    ids = list(DMT_STANDARD_CODES)[:limit]
    filled = set_cta_type8(source, ids, wide=wide)
    assert [t.code for t in filled.cta.displayid_enumerated_timings] == ids
    validate_draft(filled.raw)
    with pytest.raises(ValueError, match="29 timing bytes"):
        set_cta_type8(filled, [*ids, 0x55])


_TYPE7 = "f6 22 02 14 44 02 04 7f07 1701 5780 2b00 3704 2c00 0380 0400"
_X1 = "03 ff13 9f05 31"
_X2 = "03 7f07 3704 3b"


@pytest.mark.parametrize(("old", "new"), [
    ("41 10", "42 10 04 e2 0f 02"),
    ("42 10 04", "42 04 10 e2 0f 01"),
    ("42 10 04", "42 04 10 6c 030c00 1000 00 00 20 80 02 18 60"),
    ("41 10", f"e8 2a00 {_X1} e2 0d 91"),
    (f"e8 2a00 {_X1}", f"ee 2a00 {_X1} {_X2} e2 0d 92"),
    (f"ee 2a00 {_X1} {_X2}", f"ee 2a00 {_X2} {_X1} e2 0d 91"),
    ("e3 23 01 48", "e3 23 01 49 e2 08 fe"),
    ("c2 00 07", "c2 00 08 e2 0d a6"),
])
def test_supplied_embedded_references_use_the_final_order(old, new):
    source = _document(_nested(old))
    replacement = encode_displayid(0x81, 0, bytes.fromhex(new))
    result = edit_record(source, 1, "replace", position=0, wire=replacement)
    assert result.raw == _document(_nested(new)).raw
    validate_draft(result.raw)


@pytest.mark.parametrize(("wire", "reason"), [
    (f"e8 2a00 {_X1} e2 0d 92", "missing mode"),
    ("41 04 e2 0f 02", "missing video code"),
])
def test_supplied_collection_cannot_bypass_reference_validation(wire, reason):
    replacement = encode_displayid(0x81, 0, bytes.fromhex(wire))
    result = edit_record(_document(_nested("41 10")), 1, "replace", position=0, wire=replacement)
    with pytest.raises(ValueError, match=reason):
        validate_draft(result.raw)


def test_added_collection_owns_its_links_while_moved_collections_keep_previous_targets():
    first, added = "41 10", "41 04 e2 0f 02"
    wire = encode_displayid(0x81, 0, bytes.fromhex(added))
    result = edit_record(_document(_nested(first)), 1, "add", wire=wire)
    assert result.raw == _document(_nested(first, added)).raw
    moved = edit_record(result, 1, "move", position=1, destination=0)
    assert moved.raw == _document(_nested("41 04 e2 0f 01", first)).raw
    validate_draft(moved.raw)
    copied = edit_record(moved, 1, "copy", position=0, destination=0)
    assert copied.raw == _document(_nested(added, added, first)).raw


@pytest.mark.parametrize("drop_earlier_sibling", [False, True])
def test_only_the_supplied_collection_is_exempt_from_sibling_remapping(drop_earlier_sibling):
    old = f"41 10 ee 2a00 {_X1} {_X2}"
    new = f"41 04 ee 2a00 {_X2} {_X1} e2 0d 91"
    # Removing VIC 16 deletes the earlier map and its entire collection.
    # The native target moves even though the supplied preference stays 91.
    earlier = ["e2 0f 01"] if drop_earlier_sibling else []
    source = _document(_nested(*earlier, old, "e2 08 91"))
    replacement = encode_displayid(0x81, 0, bytes.fromhex(new))
    result = edit_record(source, 1, "replace", position=len(earlier), wire=replacement)
    assert result.raw == _document(_nested(new, "e2 08 92")).raw
    validate_draft(result.raw)


def test_supplied_native_link_and_a_mixed_preference_list_in_another_block():
    old = f"42 10 04 ee 2a00 {_X1} {_X2} e3 23 01 48 c2 00 07"
    new = f"42 04 1f ee 2a00 {_X2} {_X1} e3 23 01 49 c2 00 08 e2 08 91"
    source = _document(_cta("e7 0d 10 04 91 92 fe a6"), _nested("e2 0f 01", old))
    validate_draft(source.raw)
    result = edit_record(source, 2, "replace", position=1, wire=encode_displayid(0x81, 0, bytes.fromhex(new)))
    # VIC 16, the first DMT and the selected format disappeared. VIC 4 and
    # both Type X targets retain their original order of preference.
    assert result.raw == _document(_cta("e4 0d 04 92 91"), _nested(new)).raw
    validate_draft(result.raw)


def test_type8_editor_rejects_local_duplicates_but_permits_repeated_records():
    row = "e4 23 01 48 49"
    refs = _cta("41 10 e3 0d fe 10 e2 08 fe")
    original = _document(refs, _nested(row)).raw
    selected = parse_edid(original).with_cta_collection(2, 0)
    with pytest.raises(ValueError, match="Duplicate DMT"):
        set_cta_type8(selected, [73, 72, 73])
    with pytest.raises(ValueError, match="Duplicate DMT"):
        move_cta_timing(selected, 0, 1, 0, copy=True)
    with pytest.raises(ValueError, match="Choose a record_index"):
        set_cta_type8(selected, [72], record_index=0, create=True)
    assert selected.raw == original

    separate = set_cta_type8(selected, [72, 73], create=True)
    assert separate.raw == _document(refs, _nested(row * 2)).raw
    assert edit_record(selected, 2, "copy", collection_index=0, position=0).raw == separate.raw
    with pytest.raises(ValueError, match="Ambiguous CTA"):
        set_cta_type8(separate, [72])
    assert remove_cta_timing(separate, 1, 1).raw == _document(refs, _nested(row + " e3 23 01 48")).raw
    # Only the first DMT can own SVR 254. Moving it must drop both links.
    moved = move_cta_timing(separate, 0, 1, 0)
    assert moved.raw == _document(_cta("41 10 e2 0d 10"), _nested("e4 23 01 49 48 " + row)).raw
    validate_draft(moved.raw)


def test_replacing_a_selected_cta_collection_with_a_native_type_x_releases_its_slot():
    first, second = f"e8 2a00 {_X1}", f"e8 2a00 {_X2}"
    original = _document(_cta("e3 0d 91 92 e2 08 92"), _nested(first, second)).with_cta_collection(2, 0)
    native = encode_displayid(0x2A, 0, bytes.fromhex(_X1))
    result = edit_record(original, 2, "replace", position=0, wire=native)
    assert result.cta_collection_index is None and result.cta_index is None
    # Native Type X is outside the CTA reference namespace. The sibling moves from 92h to 91h.
    nested = encode_displayid(0x81, 0, bytes.fromhex(second))
    assert result.extension(2).raw == pack_displayid(original.extension(2).raw, [native, nested])
    assert result.extension(1).raw == _cta("e2 0d 91 e2 08 91")
    validate_draft(result.raw)


def test_whole_type7_copy_shifts_references_and_full_type_x_refuses_an_extra_slot():
    row = f"fa 2a00 {_X1} {_X1} {_X2} {_X2}"
    doc = _document(_cta("e3 0d 91 95"), _nested(f"{_TYPE7} {row}")).with_cta_collection(2, 0)
    # D2.44: copy=True on Type VII inserts a sibling Type VII record at destination 1 (after slot 0).
    dup = move_cta_timing(doc, 0, 0, 1, copy=True)
    assert dup.raw == _document(_cta("e3 0d 91 96"), _nested(f"{_TYPE7} {_TYPE7} {row}")).raw
    with pytest.raises(ValueError, match="four descriptors"):
        move_cta_timing(doc, 1, 0, 0, copy=True)
    with pytest.raises(ValueError, match="New CTA Type VII"):
        set_cta_type7(doc, create=True, pixel_clock_khz=148501)
    appended = set_cta_type7(
        doc, create=True, pixel_clock_khz=148501, h_active=1920, h_blank=280, h_front_porch=88,
        h_sync_width=44, v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
    )
    assert appended.raw == _document(_cta("e3 0d 91 95"), _nested(f"{_TYPE7} {row} {_TYPE7}")).raw
    copied = edit_record(doc, 2, "copy", position=0, destination=0, collection_index=0)
    assert copied.extension(1).raw == _cta("e3 0d 92 96")
    assert remove_cta_timing(copied, 0).raw == doc.raw


def test_raw_and_typed_delete_keep_the_second_type_x_target():
    source = _document(_cta(f"ee 2a00 {_X1} {_X2} e2 0d 91"), _nested("e2 08 92"))
    retained = f"e8 2a00 {_X2}"
    expected = _document(_cta(retained), _nested("e2 08 91"))
    assert remove_cta_timing(source, record_index=0, index=0).raw == expected.raw
    assert edit_record(source, 1, "replace", position=0, wire=bytes.fromhex(retained)).raw == expected.raw
    validate_draft(expected.raw)


@pytest.mark.parametrize(("replacement", "preferences", "native"), [
    (f"f4 2a00 {_X1} {_X1} {_X2}", "e4 0d 92 93 91", "93"),
    (f"ee 2a00 {_X2} {_X1}", "e3 0d 91 92", "91"),
    (f"fa 2a00 03 ff09 9f05 8f {_X1} {_X2} {_X1}", "e4 0d 94 93 92", "93"),
    (f"f0 2a10 {_X2} 00 {_X1} 00", "e3 0d 91 92", "91"),
])
def test_raw_nested_type_x_matches_each_occurrence_and_preserves_native_size(replacement, preferences, native):
    size = "01 81 0c d2 07"
    source = _document(_cta("e4 0d 93 92 91"), _nested("41 10", f"f4 2a00 {_X1} {_X2} {_X1}", f"e7 08 92 {size}"))
    revised = edit_record(source, 2, "replace", collection_index=1, position=0, wire=bytes.fromhex(replacement))
    assert revised.raw == _document(_cta(preferences), _nested("41 10", replacement, f"e7 08 {native} {size}")).raw
    validate_draft(revised.raw)


def test_replacing_whole_embedded_collection_can_regroup_and_reorder_type_vii_and_x():
    source = _document(_cta("e4 0d 91 93 92 e2 08 91"), _nested(f"{_TYPE7} ee 2a00 {_X1} {_X2}"))
    group = f"e8 2a00 {_X1} {_TYPE7} e8 2a00 {_X2}"
    revised = edit_record(source, 2, "replace", position=0, wire=encode_displayid(0x81, 0, bytes.fromhex(group)))
    assert revised.raw == _document(_cta("e4 0d 92 93 91 e2 08 92"), _nested(group)).raw
    validate_draft(revised.raw)


def test_nested_identical_timing_rows_keep_explicit_origins_on_copy_and_delete():
    row = f"e8 2a00 {_X1}"
    source = _document(_cta("e3 0d 92 91 e2 08 92"), _nested(row * 2))
    copied = edit_record(source, 2, "copy", collection_index=0, position=1, destination=0)
    assert copied.raw == _document(_cta("e3 0d 93 92 e2 08 93"), _nested(row * 3)).raw
    revised = edit_record(copied, 2, "remove", collection_index=0, position=1)
    assert revised.raw == _document(_cta("e2 0d 92 e2 08 92"), _nested(row * 2)).raw
    validate_draft(revised.raw)


def test_typed_move_of_identical_type_x_descriptors_moves_their_links():
    group = _nested(f"ee 2a00 {_X1} {_X1}")
    source = _document(_cta("e3 0d 92 91 e2 08 92"), group).with_cta_collection(2, 0)
    moved = move_cta_timing(source, record_index=0, index=1, destination=0)
    assert moved.raw == _document(_cta("e3 0d 91 92 e2 08 91"), group).raw
    validate_draft(moved.raw)


@pytest.mark.parametrize("record", [_TYPE7, f"e8 2a00 {_X1}"])
def test_raw_replacement_cannot_inherit_a_link_but_explicit_timing_edit_keeps_it(record):
    source = _document(_cta(record), _nested("41 10 e3 0d 91 10 e2 08 91"))
    if record == _TYPE7:
        typed = set_cta_type7(source, pixel_clock_khz=148500)
    else:
        typed = set_cta_type10(source, index=0, refresh_hz=51)
    assert typed.extension(2).raw == source.extension(2).raw
    replacement = cta_records(typed.cta.raw)[0].wire
    revised = edit_record(source, 1, "replace", position=0, wire=replacement)
    assert revised.raw == _document(_cta(replacement.hex()), _nested("41 10 e2 0d 10")).raw
    validate_draft(revised.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_interlaced_cta_type7_requires_explicit_raw_repair(nested):
    wrap = _nested if nested else _cta
    progressive = bytes.fromhex(_TYPE7)
    interlaced = bytearray(progressive)
    interlaced[6] |= 0x10
    original = _document(wrap((interlaced + progressive).hex()))
    assert "CTA Type VII requires progressive timing" in declaration_issues(original)
    source = original.with_cta_collection(1, 0) if nested else original
    # A no-op on width used to halve the advertised field rate.
    for fields in ({"h_active": 1920}, {"h_sync_positive": False}, {"interlaced": False}):
        with pytest.raises(ValueError, match="interlaced record.*raw"):
            set_cta_type7(source, record_index=0, **fields)
    assert set_cta_type7(source, record_index=1, h_active=1920).raw == original.raw
    repaired = edit_record(original, 1, "replace", position=0, collection_index=0 if nested else None, wire=progressive)
    assert repaired.raw == _document(wrap((progressive * 2).hex())).raw
    validate_export(original.raw, repaired.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_cta_type7_detailed_timing_precision_and_reserved_dsc(lg_g4, nested):
    source = _doc(lg_g4, _nested(_TYPE7) if nested else _cta(_TYPE7))
    if nested:
        source = source.with_cta_collection(1, 0)
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    with pytest.raises(ValueError, match="DSC pass-through"):
        set_cta_type7(source, dsc_passthrough=True)
    for edited, reason in [
        (set_cta_type7(source, pixel_clock_khz=148500), "18-byte detailed timing"),
        (set_cta_type7(source, dsc_passthrough=True, allow_unassigned=True), "DSC pass-through"),
    ]:
        validate_draft(edited.raw)
        if reason == "18-byte detailed timing":
            # D3.20 skips DTD preference inside nested DisplayID 0x81; D3.16 warns on physical CTA.
            for report_fn in (validate_export_report, validate_candidate_report):
                assert report_fn(edited.raw, edited.raw).ok
                rep = report_fn(source.raw, edited.raw)
                if nested:
                    assert rep.ok and not any(reason in i.message for i in rep.issues)
                else:
                    assert any(i.tier == "spec_profile" and reason in i.message for i in rep.warnings)
        else:
            for validate in (validate_export, validate_candidate):
                validate(edited.raw, edited.raw)
                with pytest.raises(ValueError, match=reason):
                    validate(source.raw, edited.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_cta_type7_reserved_dsc_follows_the_record_not_its_position(nested):
    base = parse_edid(signal_edid())
    wrap = _nested if nested else _cta
    flagged = _TYPE7.replace("22 02", "22 0a")
    different = flagged.replace("14 44", "15 44")  # Change only the pixel clock by 1 kHz.
    original = _doc(base, wrap(f"{flagged} {_TYPE7}"))
    reordered = _doc(base, wrap(f"{_TYPE7} {flagged}"))
    swapped = _doc(base, wrap(f"{different} {_TYPE7}"))
    repaired = _doc(base, wrap(f"{_TYPE7} {_TYPE7}"))

    validate_draft(swapped.raw)
    for validate in (validate_export, validate_candidate):
        validate(original.raw, reordered.raw)
        with pytest.raises(ValueError, match="CTA Type VII reserves the DisplayID DSC pass-through flag"):
            validate(original.raw, swapped.raw)
    validate_export(original.raw, repaired.raw)


def test_cta_type10_size_is_stricter_than_standalone_displayid(lg_g4):
    valid = "e9 2a 10 03 ff13 9f05 31 00"
    oversized = "ea 2a 20 03 ff13 9f05 31 00 00"
    source = _doc(lg_g4, _nested(valid))
    extra = _doc(lg_g4, _nested(oversized))
    validate_draft(extra.raw)
    validate_export(extra.raw, source.raw)
    # The unsupported carrier alone cannot supply a discrete mode. A valid duplicate can.
    with pytest.raises(ValueError, match="5120.*discrete"):
        validate_candidate(extra.raw, source.raw)
    proven = _doc(lg_g4, _nested(oversized, valid))
    for validate in (validate_export, validate_candidate):
        validate(proven.raw, source.raw)
        with pytest.raises(ValueError, match="Type X"):
            validate(source.raw, extra.raw)


@pytest.mark.parametrize("incoming_links", [False, True])
@pytest.mark.parametrize(("ref", "first", "equivalent", "different"), [
    # Type X zero padding preserves the selected timing. A nonzero
    # horizontal blanking delta changes it even at the same nominal rate.
    (145, f"e8 2a00 {_X1}", f"f0 2a10 {_X1}00 {_X2}04", f"f0 2a10 {_X1}04 {_X2}00"),
    (254, "e4 23 01 3a 3b", "e6 23 29 b3 00 d1 40", "e6 23 09 d1 40 b3 00"),
    (166, "c2 00 08", "c5 01 0882 0984", "c3 01 0982"),
    # The fractional preference changes the selected 60 Hz format but
    # cannot affect the 50 Hz format of the same descriptor.
    (165, "c3 01 8882", "c3 41 8882", "c3 01 8982"),
    (166, "c3 01 8882", "c3 81 8882", "c3 41 8882"),
])
def test_paste_checks_the_selected_timing_on_both_sides_of_a_cross_extension_link(
    lg_g4, incoming_links, ref, first, equivalent, different,
):
    links = _nested(bytes([0xE2, 13, ref, 0xE2, 8, ref]).hex())
    original = _doc(lg_g4, _cta(first), links)

    def paste(wire):
        modes = _doc(lg_g4, _cta(wire))
        if incoming_links:
            return copy_extension(modes, original.raw, 2)
        return copy_extension(original, modes.raw, 1, index=1)

    result = paste(equivalent)
    assert result.raw == _doc(lg_g4, _cta(equivalent), links).raw
    with pytest.raises(ValueError, match="redirect"):
        paste(different)


def test_dtd_and_vtdb_removals_preserve_native_size_and_reference_order(lg_g4):
    timing = "e8 2a 00 03 ff 13 9f 05 31"
    source = _doc(lg_g4, _cta(timing, lg_g4.base.raw[54:72]), _nested(timing, "e5 0d 92 83 91 81"))
    source = set_native_video_resolution(source.with_cta_collection(2, 1), 131, width_mm=320.1, height_mm=200.2)
    size = bytes.fromhex("01 81 0c d2 07")
    revised = remove_detailed_timing(source, 0)
    assert displayid_records(revised.extension(2).raw)[1].payload == bytes.fromhex("e4 0d 92 82 91 e7 08 82") + size
    revised = remove_cta_timing(revised.with_extension(1), 0)
    assert displayid_records(revised.extension(2).raw)[1].payload == bytes.fromhex("e3 0d 91 82 e7 08 82") + size
    final = remove_extension(revised, 1)
    assert displayid_records(final.extension(1).raw)[1].payload == bytes.fromhex("e2 0d 91")
    validate_draft(final.raw)


@pytest.mark.parametrize(("blocks", "maps"), [(128, 1), (255, 2), (256, 0)])
def test_large_documents_validate_the_advertised_vic_not_just_the_size(lg_g4, blocks, maps):
    # Reproduce the relevant fields of the v4l-utils block-map and 256-block
    # samples independently. Standalone DisplayID codes are not CTA SVDs.
    count = blocks - 2 - maps
    code = encode_displayid(0x23, 0, b"\x02")
    first = pack_displayid(bytes([0x70, 0x20, 0, 2, count - 1]) + bytes(123), [code])
    more = pack_displayid(b"\x70\x20" + bytes(126), [code])
    video = "51 61 60 5f 5e 5d 10 1f 04 13 22 21 20 05 14 02 11 01"
    cta = _cta(video + " e6 0d 61 81 82 6a 84", lg_g4.base.raw[54:90])
    extensions = [cta, first, *([more] * (count - 1))]
    if maps:
        extensions.insert(0, checksum_block(b"\xf0\x02" + b"\x70" * 125 + b"\0"))
    if maps == 2:
        extensions.insert(127, checksum_block(b"\xf0" + b"\x70" * 126 + b"\0"))
    bad = _doc(lg_g4, *extensions)
    assert len(bad.raw) == blocks * 128
    for validate in (validated_document, validate_draft):
        with pytest.raises(ValueError, match="reference 106"):
            validate(bad.raw)
    # Change one SVD and the checksum, keeping every position and reference.
    extensions[int(bool(maps))] = checksum_block(cta[:6] + b"\x6a" + cta[7:])
    good = _doc(lg_g4, *extensions)
    assert good.cta.video_preferences == [97, 129, 130, 106, 132]
    validate_draft(good.raw)
    validate_export(good.raw, good.raw)
    validate_candidate(good.raw, good.raw)


@pytest.mark.parametrize("embedded", [False, True], ids=["physical", "embedded"])
@pytest.mark.parametrize("action", ["replace", "move", "remove"])
def test_generic_first_vfdb_change_keeps_only_references_to_the_same_rate_variant(embedded, action):
    # The two VFDBs offer the same rates. The second prefers fractional
    # 60 and 360, but 50 and 300 have no fractional variant in CTA-861.7.
    normal, fractional = "c3 01 88 92", "c3 41 88 92"
    links = "e5 0d a5 a6 ac ad e2 08 a6"

    def panel(formats, references):
        if embedded:
            return _document(_nested(formats), _cta(references))
        return _document(_cta(formats), _nested(references))

    options = {"collection_index": 0 if embedded else None}
    if action == "replace":
        source = panel(normal, links)
        revised = edit_record(source, 1, action, position=0, wire=bytes.fromhex(fractional), **options)
    else:
        source = panel(normal + fractional, links)
        if action == "move":
            revised = edit_record(source, 1, action, position=1, destination=0, **options)
        else:
            revised = edit_record(source, 1, action, position=0, **options)
    expected = fractional + normal if action == "move" else fractional
    assert revised.raw == panel(expected, "e3 0d a5 ac").raw
    validate_draft(revised.raw)


def test_typed_vfdb_preference_and_raw_pixel_encoding_edits_keep_rate_references():
    from edid_wizard.video_formats import set_video_formats

    links = _nested("e3 0d a5 a6 e2 08 a6")
    source = _document(_cta("c3 01 88 82"), links)
    formats = [{"rid": 8, "rates": [50, 60]}]
    typed = set_video_formats(source, formats, prefer_fractional=True)
    assert typed.raw == _document(_cta("c3 41 88 82"), links).raw
    color = edit_record(source, 1, "replace", position=0, wire=bytes.fromhex("c3 81 88 82"))
    assert color.raw == _document(_cta("c3 81 88 82"), links).raw
