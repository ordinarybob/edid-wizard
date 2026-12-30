"""List-level undo against the loaded bytes, independently of document history."""

import pytest

from edid_wizard.editor import edit_document, edit_with_origins, inspect_document, review_document
from edid_wizard.layout import checksum_block, cta_records
from edid_wizard.modifier import (
    add_extension,
    copy_extension,
    edit_list,
    edit_record,
    move_detailed_timing,
    move_extension,
    remove_detailed_timing,
    set_allm,
    set_block_map,
    set_cvt_timings,
    set_detailed_timing,
    set_displayid_product_type,
    set_displayid_timing,
    set_extension_override,
    set_manufacturer_id,
    set_model_code,
    set_property_inclusion,
    set_serial_number,
    set_standard_timings,
    set_video_mode,
)
from edid_wizard.parser import parse_edid
from edid_wizard.parser._common import SRGB_CHROMATICITY
from tests.test_base_extensions import _INTERLACED, _TEXT
from tests.test_cru_interchange_parity import _DTD, _DUMMY, _NAME, _SERIAL, _block, _edid
from tests.test_cta_records import _cta, _doc, _nested
from tests.test_displayid_records import _record, _section, _timing


def change(src, group, action, block=0, **extra):
    return edit_document(src, [{
        "type": "edit_list", "params": {"group": group, "block": block, "action": action, **extra},
    }]).raw


@pytest.mark.parametrize("group,block,action", [
    ("detailed", 0, "keep-first"), ("detailed", 3, "clear"), ("standard", 0, "clear"),
    ("established", 0, "clear"), ("records", 2, "clear"), ("records", 3, "clear"),
    ("extensions", 0, "clear"),
])
def test_one_list_round_trip_keeps_other_edits(lg_g4, group, block, action):
    original = lg_g4.raw
    edited = set_serial_number(lg_g4, 12345).raw
    empty = change(edited, group, action, block)
    assert empty != edited
    assert all(sum(empty[i:i + 128]) % 256 == 0 for i in range(0, len(empty), 128))
    assert review_document(original, empty)["can_draft"]
    assert change(empty, group, "reset", block, source=original.hex()) == edited
    assert change(edited, group, "reset", block, source=original.hex()) == edited
    if group == "extensions":
        assert len(empty) == 128 and empty[126] == 0
    if group == "records" and block == 2:
        assert not cta_records(empty[256:384]) and empty[259] & 0x30 == 0
        assert not review_document(original, empty)["can_activate"]


@pytest.mark.parametrize(("group", "slot"), [("established-iii", 1), ("additional", 2), ("cvt", 3)])
def test_reset_one_base_timing_group_keeps_its_neighbors(group, slot):
    established = bytes.fromhex("00 00 00 f7 00 0a 81 80 00 00 00 10") + bytes(6)
    standard = bytes.fromhex("00 00 00 fa 00 81 c0") + b"\1\1" * 5 + b"\n"
    cvt = bytes.fromhex("00 00 00 f8 00 01 1b 24 3f") + bytes(9)
    saved = parse_edid(_edid(_cta("41 10"), descriptors=established + standard + cvt))
    current = set_serial_number(saved, 98765)
    cleared = edit_list(current, group, "clear")
    pos = 54 + 18 * slot
    assert cleared.raw[54:pos] == current.raw[54:pos]
    assert cleared.raw[pos:pos + 18] == bytes.fromhex("00 00 00 10") + bytes(14)
    assert cleared.raw[pos + 18:126] == current.raw[pos + 18:126]
    assert edit_list(cleared, group, "reset", source=saved.raw).raw == current.raw


def _standard_group(raw):
    return bytes.fromhex("00 00 00 fa 00") + raw.ljust(12, b"\1") + b"\n"


def test_bad_base_cvt_preference_cannot_disappear_when_editing_a_neighbor():
    cvt = bytes.fromhex("00 00 00 f8 00 01 c1 18 68 7f 14 28") + bytes(6)
    raw = _edid(descriptors=_NAME + cvt + _standard_group(b"\x81\xc0"))
    doc = parse_edid(raw)
    assert len(doc.base.cvt_timings) == 1
    assert not inspect_document(doc)["timing_list_issues"]["cvt"]["blocked"]
    rows = [(768, "16:9", 60, [], True)]
    with pytest.raises(ValueError, match="Repair descriptor slot 3.*preferred CVT"):
        set_cvt_timings(doc, rows)
    assert doc.raw == raw
    cleared = edit_list(doc, "cvt", "clear")
    assert cleared.raw[72:90] == _NAME and cleared.raw[108:126] == raw[108:126]
    assert edit_list(cleared, "cvt", "reset", source=raw).raw == raw
    assert len(set_cvt_timings(cleared, rows).base.cvt_timings) == 1


def test_bad_standard_pairs_are_not_free_slots_and_sparse_valid_entries_stay_in_place():
    group = _standard_group(bytes.fromhex("00 12 81 c0"))
    raw = _edid(descriptors=group + _NAME + _DUMMY)
    doc = parse_edid(raw)
    rows = [(1280, "16:9", 61)]
    for target in ("combined", "additional"):
        with pytest.raises(ValueError, match="Repair descriptor slot 2.*reserved horizontal"):
            set_standard_timings(doc, rows, target=target)
    assert doc.raw == raw
    broken = parse_edid(_block(raw[:38] + bytes.fromhex("00 12") + raw[40:127]))
    with pytest.raises(ValueError, match="Repair byte 38.*reserved horizontal"):
        set_standard_timings(broken, rows)
    sparse = _standard_group(bytes.fromhex("00 00 81 c0"))[:-1] + b"\0"
    cvt = bytes.fromhex("00 00 00 f8 00 01 00 00 00 7f 14 28") + bytes(6)
    doc = parse_edid(_edid(descriptors=sparse + _NAME + cvt))
    standard = set_standard_timings(doc, rows, target="additional")
    edited = set_cvt_timings(standard, [(768, "16:9", 60, [], True)])
    expected = bytearray(doc.raw)
    expected[80], expected[119] = 0xC1, 0x21
    assert edited.raw == checksum_block(expected)


def test_combined_standard_reorder_preserves_sparse_slots_headers_and_unrelated_bytes():
    first = _standard_group(bytes.fromhex("01 01 81 c1 00 00 81 c2"))[:-1] + b"\0"
    last = _standard_group(bytes.fromhex("01 01 01 01 81 c3"))
    source = _edid(_cta("41 10"), descriptors=first + _NAME + last)
    base = bytearray(source[:128])
    base[38:42] = bytes.fromhex("00 00 81 c0")
    original = checksum_block(base) + source[128:]
    rows = [[1280, "16:9", 60 + i] for i in (3, 2, 0, 1)]
    operation = {"type": "set_standard_timings", "params": {"target": "combined", "timings": rows}}
    moved = edit_document(original, [operation])
    for offset, index in zip((40, 79, 83, 117), (3, 2, 0, 1), strict=True):
        base[offset:offset + 2] = bytes([0x81, 0xC0 + index])
    assert moved.raw == checksum_block(base) + source[128:]
    edited = set_serial_number(moved, 1357)
    reset = edit_list(edited, "combined", "reset", source=original)
    assert reset.raw == set_serial_number(parse_edid(original), 1357).raw
    assert edit_list(edit_list(edited, "combined", "clear"), "combined", "reset", source=original).raw == reset.raw


@pytest.mark.parametrize("count", [1, 8, 9, 14, 15, 20, 21, 26])
def test_combined_standard_packs_base_then_six_per_available_descriptor(count):
    source = _edid(descriptors=_DUMMY * 3)
    rows = [(1280, "16:9", 60 + i) for i in range(count)]
    result = set_standard_timings(parse_edid(source), rows, target="combined")
    wire = b"".join(bytes([0x81, 0xC0 + i]) for i in range(count))
    groups = [_standard_group(wire[i:i + 12]) for i in range(16, len(wire), 12)]
    expected = source[:38] + wire[:16].ljust(16, b"\1") + _DTD + b"".join(groups) + _DUMMY * (3 - len(groups))
    assert result.raw == _block(expected)
    assert edit_list(result, "combined", "clear").raw == source
    assert edit_list(result, "combined", "reset", source=source).raw == source
    if count > 8:
        shorter = set_standard_timings(result, rows[:8], target="combined")
        assert shorter.raw == _block(source[:38] + wire[:16] + source[54:127])


def test_combined_standard_uses_four_descriptors_only_without_a_required_first_timing():
    base = bytearray(_edid(rev=2))
    base[24] &= ~2
    base[54:126] = _DUMMY * 4
    source = parse_edid(checksum_block(base))
    rows = [(1280, "1:1", 60 + i) for i in range(32)]
    packed = set_standard_timings(source, rows, target="combined")
    assert packed.raw[38:54] == b"".join(bytes([0x81, i]) for i in range(8))
    assert len(packed.base.additional_standard_timings) == 24
    assert edit_list(packed, "combined", "reset", source=source.raw).raw == source.raw
    with pytest.raises(ValueError, match="No room"):
        set_standard_timings(source, rows + rows[:1], target="combined")
    base[24] |= 2
    protected = parse_edid(checksum_block(base))
    with pytest.raises(ValueError, match="No room"):
        set_standard_timings(protected, rows[:27], target="combined")
    result = set_standard_timings(protected, rows[:26], target="combined")
    assert result.raw[54:72] == _DUMMY


def test_combined_standard_growth_protects_occupied_slots_and_does_not_replace_undecoded_rows():
    source = parse_edid(_edid(descriptors=_NAME + _DUMMY + _SERIAL))
    rows = [(1280, "16:9", 60 + i) for i in range(15)]
    full = set_standard_timings(source, rows[:14], target="combined")
    assert full.raw[72:90] == _NAME and full.raw[108:126] == _SERIAL
    with pytest.raises(ValueError, match="No room"):
        set_standard_timings(full, rows, target="combined")
    occupied = parse_edid(_edid(descriptors=_NAME + _TEXT + _DUMMY))
    with pytest.raises(ValueError, match="descriptor slot 3"):
        edit_list(occupied, "combined", "reset", source=full.raw)
    broken = parse_edid(_edid(descriptors=_NAME + _standard_group(b"\0\x12") + _SERIAL))
    with pytest.raises(ValueError, match="reserved horizontal"):
        set_standard_timings(broken, rows[:9], target="combined")
    malformed = _standard_group(b"\x81\xc0").replace(b"\xfa\0", b"\xfa\x11")
    with pytest.raises(ValueError, match="Invalid header"):
        set_standard_timings(parse_edid(_edid(descriptors=malformed + _NAME + _DUMMY)), rows, target="combined")
    with pytest.raises(ValueError, match="1.2"):
        set_standard_timings(parse_edid(_edid(rev=1)), rows, target="combined")


def test_combined_standard_respects_vtb_priority_on_edit_clear_and_reset():
    source = parse_edid(_edid(_block(b"\x10\x01")))
    rows = [(1280, "16:9", 60 + i) for i in range(9)]
    full = set_standard_timings(source, rows, target="combined")
    linked = set_standard_timings(full, [(1920, "16:9", 60)], target="vtb")
    with pytest.raises(ValueError, match="eight"):
        set_standard_timings(linked, rows[:7], target="combined")
    with pytest.raises(ValueError, match="eight"):
        edit_list(linked, "combined", "clear")
    with pytest.raises(ValueError, match="eight"):
        edit_list(linked, "combined", "reset", source=source.raw)
    ordered = set_standard_timings(linked, rows[::-1], target="combined")
    assert ordered.raw[128:] == linked.raw[128:] and ordered.raw[38:40] == bytes.fromhex("81 c8")


def test_identity_reset_restores_only_vendor_and_product(lg_g4):
    changed = set_serial_number(lg_g4, 137)
    other = set_model_code(set_manufacturer_id(changed, "XYZ"), 810)
    assert edit_list(other, "identity", "reset", source=lg_g4.raw).raw == changed.raw
    with pytest.raises(ValueError, match="cannot|not cleared"):
        edit_list(changed, "identity", "clear")


@pytest.mark.parametrize("room", [0, 1, 2, 3])
def test_property_inclusion_requires_review_for_every_omitted_slot(room):
    priority = ["range", "name", "serial"]
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    timings = _DTD * (3 - room)
    original = _edid(descriptors=timings + _DUMMY * room)
    values = dict(name="Local panel", text_serial="Local 123", limits=[24, 144, 15, 170, 300])
    params = {"include": priority[::-1], "omit": priority[room:], **values}
    plan = [{"type": "set_property_inclusion", "params": params}]
    result = edit_document(original, plan)
    assert result.raw == _edid(descriptors=timings + (limits + _NAME + _SERIAL)[:room * 18])
    assert result.raw[8:54] == original[8:54]
    params["omit"] = [] if room < 3 else ["serial"]
    with pytest.raises(ValueError, match="cannot fit"):
        edit_document(original, plan)


@pytest.mark.parametrize("restore", ["include", "match_descriptors", "cru_mask"])
def test_exact_property_text_survives_exclusion_and_paste(restore):
    # All 13 name bytes are text. Only the spaces after the serial's LF are padding.
    name = _NAME.replace(b"\n ", b"  ")
    serial = _SERIAL.replace(b"\n   ", b"  \n ")
    source = _edid(descriptors=name + serial + _DUMMY)
    info = inspect_document(parse_edid(source))
    assert info["base"]["monitor_name"] == info["display_name"] == "Local panel"
    assert info["base"]["monitor_serial"] == "Local 123"
    assert info["property_text"] == {"name": "Local panel  ", "text_serial": "Local 123  "}
    if restore == "include":
        hide = {"type": "set_property_inclusion", "params": {"include": []}}
        show = {"type": "set_property_inclusion", "params": {"include": ["name", "serial"]}}
    else:
        absent = _edid(descriptors=_DUMMY * 3, foreign=True)
        donor = _edid(descriptors=(_NAME + _SERIAL).replace(b"Local", b"Other") + _DUMMY, foreign=True)
        hide = {"type": "copy_resolutions", "params": {"source": absent.hex(), restore: True}}
        show = {"type": "copy_resolutions", "params": {"source": donor.hex(), restore: True}}
    hidden = {}
    assert edit_with_origins(source, [hide], excluded=hidden)[0].raw == _edid(descriptors=_DUMMY * 3)
    assert hidden == {"include": [], **info["property_text"]}
    assert edit_document(source, [hide, show]).raw == source
    trim = [{"type": "set_monitor_name", "params": {"name": "Local panel"}},
            {"type": "set_monitor_serial", "params": {"serial": "Local 123"}}]
    assert edit_document(source, trim).raw == _edid()


def test_legacy_property_text_stops_at_nul_and_preserves_unedited_descriptors():
    name = _NAME[:5] + b"Panel  \0     "
    serial = _SERIAL[:5] + b"Unit 42\0junk "
    source = _edid(descriptors=name + serial + _DUMMY)
    doc = parse_edid(source)
    values = {"name": "Panel  ", "text_serial": "Unit 42"}
    assert inspect_document(doc)["property_text"] == values
    assert set_property_inclusion(doc, ["name", "serial"], **values).raw == source
    hide = {"type": "set_property_inclusion", "params": {"include": []}}
    show = {"type": "set_property_inclusion", "params": {"include": ["name", "serial"]}}
    expected = _NAME[:5] + b"Panel  \n     " + _SERIAL[:5] + b"Unit 42\n     " + _DUMMY
    assert edit_document(source, [hide, show]).raw == _edid(descriptors=expected)
    repair = [
        {"type": "set_monitor_name", "params": {"name": "Panel  "}},
        {"type": "set_monitor_serial", "params": {"serial": "Unit 42"}},
    ]
    assert edit_document(source, repair).raw == _edid(descriptors=expected)
    for field in ("name", "text_serial"):
        with pytest.raises(ValueError, match="ASCII printable"):
            set_property_inclusion(doc, [], **{field: "Panel\0junk"})


def test_ordered_property_plan_tracks_only_excluded_local_values_until_reincluded():
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    changed = limits[:6] + b"\x78" + limits[7:]
    original = _edid(descriptors=limits + _NAME + _SERIAL)
    plan = [
        {"type": "set_monitor_name", "params": {"name": "Saved panel"}},
        {"type": "set_monitor_serial", "params": {"serial": "New text"}},
        {"type": "set_display_range_limits", "params": {"max_v_rate_hz": 120}},
        {"type": "set_property_inclusion", "params": {"include": ["range"]}},
        {"type": "set_property_inclusion", "params": {"include": [], "text_serial": "Typed 123"}},
        {"type": "set_property_inclusion", "params": {"include": ["name"]}},
    ]
    hidden = {}
    current, _, _ = edit_with_origins(original, plan, excluded=hidden)
    assert current.raw == _edid(descriptors=_NAME.replace(b"Local", b"Saved") + _DUMMY * 2)
    assert hidden == {"include": ["name"], "text_serial": "Typed 123", "range_template": changed.hex(),
                      "limits": [24, 120, 15, 170, 300]}
    restore = {"type": "set_property_inclusion", "params": {"include": ["name", "serial", "range"]}}
    expected = changed + _NAME.replace(b"Local", b"Saved") + _SERIAL.replace(b"Local", b"Typed")
    assert edit_document(original, [*plan, restore]).raw == _edid(descriptors=expected)
    assert restore["params"] == {"include": ["name", "serial", "range"]}
    # Neither a later request nor a failed plan can consume or alter this state.
    with pytest.raises(ValueError, match="Enter a value"):
        edit_with_origins(current.raw, [restore], excluded=hidden)
    assert hidden["text_serial"] == "Typed 123"
    with pytest.raises(ValueError, match="ASCII printable"):
        edit_with_origins(original, [*plan, {"type": "set_monitor_name", "params": {"name": "bad\n"}}],
                          excluded=hidden)
    assert hidden["text_serial"] == "Typed 123"


def test_ordered_hidden_range_keeps_cvt_formula_and_original_fractional_clock():
    cvt = bytes.fromhex("00 00 00 fd 0e 30 ff 01 91 11 04 11 1a 40 10 00 00 3c")
    original = bytearray(_edid(descriptors=cvt + _NAME + _SERIAL))
    original[24] |= 1
    source = _block(bytes(original[:127]))
    hide = {"type": "set_property_inclusion", "params": {"include": [], "cru_inclusion": True}}
    restore = {"type": "set_property_inclusion", "params": {"include": ["range", "name", "serial"]}}
    assert edit_document(source, [hide, hide, restore]).raw == source


@pytest.mark.parametrize("option", ["match_descriptors", "cru_mask"])
def test_ordered_resolution_paste_reuses_only_the_local_hidden_values(option):
    own = _edid()
    donor = _edid(descriptors=(_NAME + _SERIAL).replace(b"Local", b"Other") + _DUMMY, foreign=True)
    absent = _edid(descriptors=_DUMMY * 3, foreign=True)
    plan = [
        {"type": "set_monitor_name", "params": {"name": "Saved panel"}},
        {"type": "copy_resolutions", "params": {"source": absent.hex(), option: True}},
        {"type": "copy_resolutions", "params": {"source": donor.hex(), option: True}},
    ]
    expected = _edid(descriptors=_NAME.replace(b"Local", b"Saved") + _SERIAL + _DUMMY)
    assert edit_document(own, plan).raw == expected


def test_property_inclusion_keeps_cvt_formula_and_unrelated_descriptor():
    cvt = bytes.fromhex("00 00 00 fd 0e 30 ff 01 91 11 04 11 1a 40 10 00 00 3c")
    original = bytearray(_edid(descriptors=_NAME + cvt + _TEXT))
    original[24] |= 1
    source = parse_edid(_block(original[:127]))
    edited = set_property_inclusion(
        source, ["name", "range"], name="Panel B", limits=(48, 510, 256, 400, 168.5),
    )
    assert edited.raw[72:108] == _TEXT + cvt
    assert edited.base.monitor_name == "Panel B" and edited.raw[24] == source.raw[24]
    restored = set_property_inclusion(
        parse_edid(_edid(descriptors=_DUMMY * 3)), ["range"], limits=(48, 510, 256, 400, 168.5), range_template=cvt,
    )
    assert restored.raw[72:90] == cvt and restored.raw[24] & 1
    with pytest.raises(ValueError, match="requires frequency limits"):
        set_property_inclusion(restored, [])


def test_retained_resolution_text_cannot_replace_visible_or_unrelated_metadata():
    from edid_wizard.modifier import copy_resolutions

    visible = parse_edid(_edid())
    with pytest.raises(ValueError, match="already present"):
        copy_resolutions(visible, _edid(foreign=True), match_descriptors=True, retained_name="Other")
    local = parse_edid(_edid(descriptors=_TEXT + _DUMMY * 2))
    donor = _edid(descriptors=_DTD + _NAME + _SERIAL, foreign=True)
    with pytest.raises(ValueError, match="Not enough descriptor"):
        copy_resolutions(local, donor, cru_mask=True, retained_name="Saved", retained_serial="123")
    with pytest.raises(ValueError, match="ASCII printable"):
        copy_resolutions(local, donor, cru_mask=True, retained_name="Bad\nname")
    with pytest.raises(ValueError, match="matching the source"):
        copy_resolutions(local, donor, retained_name="Saved")


def test_property_inclusion_rejects_duplicates_required_omissions_and_bad_templates():
    gtf = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 00 0a") + b" " * 6
    duplicate = parse_edid(_edid(descriptors=_NAME + _NAME + _DUMMY))
    with pytest.raises(ValueError, match="Ambiguous"):
        set_property_inclusion(duplicate, ["name"])
    required = parse_edid(_edid(rev=3, descriptors=_NAME + gtf + _SERIAL))
    for include in (["range"], ["name"]):
        with pytest.raises(ValueError, match="requires"):
            set_property_inclusion(required, include)
    flag = bytearray(_edid(rev=2, descriptors=gtf + _DUMMY * 2))
    flag[24] |= 1
    with pytest.raises(ValueError, match="requires frequency limits"):
        set_property_inclusion(parse_edid(_block(flag[:127])), [])
    blank = parse_edid(_edid(descriptors=_DUMMY * 3))
    for bad in (_NAME, gtf[:-1], gtf[:-1] + b"\x00", gtf[:10] + b"\x07" + gtf[11:]):
        with pytest.raises(ValueError):
            set_property_inclusion(blank, ["range"], limits=(24, 144, 15, 170, 300), range_template=bad)
    for invalid in ({"include": ["name", "name"]}, {"include": ["other"]}, {"include": ["serial"]},
                    {"include": [], "name": "invalid\n"}, {"include": [], "limits": [24, 144, 15, 170, True]},
                    {"include": [], "limits": [24, 144, 15, 170]}, {"include": [], "limits": [144, 24, 15, 170, 300]}):
        with pytest.raises(ValueError):
            edit_document(blank.raw, [{"type": "set_property_inclusion", "params": invalid}])


@pytest.mark.parametrize("include", [["name"], ["range"], []])
def test_cru_property_omissions_are_only_an_offline_draft_for_edid_13(include):
    gtf = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 00 0a") + b" " * 6
    original = bytearray(_edid(rev=3, descriptors=gtf + _NAME + _SERIAL))
    original[24] |= 1
    source = _block(bytes(original[:127]))
    result = set_property_inclusion(parse_edid(source), include, cru_inclusion=True)
    assert result.raw[24] == source[24] & ~1
    assert bool(result.base.monitor_name) == ("name" in include)
    assert bool(result.base.display_range_limits) == ("range" in include)
    review = review_document(source, result.raw)
    if "range" in include:
        # D3.16: omitting EDID 1.3 monitor name is a spec_profile warning, not a hard blocker.
        assert review["can_draft"] and review["valid_export"] and review["can_activate"]
        assert any("monitor name" in w for w in review["warnings"])
    else:
        assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
        assert any("requires" in error for error in review["errors"])


@pytest.mark.parametrize(("revision", "formula"), [
    (3, "02 00 1a 58 58 02 80 28"),
    (4, "02 00 1a 58 58 02 80 28"),
    (4, "04 11 00 00 80 08 00 3c"),
    (4, "00 0a 20 20 20 20 20 20"),
])
def test_cru_inclusion_rebuilds_only_a_fitted_range_from_the_five_limits(revision, formula):
    prefix = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e")
    descriptor = prefix + bytes.fromhex(formula)
    raw = bytearray(_edid(rev=revision, descriptors=descriptor + _NAME + _SERIAL))
    raw[24] |= 1
    original = checksum_block(raw)
    doc = parse_edid(original)
    include = ["range", "name", "serial"]
    assert set_property_inclusion(doc, include).raw == original
    expected = prefix + bytes([int(revision == 4)]) + b"\n" + b" " * 6
    result = set_property_inclusion(doc, include, cru_inclusion=True)
    assert result.raw == checksum_block(
        original[:24] + bytes([3 if revision == 4 else 2]) + original[25:72] + expected + original[90:]
    )
    assert set_property_inclusion(result, include, cru_inclusion=True).raw == result.raw
    hidden = set_property_inclusion(doc, [], cru_inclusion=True)
    restored = set_property_inclusion(
        hidden, include, name="Local panel", text_serial="Local 123", limits=(24, 144, 15, 170, 300),
        range_template=descriptor, cru_inclusion=True,
    )
    assert restored.raw == result.raw


def test_property_arrangement_requires_the_preferred_timing_and_complete_limits():
    original = _edid()
    missing = _block(original[:54] + _DUMMY + original[72:127])
    doc = parse_edid(missing)
    with pytest.raises(ValueError, match="preferred detailed timing"):
        set_property_inclusion(doc, ["name", "serial"], cru_inclusion=True)
    assert doc.raw == missing
    doc = parse_edid(original)
    for limits in ((24, 144, 15, 170), (24, 144, 15, 170, None)):
        with pytest.raises(ValueError, match="five complete frequency limits"):
            set_property_inclusion(doc, ["range", "name"], name="Edited", limits=limits)
        assert doc.raw == original


def test_cru_inclusion_requires_an_exact_clock_only_when_the_range_fits():
    cvt = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 04 11 04 00 80 08 00 3c")
    raw = bytearray(_edid(descriptors=cvt + _NAME + _SERIAL))
    raw[24] |= 1
    original = parse_edid(checksum_block(raw))
    include = ["range", "name", "serial"]
    assert set_property_inclusion(original, include).raw == original.raw
    with pytest.raises(ValueError, match="multiple of 10"):
        set_property_inclusion(original, include, cru_inclusion=True)
    adjusted = set_property_inclusion(original, include, limits=(24, 144, 15, 170, 290), cru_inclusion=True)
    assert adjusted.raw[81:90] == b"\x1d\x01\n" + b" " * 6
    full = parse_edid(_edid(descriptors=_DTD * 3))
    omitted = set_property_inclusion(
        full, ["range"], omit=["range"], limits=(24, 144, 15, 170, 299.75), range_template=cvt, cru_inclusion=True,
    )
    assert omitted.raw == full.raw


def test_cru_frequency_flag_follows_only_a_fitted_range_and_never_proves_support():
    limits = (24, 144, 15, 170, 300)
    blank = parse_edid(_edid(descriptors=_DUMMY * 3))
    normal = set_property_inclusion(blank, ["range"], limits=limits)
    assert normal.raw[24] == blank.raw[24]
    enabled = set_property_inclusion(normal, ["range"], cru_inclusion=True)
    assert enabled.raw[24] == normal.raw[24] | 1 and enabled.raw[25:127] == normal.raw[25:127]
    assert not review_document(normal.raw, enabled.raw)["can_activate"]
    assert set_property_inclusion(enabled, [], cru_inclusion=True).raw == blank.raw
    full = parse_edid(_edid(descriptors=_DTD * 3))
    assert set_property_inclusion(full, ["range"], limits=limits, omit=["range"], cru_inclusion=True).raw == full.raw
    with pytest.raises(ValueError, match="boolean"):
        set_property_inclusion(blank, [], cru_inclusion=1)


@pytest.mark.parametrize("group,block", [("identity", 0), ("records", 1), ("extension", 1), ("extensions", 0)])
def test_opened_document_reset_requires_original_even_for_same_type(group, block):
    original = _edid(_cta("65 03 0c 00 10 00 41 04"))
    other = _edid(_cta("65 03 0c 00 20 00 41 10"), foreign=True)
    params = {"group": group, "block": block, "action": "reset", "source": other.hex()}
    plan = [{"type": "edit_list", "params": params}]
    with pytest.raises(ValueError, match="opened for editing"):
        edit_with_origins(original, plan, original=original)
    params["source"] = original.hex()
    result, positions, reseed = edit_with_origins(original, plan, original=original)
    assert result.raw == original and positions == (1,) and reseed == (group == "extensions")


def test_property_restore_is_bound_to_original_and_preserves_local_fields():
    # The local serial uses noncanonical zero padding. Preserve it verbatim.
    serial = b"\0\0\0\xff\0Unit 17\n" + bytes(5)
    original = _edid(_cta("41 10"), descriptors=_NAME + serial + _DUMMY)
    active = parse_edid(_edid(_cta("41 04"), descriptors=_NAME + _TEXT + _DUMMY))
    edited = set_serial_number(active, 12345).raw
    expected = parse_edid(_edid(_cta("41 04"), descriptors=_NAME + _TEXT + serial))
    params = {"group": "property", "action": "reset", "index": 2, "source": original.hex()}
    plan = [{"type": "edit_list", "params": params}]
    restored, origins, reseed = edit_with_origins(edited, plan, original=original)
    assert restored.raw == set_serial_number(expected, 12345).raw
    assert origins == (1,) and not reseed
    assert not review_document(original, restored.raw)["can_activate"]  # Numeric ID intentionally changed.
    params["source"] = _edid(_cta("41 10")).hex()
    with pytest.raises(ValueError, match="opened for editing"):
        edit_with_origins(edited, plan, original=original)


@pytest.mark.parametrize(("current_slots", "saved_slots", "reason"), [
    (_NAME + _SERIAL + _DUMMY, _NAME + _SERIAL + _DUMMY, "already exists"),
    (_DTD + _NAME + _TEXT, _NAME + _SERIAL + _DUMMY, "No room"),
    (_NAME + _DUMMY * 2, _NAME + _SERIAL * 2, "Ambiguous"),
    (_NAME + _DUMMY * 2, _NAME + _TEXT + _DUMMY, "Select an original"),
    (_NAME + _DUMMY * 2, _NAME + _DUMMY * 2, "Select an original"),
])
def test_restore_property_never_evicts_or_guesses(current_slots, saved_slots, reason):
    current = _edid(descriptors=current_slots)
    saved = _edid(descriptors=saved_slots)
    doc = parse_edid(current)
    with pytest.raises(ValueError, match=reason):
        edit_list(doc, "property", "reset", source=saved, index=2)
    assert doc.raw == current


def test_reserved_established_bits_belong_to_the_recipient(lg_g4):
    raw = bytearray(lg_g4.base.raw)
    raw[37] = 0xAD
    custom = parse_edid(checksum_block(raw) + lg_g4.raw[128:])
    cleared = edit_list(custom, "established", "clear")
    assert cleared.raw[35:38] == bytes.fromhex("00002d")
    restored = edit_list(cleared, "established", "reset", source=lg_g4.raw)
    assert restored.raw[37] & 0x7F == 0x2D


def test_detailed_reset_by_ordinal_keeps_current_siblings(lg_g4):
    first = set_detailed_timing(lg_g4, 0, h_front_porch=89)
    both = set_detailed_timing(first, 1, h_front_porch=90)
    assert both.raw != first.raw
    assert edit_list(both, "detailed", "reset", index=1, source=lg_g4.raw).raw == first.raw
    first = set_displayid_timing(lg_g4, 0, h_front_porch=18)
    both = set_displayid_timing(first, 1, h_front_porch=19)
    assert both.raw != first.raw
    assert edit_list(both, "detailed", "reset", block=3, index=1, source=lg_g4.raw).raw == first.raw


@pytest.mark.parametrize("base", [False, True])
def test_reset_of_one_changed_dtd_keeps_matching_native_and_preference_links(base):
    ref = "81" if base else "82"
    source = parse_edid(_edid(_cta("41 04 e2 0d " + ref, flags=2, tail=_INTERLACED),
                              _nested("e2 08 " + ref)))
    # The old document used HF-EEODB. Keep the new map and the unrelated VIC edit.
    saved = set_extension_override(source, True)
    mapped = set_block_map(source, True)
    expected = edit_record(mapped, 2, "replace", position=0, wire=bytes.fromhex("41 1f"))
    target = {} if base else {"target": "cta", "extension_index": 2}
    changed = set_detailed_timing(expected, 0, h_front_porch=90, **target)
    assert changed.raw != expected.raw
    restore = {} if base else {"block": 2, "source_block": 1}
    for slot in (None, 0):
        result = edit_list(changed, "detailed", "reset", index=slot, source=saved.raw, **restore)
        assert result.raw == expected.raw


@pytest.mark.parametrize("edit", ["reorder", "insert", "preference"])
def test_detailed_reset_does_not_redirect_new_preferences_to_an_original_slot(edit):
    source = parse_edid(_edid(_cta("e3 0d 82 83", tail=_INTERLACED + _DTD)))
    if edit == "reorder":
        current = move_detailed_timing(source, 0, 1, target="cta")
        current = set_detailed_timing(current, 1, target="cta", h_front_porch=90)
    elif edit == "insert":
        current = move_detailed_timing(source, 0, 0, copy=True, destination_target="cta")
        current = set_detailed_timing(current, 0, target="cta", h_front_porch=90)
        current = edit_record(current, 1, "replace", position=0, wire=bytes.fromhex("e3 0d 82 84"))
    else:
        current = set_detailed_timing(source, 0, target="cta", h_front_porch=90)
        current = edit_record(current, 1, "replace", position=0, wire=bytes.fromhex("e3 0d 83 82"))
    result = edit_list(current, "detailed", "reset", block=1, source=source.raw)
    # Only the unchanged second CTA timing still has a matching target.
    assert result.raw == _edid(_cta("e2 0d 83", tail=_INTERLACED + _DTD))


def test_vtb_standard_list_is_independent_of_detailed_and_cvt(lg_g4):
    base = set_standard_timings(lg_g4, [(1280, "16:9", i) for i in range(60, 68)])
    doc = add_extension(base, "vtb")
    full = set_standard_timings(doc, [(1280, "16:9", 60)], target="vtb", extension_index=4)
    empty = edit_list(full, "standard", "clear", block=4)
    assert full.raw != empty.raw == doc.raw
    assert edit_list(empty, "standard", "reset", block=4, source=full.raw).raw == full.raw


@pytest.mark.parametrize("group,action,extra", [
    ("standard", "reset", {}), ("standard", "clear", {"source": b""}),
    ("standard", "keep-first", {}), ("detailed", "keep-first", {"block": 2}),
    ("unknown", "clear", {}), ("identity", "clear", {}),
    ("records", "clear", {"block": 1}), ("detailed", "clear", {"index": 1}),
    ("detailed", "clear", {}), ("detailed", "clear", {"block": True}),
    ("extensions", "clear", {"block": 2}), ("records", "reset", {"source": b"\0" * 128}),
])
def test_invalid_list_requests_fail_without_changes(lg_g4, group, action, extra):
    original = lg_g4.raw
    with pytest.raises(ValueError):
        edit_list(lg_g4, group, action, **extra)
    assert lg_g4.raw == original


def test_restoring_wrong_type_or_overfull_list_fails_before_commit(lg_g4):
    other = add_extension(edit_list(lg_g4, "extensions", "clear"), "cta")
    with pytest.raises(ValueError, match="differs"):
        edit_list(other, "records", "reset", block=1, source=lg_g4.raw)
    dtd = lg_g4.raw[54:72]
    full = _doc(lg_g4, _cta("5f "+"04 "*31+"5f "+"04 "*31+"5f "+"04 "*31+"56 "+"04 "*22))
    recipient = _doc(lg_g4, _cta(tail=dtd))
    with pytest.raises(ValueError):
        edit_list(recipient, "records", "reset", block=1, source=full.raw)
    assert recipient.extension(1).raw[4:22] == dtd


def test_restored_color_map_uses_the_saved_order_and_does_not_retarget_others(lg_g4):
    # The first map applies to VIC 4 in the restored list and the other to VIC 31.
    source = _doc(lg_g4, _cta("42 10 04 e2 0f 02"), _cta("41 1f e2 0f 04"))
    dropped = edit_list(source, "records", "clear", block=1)
    assert cta_records(dropped.extension(2).raw)[-1].payload == bytes.fromhex("0f01")
    restored = edit_list(dropped, "records", "reset", block=1, source=source.raw)
    assert restored.raw == source.raw
    reversed_order = edit_record(source, 1, "replace", position=0, wire=bytes.fromhex("42 04 10"))
    assert edit_list(reversed_order, "records", "reset", block=1, source=source.raw).raw == source.raw


@pytest.mark.parametrize("group", ["records", "extension"])
def test_identical_cta_bytes_are_relinked_after_a_base_timing_move(lg_g4, group):
    source = _doc(lg_g4, _cta("e2 0d 81"))
    moved = move_detailed_timing(source, 0, 1)
    changed = edit_record(moved, 1, "replace", position=0, wire=bytes.fromhex("e2 0d 81"))
    assert changed.raw[128:] == source.raw[128:]
    restored = edit_list(changed, group, "reset", block=1, source=source.raw)
    assert restored.raw == moved.raw
    assert restored.raw[132:135] == bytes.fromhex("e2 0d 82")


def test_saved_preference_follows_a_dtd_moved_between_blocks(lg_g4):
    source = _doc(lg_g4, _cta("e2 0d 82"), _cta(tail=lg_g4.raw[54:72]))
    moved = move_detailed_timing(source, 1, 1, destination_target="cta", destination_extension_index=2)
    cleared = edit_list(moved, "records", "clear", block=1)
    restored = edit_list(cleared, "records", "reset", block=1, source=source.raw)
    assert restored.raw == moved.raw
    assert restored.raw[132:135] == bytes.fromhex("e2 0d 83")


@pytest.mark.parametrize("group", ["records", "extension", "extensions"])
def test_saved_preference_keeps_the_cta_copy_when_a_duplicate_base_dtd_is_removed(lg_g4, group):
    source = _doc(lg_g4, _cta("e2 0d 83", tail=lg_g4.raw[72:90]))
    local = edit_list(source, "detailed", "keep-first")
    restored = edit_list(local, group, "reset", block=0 if group == "extensions" else 1, source=source.raw)
    assert restored.raw == local.raw
    assert restored.raw[132:135] == bytes.fromhex("e2 0d 82")


@pytest.mark.parametrize("tail,preference", [
    (b"", "e2 0d 81"),
    (bytes.fromhex("64 19 00 40 41 00 26 30 18 88 36 00 80 68 21 00 00 1e"), "e2 0d 83"),
])
def test_whole_cta_reset_recounts_saved_native_timings_without_relinking_siblings_twice(lg_g4, tail, preference):
    from edid_wizard.validation import validated_document

    source = _doc(lg_g4, _cta("e2 0d 82", flags=2, tail=tail), _cta(preference, flags=2))
    local = edit_list(source, "detailed", "keep-first")
    # With a third DTD the sibling now selects 130. In the source, 130 was
    # the removed base timing, so applying the saved mapping twice loses it.
    assert local.raw[260:263] == bytes.fromhex("e2 0d 82" if tail else "e2 0d 81")
    restored = edit_list(local, "extension", "reset", block=1, source=source.raw)
    assert [ext.raw[3] & 15 for ext in restored.extensions] == [1, 1]
    assert validated_document(restored.raw).raw == local.raw


@pytest.mark.parametrize("nested", [False, True])
def test_whole_cta_reset_keeps_basic_audio_required_by_a_sibling(lg_g4, nested):
    from edid_wizard.validation import validated_document

    source = _doc(lg_g4, _cta(), _nested("41 04") if nested else _cta())
    sibling = _nested("41 04 23 09 07 07") if nested else _cta("23 09 07 07", flags=64)
    local = _doc(lg_g4, _cta(flags=64), sibling)
    restored = edit_list(local, "extension", "reset", block=1, source=source.raw)
    assert restored.cta.basic_audio
    assert validated_document(restored.raw).raw == local.raw


@pytest.mark.parametrize("modes,reference,translated", [
    ("41 10 41 04 41 10", "e2 0f 04", "e2 0f 02"),  # second occurrence of VIC 16
    ("e8 2a 00 03ff139f0531 e8 2a 00 03ff139f0532", "e2 0d 91", "e2 0d 92"),
])
def test_restoring_references_after_sibling_record_moves(lg_g4, modes, reference, translated):
    source = _doc(lg_g4, _cta(modes), _cta(reference))
    last = len(cta_records(source.extension(1).raw)) - 1
    moved = edit_record(source, 1, "move", position=last, destination=last - 1)
    cleared = edit_list(moved, "records", "clear", block=2)
    restored = edit_list(cleared, "records", "reset", block=2, source=source.raw)
    assert restored.raw == moved.raw
    assert restored.raw[260:263] == bytes.fromhex(translated)


def test_restoring_a_video_list_preserves_sibling_map_for_a_surviving_mode(lg_g4):
    source = _doc(lg_g4, _cta("42 10 04"), _cta("e2 0f 01"))
    moved = edit_record(source, 1, "replace", position=0, wire=bytes.fromhex("42 04 10"))
    assert moved.raw[260:263] == bytes.fromhex("e2 0f 02")
    assert edit_list(moved, "records", "reset", block=1, source=source.raw).raw == source.raw


def test_saved_map_keeps_the_local_vic_when_a_duplicate_in_a_sibling_is_removed(lg_g4):
    source = _doc(lg_g4, _cta("41 04"), _cta("41 04 e2 0f 02"))
    local = edit_list(source, "records", "clear", block=1)
    assert local.raw[262:265] == bytes.fromhex("e2 0f 01")
    assert edit_list(local, "records", "reset", block=2, source=source.raw).raw == local.raw


def test_saved_map_follows_a_mode_to_another_extension(lg_g4):
    source = _doc(lg_g4, _cta("41 10"), _cta("41 04"), _cta("e2 0f 01"))
    moved = move_extension(source, 1, 2)
    cleared = edit_list(moved, "records", "clear", block=3)
    assert moved.raw[388:391] == bytes.fromhex("e2 0f 02")
    assert edit_list(cleared, "records", "reset", block=3, source=source.raw).raw == moved.raw


@pytest.mark.parametrize("group", ["records", "extension"])
def test_restore_eeodb_source_to_mapped_cta_keeps_current_enumeration(group):
    original = parse_edid(_edid(_cta("41 10 e2 0f 01 e2 0d 82", tail=_INTERLACED), _cta("41 04")))
    saved = set_extension_override(original, True)
    mapped = set_block_map(original, True)
    cleared = edit_list(mapped, "records", "clear", block=2)
    restored = edit_list(cleared, group, "reset", block=2, source=saved.raw, source_block=1)
    assert restored.raw == mapped.raw


def test_local_extension_count_override_does_not_shift_saved_color_map(lg_g4):
    source = _doc(lg_g4, _cta("41 10 e2 0f 01"), _cta())
    local = set_extension_override(source, True)
    cleared = edit_list(local, "records", "clear", block=1)
    assert edit_list(cleared, "records", "reset", block=1, source=source.raw).raw == local.raw


def test_restoring_extension_list_retains_changed_identity_and_display_capabilities(lg_g4):
    altered = set_serial_number(lg_g4, 0x01010101)
    off = set_allm(altered, False)
    assert edit_list(off, "extensions", "reset", source=lg_g4.raw).raw == altered.raw


def test_exact_block_reset_replaces_original_cec_but_preserves_other_blocks(lg_g4):
    from edid_wizard.modifier import set_hdmi_physical_address

    other = set_serial_number(lg_g4, 123)
    changed = set_hdmi_physical_address(other, "2.0.0.0")
    assert changed.raw != other.raw
    assert edit_list(changed, "extension", "reset", block=2, source=lg_g4.raw).raw == other.raw
    changed = set_displayid_timing(other, 0, h_front_porch=18)
    assert edit_list(changed, "extension", "reset", block=3, source=lg_g4.raw).raw == other.raw


def test_vtb_priority_slots_checked_for_imported_and_restored_edits(lg_g4):
    from edid_wizard.validation import validated_document

    source = set_standard_timings(lg_g4, [(1280, "16:9", i) for i in range(60, 68)])
    doc = add_extension(source, "vtb")
    full = set_standard_timings(doc, [(1920, "16:9", 60)], target="vtb", extension_index=4)
    with pytest.raises(ValueError, match="eight"):
        edit_list(full, "standard", "clear")
    raw = bytearray(full.base.raw)
    raw[38:40] = b"\1\1"
    with pytest.raises(ValueError, match="eight"):
        validated_document(checksum_block(raw) + full.raw[128:])
    legacy = bytearray(lg_g4.base.raw)
    legacy[19] = 2
    legacy[126] = 0
    with pytest.raises(ValueError, match="1.3"):
        add_extension(parse_edid(checksum_block(legacy)), "vtb")


def test_extension_list_reset_keeps_matching_selection_and_clears_unrelated_one(lg_g4):
    saved = _doc(lg_g4, _cta("41 5f"), _cta("41 10"))
    selected = saved.with_extension(2)
    same = edit_list(selected, "extensions", "reset", source=saved.raw)
    assert same.cta_index == 2
    updated = set_video_mode(same, 0, vic=31)
    assert updated.extension(1).raw == saved.extension(1).raw
    assert updated.extension(2).raw == _cta("41 1f")

    other = _doc(lg_g4, _cta("41 10"), _cta("41 5f"))
    reset = edit_list(selected, "extensions", "reset", source=other.raw)
    assert reset.raw == other.raw
    assert reset.cta_index is reset.cta is None
    with pytest.raises(ValueError, match="No CTA"):
        set_video_mode(reset, 0, vic=31)


@pytest.mark.parametrize("version", [0x12, 0x20])
def test_detailed_reset_after_map_insertion_keeps_saved_displayid_priority(version):
    if version == 0x12:
        first = _record(3, _timing(14850), 1)
        second = _record(3, _timing(14851), 1)
    else:
        first = _record(0x22, _timing(148500))
        second = _record(0x22, _timing(148501) + b"\xb6", 0x1A)
    modes = _record(0x81, bytes.fromhex("41 10"))
    saved = parse_edid(_edid(_cta("41 04"), _section(first, second, modes, version=version)))
    moved = edit_record(saved, 2, "move", position=2, destination=0)
    left = remove_detailed_timing(moved.with_extension(2), 0, target="displayid")
    assert left.extension(2).raw == _section(modes, second, version=version)
    edited = edit_record(left, 1, "replace", position=0, wire=bytes.fromhex("41 1f"))
    current = set_block_map(edited, True).with_cta_collection(3, 0)
    options = {"block": 3, "source": saved.raw, "source_block": 2}
    with pytest.raises(ValueError, match="No matching DisplayID timing"):
        edit_list(current, "detailed", "reset", index=1, **options)
    if version == 0x20:
        with pytest.raises(ValueError, match="Timing formats differ"):
            edit_list(current, "detailed", "reset", index=0, **options)
    restored = edit_list(current, "detailed", "reset", **options)
    assert restored.raw[:384] == current.raw[:384]
    assert restored.extension(3).raw == _section(modes, first, second, version=version)
    assert restored.cta_collection_index == 0
    assert edit_list(restored, "detailed", "reset", **options).raw == restored.raw


def test_detailed_list_changes_follow_the_embedded_collection(lg_g4):
    timing = _record(0x22, _timing(148500))
    modes = _record(0x81, bytes.fromhex("41 10"))
    saved = _doc(lg_g4, _cta("41 5f"), _section(timing, modes))
    selected = saved.with_cta_collection(2, 1)
    cleared = edit_list(selected, "detailed", "clear", block=2)
    assert cleared.cta_collection_index == 0
    assert cleared.extension(2).raw == _nested("41 10")
    reset = edit_list(cleared, "detailed", "reset", block=2, source=saved.raw)
    assert reset.raw == saved.raw
    assert reset.cta_collection_index == 1
    updated = set_video_mode(reset, 0, vic=31)
    assert updated.extension(1).raw == saved.extension(1).raw
    assert updated.extension(2).raw == _section(timing, _record(0x81, bytes.fromhex("41 1f")))


@pytest.mark.parametrize("group", ["extension", "records"])
def test_moved_reset_keeps_duplicate_video_and_dtd_links_on_the_original_section(lg_g4, group):
    # Both CTA extensions and the base advertise the same DTD. Both CTA lists
    # contain VIC 4. The references belong to the moved copies in both lists.
    timing = lg_g4.raw[54:72]
    saved = _doc(lg_g4, _cta("41 04 e2 0f 01 e2 0d 83", tail=timing), _cta("41 04", tail=timing))
    moved = move_extension(saved, 1, 2)
    assert moved.extension(2).raw == _cta("41 04 e2 0f 02 e2 0d 84", tail=timing)
    changed = edit_list(set_serial_number(moved, 317), "records", "clear", block=2)
    restored = change(changed.raw, group, "reset", 2, source=saved.raw.hex(), source_block=1)
    assert restored == set_serial_number(moved, 317).raw


@pytest.mark.parametrize(("timing", "reference"), [
    (None, "e2 0d 83"),
    ("41 04", "e2 0f 01"),
    ("41 04", "e1 0f"),
    ("41 04", "6b 03 0c 00 10 00 00 44 20 80 01 00"),
    ("41 04", "6c 03 0c 00 10 00 00 44 20 a0 02 00 01"),
    ("e8 2a 00 03 ff13 9f05 31", "e2 0d 91"),
    ("e8 2a 00 03 ff13 9f05 31", "e2 08 91"),
])
def test_moved_reset_does_not_guess_between_duplicate_targets_in_other_blocks(lg_g4, timing, reference):
    sibling = _cta(timing) if timing else _cta(tail=lg_g4.raw[54:72])
    link = _cta(reference)
    saved = _doc(lg_g4, sibling, sibling, link)
    moved = move_extension(saved, 3, 1)
    cleared = edit_list(moved, "records", "clear", block=1)
    with pytest.raises(ValueError, match="Ambiguous duplicate"):
        edit_list(cleared, "records", "reset", block=1, source=saved.raw, source_block=3)


def test_reset_after_map_insertion_preserves_the_map_and_other_edits(lg_g4):
    saved = _doc(lg_g4, _cta("41 04"), _cta("41 10"))
    mapped = set_block_map(saved, True)
    changed = edit_record(mapped, 3, "replace", position=0, wire=b"\x41\x1f")
    cleared = edit_list(changed, "records", "clear", block=2)
    assert edit_list(cleared, "extension", "reset", block=2, source=saved.raw, source_block=1).raw == changed.raw
    with pytest.raises(ValueError, match="map"):
        edit_list(cleared, "extension", "reset", block=2, source=mapped.raw, source_block=1)
    with pytest.raises(ValueError, match="map"):
        edit_list(cleared, "extension", "reset", block=1, source=saved.raw, source_block=2)


@pytest.mark.parametrize("group", ["detailed", "standard", "cvt"])
def test_moved_vtb_reset_uses_original_sublist_only(lg_g4, group):
    vtb = bytes.fromhex("10 01 01 01 01") + lg_g4.raw[54:72] + bytes.fromhex("1b 24 3f 81 c0")
    base = set_standard_timings(lg_g4, [(1280, "16:9", i) for i in range(60, 68)])
    saved = _doc(base, checksum_block(vtb.ljust(128, b"\0")), _cta("41 04"))
    moved = move_extension(saved, 1, 2)
    cleared = edit_list(moved, group, "clear", block=2)
    assert cleared.raw != moved.raw
    assert edit_list(cleared, group, "reset", block=2, source=saved.raw, source_block=1).raw == moved.raw


@pytest.mark.parametrize("version", [0x12, 0x20])
@pytest.mark.parametrize("insert_cta", [False, True])
def test_reset_cru_displayid_primary_restores_zero_product_type(version, insert_cta):
    # CRU clears byte 3 even in the first section of each generation.
    legacy = (_section(bytes(121), version=0x12, product=0),) if version == 0x20 else ()
    original = parse_edid(_edid(*legacy, _section(bytes(121), version=version, product=0)))
    index = len(legacy) + 1
    edited = set_displayid_product_type(original.with_extension(index), 2)
    if insert_cta:
        current = add_extension(edited, "cta", before=1)
        expected = add_extension(original, "cta", before=1)
        restored = edit_list(current, "extension", "reset", block=index + 1, source=original.raw, source_block=index)
    else:
        expected = original
        restored = edit_list(edited, "extension", "reset", block=index, source=original.raw)
    assert restored.raw == expected.raw


def test_reset_cru_displayid_does_not_promote_a_continuation_in_place():
    original = _edid(_cta(), _section(product=2))
    current = parse_edid(_edid(_section(product=2), _section(product=0)))
    with pytest.raises(ValueError, match="Reset all extensions"):
        edit_list(current, "extension", "reset", block=2, source=original)


def test_reset_compact_displayid_restores_its_fill_with_updated_section_count():
    timing = _record(0x22, _timing(148500))
    saved = _edid(_section(timing, bytes(7), following=1), _section(product=0))
    current = add_extension(parse_edid(saved), "displayid-2")
    edited = set_displayid_timing(current.with_extension(1), 0, h_front_porch=90)
    restored = edit_list(edited, "extension", "reset", block=1, source=saved)
    assert restored.extension(1).raw == _section(timing, bytes(7))
    assert restored.raw == current.raw


@pytest.mark.parametrize("damage", ["count", "current-count", "inner", "outer"])
def test_reset_compact_displayid_rejects_invalid_input(damage):
    timing = _record(0x22, _timing(148500))
    first = bytearray(_section(timing, bytes(7), following=1))
    if damage == "inner":
        first[5 + first[2]] ^= 1
        first = checksum_block(first)
    if damage == "outer":
        first[-1] ^= 1
    # An unchanged count byte can be wrong for one of the two documents.
    blank, tail = _section(following=1), _section(product=0)
    current = _edid(blank) if damage == "current-count" else _edid(blank, tail)
    saved = _edid(bytes(first)) if damage == "count" else _edid(bytes(first), tail)
    with pytest.raises(ValueError, match="section count" if damage.endswith("count") else "checksum"):
        edit_list(parse_edid(current), "extension", "reset", block=1, source=saved)


@pytest.mark.parametrize("group", ["detailed", "extension"])
def test_moved_displayid_reset_preserves_the_new_primary_section(lg_g4, group):
    primary = _section(_record(0x22, _timing(148500)))
    other = _section(_record(0x22, _timing(148510)), product=0)
    saved = _doc(lg_g4, primary, other)
    moved = move_extension(saved, 1, 2)
    cleared = edit_list(moved, "detailed", "clear", block=2)
    assert edit_list(cleared, group, "reset", block=2, source=saved.raw, source_block=1).raw == moved.raw


def test_source_block_only_names_a_saved_extension_for_a_specific_reset(lg_g4):
    saved = _doc(lg_g4, _cta("41 04"), _cta("41 10"))
    for group, block in [("identity", 0), ("extensions", 0), ("detailed", 0), ("unknown", 1)]:
        with pytest.raises(ValueError, match="source_block"):
            edit_list(saved, group, "reset", block=block, source=saved.raw, source_block=1)
    with pytest.raises(ValueError, match="source_block"):
        edit_list(saved, "records", "clear", block=1, source_block=2)
    for invalid in (True, 0, -1, 3, "1"):
        with pytest.raises(ValueError):
            edit_list(saved, "records", "reset", block=1, source=saved.raw, source_block=invalid)


def _timing_vtb(*rows):
    return _block(bytes([0x10, 1, len(rows), 0, 0]) + b"".join(rows))


@pytest.mark.parametrize(("kind", "empty"), [
    ("cta", _cta()), ("vtb", _timing_vtb()),
    ("displayid-1", _section(bytes(121), version=0x12, product=0)),
    ("displayid-2", _section(bytes(121))),
])
def test_replace_populated_extension_preserves_slot_and_reset_origin(kind, empty):
    sibling = _timing_vtb(_INTERLACED)
    original = _edid(_block(bytes.fromhex("f0 10 02")), sibling, _cta("41 04", tail=_DTD))
    plan = [{"type": "edit_list", "params": {"group": "extension", "action": "replace-" + kind, "block": 3}}]
    result, origins, reseed = edit_with_origins(original, plan)
    assert result.raw == _edid(_block(bytes([0xf0, 0x10, empty[0]])), sibling, empty)
    assert origins == (None, 2, 3) and not reseed
    assert change(result.raw, "extension", "reset", 3, source=original.hex()) == original


@pytest.mark.parametrize("original", [
    _cta("65 03 0c 00 10 00", tail=_INTERLACED + _TEXT),
    _block(bytes.fromhex("02 02 08 00 00 00 00 00") + _INTERLACED + _TEXT),
    _section(_record(0x0C, bytes([1]) * 13), version=0x12),
])
def test_reset_after_replacement_restores_local_hardware_only_from_opened_bytes(original):
    opened = _edid(original, _timing_vtb())
    swapped = change(opened, "extension", "exchange", 1, index=2)
    changed = change(swapped, "extension", "replace-vtb", 2)
    params = {"group": "extension", "action": "reset", "block": 2, "source_block": 1,
              "source": opened.hex(), "restore_local": True}
    plan = [{"type": "edit_list", "params": params}]
    result, positions, _ = edit_with_origins(changed, plan, original=opened)
    assert result.raw == swapped and positions == (1, 2)
    with pytest.raises(ValueError, match="opened for editing"):
        edit_with_origins(changed, plan, original=_edid(original, _timing_vtb(), foreign=True))
    with pytest.raises(ValueError):
        copy_extension(parse_edid(changed), opened, 1, index=2, require_exact=True)


def test_type_change_keeps_shared_detailed_timings_and_relinks_siblings():
    # The base and the later CTA each have the same DTD. Follow the latter across both changes.
    first = _cta("41 04", tail=_INTERLACED + _DTD + _TEXT)
    last = _cta("e2 0d 84", tail=_DTD)
    source = _edid(first, last)
    moved = change(source, "extension", "replace-vtb", 1, keep_shared=True)
    assert moved == _edid(_timing_vtb(_INTERLACED, _DTD), _cta("e2 0d 82", tail=_DTD))
    restored, _, _ = edit_with_origins(moved, [{"type": "edit_list", "params": {
        "group": "extension", "action": "reset", "block": 1, "source": source.hex(), "restore_local": True,
    }}], original=source)
    assert restored.raw == source
    vtb = _block(bytes.fromhex("10 01 02 01 01") + _INTERLACED + _DTD + bytes.fromhex("7f 14 29 d1 c0"))
    current = set_standard_timings(parse_edid(_edid(vtb, _cta("e2 0d 82", tail=_DTD))),
                                   [(1280, "16:9", hz) for hz in range(60, 68)])
    result = change(current.raw, "extension", "replace-cta", 1, keep_shared=True)
    assert result == current.raw[:128] + _cta(tail=_INTERLACED + _DTD) + last
    with pytest.raises(ValueError, match="referenced detailed"):
        change(_edid(first, _cta("e2 0d 82")), "extension", "replace-vtb", 1, keep_shared=True)
    with pytest.raises(ValueError, match="4:2:0"):
        change(_edid(first, _cta("41 10 e2 0f 01")), "extension", "replace-vtb", 1, keep_shared=True)
    with pytest.raises(ValueError, match="redirect"):
        edit_with_origins(_edid(_timing_vtb(), _cta("41 10 e2 0f 01")), [{"type": "edit_list", "params": {
            "group": "extension", "action": "reset", "block": 1, "source": source.hex(), "restore_local": True,
        }}], original=source)


@pytest.mark.parametrize(("version", "tag", "clock", "destination"), [
    (0x12, 3, 14850, 0x20), (0x20, 0x22, 148500, 0x12),
])
def test_displayid_version_change_keeps_raw_records_as_draft(version, tag, clock, destination):
    rows = _record(tag, _timing(clock), 1) + _record(0x81, bytes.fromhex("41 04 e2 0f 01"))
    original = _edid(_section(rows, version=version))
    action = "replace-displayid-" + str(destination >> 4)
    changed = change(original, "extension", action, 1, keep_shared=True)
    assert changed == _edid(_section(rows.ljust(121, b"\0"), version=destination, product=0))
    review = review_document(original, changed)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert "another DisplayID version" in review["errors"][0]
    plan = [{"type": "edit_list", "params": {"action": "reset", "group": "extension", "block": 1,
                                              "source": original.hex(), "restore_local": True}}]
    assert edit_with_origins(changed, plan, original=original)[0].raw == original


@pytest.mark.parametrize(("action", "extra"), [
    ("replace-cta", {"keep_shared": True}), ("replace-vtb", {"keep_shared": True}),
    ("replace-displayid-2", {"keep_shared": True}), ("replace-vtb", {"restore_local": True}),
    ("to-vtb", {"keep_shared": True}), ("replace-vtb", {"keep_shared": 1}),
    ("reset", {"source": _edid(_cta()), "restore_local": True}),
])
def test_type_change_rejects_unrelated_lists_and_unbound_reset_options(action, extra):
    with pytest.raises(ValueError):
        edit_list(parse_edid(_edid(_cta("41 10"))), "extension", action, block=1, **extra)


@pytest.mark.parametrize(("source", "reason"), [
    (_edid(_cta(tail=_DTD), _cta("e2 0d 82", tail=_DTD)), "referenced detailed"),
    (_edid(_cta("41 10"), _cta("41 10 e2 0f 01")), "4:2:0"),
    (_edid(_cta("41 5f"), _cta("6b 03 0c 00 10 00 00 44 20 00 20 01")), "matching CTA"),
    (_edid(_cta("e2 78 02"), _timing_vtb(), count=1), "override"),
    (_edid(_cta("41 04"), rev=2), "requires EDID"),
])
def test_empty_replacement_refuses_redirected_links_and_invalid_headers(source, reason):
    doc = parse_edid(source)
    with pytest.raises(ValueError, match=reason):
        edit_list(doc, "extension", "replace-vtb", block=1)
    assert doc.raw == source


def test_exchange_nonadjacent_extensions_preserves_middle_owner_and_relinks():
    first = _cta("41 10", tail=_DTD)
    middle = _cta("41 04 e2 0f 01 e2 0d 82", tail=_DTD)
    moved = _cta("41 04 e2 0f 02 e2 0d 83", tail=_DTD)
    last = _timing_vtb(_INTERLACED)
    source = _edid(_block(bytes.fromhex("f0 02 02 10")), first, middle, last)
    expected = _edid(_block(bytes.fromhex("f0 10 02 02")), last, moved, first)
    plan = [{"type": "edit_list", "params": {"group": "extension", "action": "exchange", "block": 2, "index": 4}}]
    result, origins, reseed = edit_with_origins(source, plan)
    assert result.raw == expected and origins == (None, 4, 3, 2) and not reseed
    assert change(result.raw, "extension", "exchange", 4, index=2) == source
    selected = parse_edid(source).with_extension(2)
    assert edit_list(selected, "extension", "exchange", block=2, index=4).cta_index == 4
    for index in (None, True, 0, 1, 5):
        with pytest.raises(ValueError):
            edit_list(selected, "extension", "exchange", block=2, index=index)
    override = _edid(_cta("e2 78 02"), last, count=1)
    with pytest.raises(ValueError, match="first"):
        change(override, "extension", "exchange", 1, index=2)


@pytest.mark.parametrize(("first", "second", "links"), [
    ("e3 23 01 48", "e3 23 01 49", "e2 08 fe e2 0d fe"),
    ("e3 23 01 48", "e3 23 01 48 41 10", "e2 0d fe"),
    ("c3 01 88 92", "c3 41 88 92", "e2 08 a6"),
])
def test_exchange_never_drops_or_redirects_first_only_references(first, second, links):
    source = _edid(_cta(first), _timing_vtb(), _cta(second), _nested(links))
    with pytest.raises(ValueError, match="Reordering would redirect a video preference or native timing"):
        change(source, "extension", "exchange", 1, index=3)
    assert change(source, "extension", "exchange", 1, index=2) == _edid(
        _timing_vtb(), _cta(first), _cta(second), _nested(links),
    )


@pytest.mark.parametrize(("first", "second", "links"), [
    ("e3 23 01 48", "e3 23 01 49", "e2 08 fe e2 0d fe"),
    ("e3 23 01 48", "e3 23 01 48 41 10", "e2 0d fe"),
    ("c3 01 88 92", "c3 41 88 92", "e2 08 a6"),
])
def test_move_and_insert_keep_the_original_first_only_target(first, second, links):
    a, b, vtb, linked = _cta(first), _cta(second), _timing_vtb(), _nested(links)
    for blocks in ((a, b, linked), (a, vtb, b, linked)):
        source = _edid(*blocks)
        doc = parse_edid(source)
        last = len(blocks) - 1
        with pytest.raises(ValueError, match="Reordering would redirect"):
            move_extension(doc, 1, last)
        with pytest.raises(ValueError, match="Reordering would redirect"):
            move_extension(doc, last, 1)
        with pytest.raises(ValueError, match="Reordering would redirect"):
            add_extension(doc, copy_from=last, before=1)
        assert doc.raw == source
    # The first record can move past a block that does not contain its target type.
    moved = move_extension(parse_edid(_edid(a, vtb, b, linked)), 1, 2)
    assert moved.raw == _edid(vtb, a, b, linked)
    assert move_extension(moved, 2, 1).raw == _edid(a, vtb, b, linked)
    assert move_extension(parse_edid(_edid(a, b)), 1, 2).raw == _edid(b, a)


def test_first_only_target_follows_original_past_an_automatic_block_map():
    linked = _cta("e3 23 01 48 e2 08 fe e2 0d fe")
    doc = parse_edid(_edid(linked, rev=3))
    moved = add_extension(doc, "vtb", before=1)
    assert moved.raw == _edid(_block(bytes.fromhex("f0 10 02")), _timing_vtb(), linked, rev=3)
    assert move_extension(moved, 3, 2).raw == _edid(
        _block(bytes.fromhex("f0 02 10")), linked, _timing_vtb(), rev=3,
    )


@pytest.mark.parametrize("block", [2, 4])
def test_reset_repairs_the_original_count_only_when_the_displayid_chain_fits(block):
    primary = _section(_record(0x81, bytes.fromhex("41 04")), product=3, following=1)
    continuation = _section(_record(0x81, bytes.fromhex("41 10")), product=0)
    source = _edid(_block(bytes.fromhex("f0 70 10 70")), primary, _timing_vtb(), continuation)
    changed = change(source, "extension", "replace-vtb", block)
    plan = [{"type": "edit_list", "params": {
        "group": "extension", "action": "reset", "source": source.hex(), "block": block, "restore_local": True,
    }}]
    restored, positions, _ = edit_with_origins(changed, plan, original=source)
    assert restored.raw == source and positions == (None, 2, 3, 4)
    if block == 2:
        # Removing its continuation makes the saved first header inapplicable.
        reduced = _edid(_block(bytes.fromhex("f0 10 10")), _timing_vtb(), _timing_vtb())
        with pytest.raises(ValueError, match="128 bytes"):
            edit_with_origins(reduced, plan, original=source)


def test_exchange_and_exact_paste_preserve_counted_displayid_headers():
    mapping = _block(bytes.fromhex("f0 70 10 70"))

    def doc(first, last):
        primary = _section(_record(0x81, bytes([0x41, first])), product=3, following=1)
        continuation = _section(_record(0x81, bytes([0x41, last])), product=0)
        return _edid(mapping, primary, _timing_vtb(), continuation)

    source = doc(4, 16)
    swapped = change(source, "extension", "exchange", 2, index=4)
    assert swapped == doc(16, 4)
    assert change(swapped, "extension", "exchange", 4, index=2) == source
    pasted = copy_extension(parse_edid(source), doc(31, 4), 2, index=2, require_exact=True)
    assert pasted.raw == doc(31, 16)


@pytest.mark.parametrize("revision", [1, 2, 3])
def test_require_exact_copy_keeps_cta_revision_and_padding(revision):
    padded = _block(bytes([2, revision, 8, 0]) + bytes(4) + _DTD)
    source = _edid(padded, foreign=True)
    current = _edid(_timing_vtb())
    params = {"source": source.hex(), "source_index": 1, "index": 1, "require_exact": True}
    result = edit_document(current, [{"type": "copy_extension", "params": params}])
    assert result.raw == _edid(padded)
    assert inspect_document(result)["extensions"][0]["free"] == (105 if revision == 3 else 101)
    assert change(result.raw, "extension", "reset", 1, source=current.hex()) == current


def test_exact_extension_copy_refuses_to_overwrite_local_addresses_or_counts():
    local = parse_edid(_edid(_cta("65 03 0c 00 10 00 41 04")))
    source = _edid(_cta("65 03 0c 00 20 00 41 10"))
    with pytest.raises(ValueError, match="128 bytes"):
        copy_extension(local, source, 1, index=1, require_exact=True)
    assert copy_extension(local, source, 1, index=1).raw == _edid(_cta("65 03 0c 00 10 00 41 10"))
    override = parse_edid(_edid(_cta("e2 78 02"), _timing_vtb(), count=1))
    with pytest.raises(ValueError, match="override"):
        copy_extension(override, _edid(_block(bytes.fromhex("02 02 04"))), 1, index=1)
    with pytest.raises(ValueError, match="128 bytes"):
        copy_extension(override, _edid(_cta("41 10")), 1, index=1, require_exact=True)


@pytest.mark.parametrize("carrier", [_cta, _nested])
@pytest.mark.parametrize("codes", ["00 05 ff", "01 01"])
def test_hdmi_draft_reset_restores_only_original_codes_in_the_moved_block(carrier, codes):
    def block(address, vics):
        payload = bytes.fromhex(f"03 0c 00 {address} 00 00 44 20 00") + bytes([len(vics) << 5]) + vics
        return carrier("41 5f " + (bytes([0x60 + len(payload)]) + payload).hex())

    vics = bytes.fromhex(codes)
    original = _edid(_cta(), block("10", vics))
    current = _edid(block("20", b""), _cta())
    params = {"group": "hdmi", "action": "reset", "block": 1, "source_block": 2, "source": original.hex()}
    if carrier is _nested:
        params["collection_index"] = 0
    plan = [{"type": "edit_list", "params": params}]
    result, origins, _ = edit_with_origins(current, plan, original=original)
    assert result.raw == _edid(block("20", vics), _cta()) and origins == (1, 2)
    review = review_document(original, result.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    with pytest.raises(ValueError, match="opened for editing"):
        edit_with_origins(current, plan, original=current)


@pytest.mark.parametrize("carrier", [_cta, _nested])
@pytest.mark.parametrize("codes", [b"\0", b"\x05", b"\xff", b"\x01\x01"])
def test_repaired_hdmi_codes_allow_file_export_but_do_not_authorize_activation(carrier, codes):
    def doc(vics):
        payload = bytes.fromhex("03 0c 00 10 00 00 44 20 00") + bytes([len(vics) << 5]) + vics
        return _edid(carrier("41 5f " + (bytes([0x60 + len(payload)]) + payload).hex()))

    original = doc(codes)
    cleared = doc(b"")
    review = review_document(original, cleared)
    if codes == b"\x01\x01":
        # D3.3: repairing duplicate HDMI VIC is allowed for both export and activation.
        assert review["valid_export"] and review["can_activate"]
    else:
        assert review["valid_export"] and not review["can_activate"]
        assert review["activation_errors"]
    assert not review_document(cleared, original)["valid_export"]


@pytest.mark.parametrize("added", [False, True])
def test_hdmi_reset_tracks_only_a_sole_shifted_collection(added):
    timing = _record(0x22, _timing(148500))
    other = _record(0x81, bytes.fromhex("41 10"))
    original = _record(0x81, bytes.fromhex("41 5f 6c 03 0c 00 10 00 00 44 20 00 40 01 01"))
    cleared = _record(0x81, bytes.fromhex("41 5f 6a 03 0c 00 20 00 00 44 20 00 00"))
    expected = _record(0x81, bytes.fromhex("41 5f 6c 03 0c 00 20 00 00 44 20 00 40 01 01"))
    before, after = (b"", timing) if added else (timing, b"")

    def reset(source, current, index):
        return edit_list(parse_edid(_edid(_section(*current))), "hdmi", "reset", block=1,
                         source=_edid(_section(*source)), collection_index=index)

    result = reset((before, original), (after, cleared), int(added))
    assert result.raw == _edid(_section(after, expected))
    assert result.cta_collection_index == int(added)
    with pytest.raises(ValueError, match="not a CTA collection"):
        reset((before, original), (after, cleared), int(not added))
    # One HDMI record is insufficient to identify a shifted owner among multiple collections.
    with pytest.raises(ValueError, match="HDMI VSDB not found" if added else "not a CTA collection"):
        reset((before, original, other), (after, cleared), int(added))
    with pytest.raises(ValueError, match="not a CTA collection"):
        reset((before, original), (after, cleared, other), int(added))


def test_hdmi_draft_reset_refuses_ambiguous_records_and_lost_aliases():
    hdmi = "6b 03 0c 00 10 00 00 44 20 00 20 01 "
    saved = _edid(_cta("41 5f " + hdmi))
    ambiguous = _edid(_cta("41 5f " + hdmi * 2))
    for source, current in ((saved, ambiguous), (ambiguous, saved)):
        with pytest.raises(ValueError, match="exactly one"):
            change(current, "hdmi", "reset", 1, source=source.hex())
    with pytest.raises(ValueError, match="matching CTA"):
        change(_edid(_cta("65 03 0c 00 20 00")), "hdmi", "reset", 1, source=saved.hex())


def test_vtb_standard_reset_counts_cvt_bytes_before_replacing_any_list():
    def doc(vtb):
        return set_standard_timings(parse_edid(_edid(vtb)), [(1280, "16:9", hz) for hz in range(60, 68)])

    saved = doc(_block(bytes.fromhex("10 01 00 00 02 81 c0 81 c1")))
    full = _block(bytes.fromhex("10 01 06 04 00") + _DTD * 6 + bytes.fromhex("7f 14 29") * 4)
    current = doc(full)
    with pytest.raises(ValueError, match="122 bytes"):
        edit_list(current, "standard", "reset", block=1, source=saved.raw)
    assert current.extension(1).raw == full


@pytest.mark.parametrize("revision", [1, 2])
def test_mapped_legacy_cta_copy_and_vtb_move_keep_the_referenced_dtd(revision):
    header = bytes([2, revision, 4, 0])
    legacy = _block(header + _INTERLACED + _TEXT)
    block_map = _block(bytes.fromhex("f0 02 02 10"))
    saved = _edid(block_map, legacy, _cta("e2 0d 82"), _timing_vtb(_INTERLACED))
    source = parse_edid(saved)
    copied = move_detailed_timing(source, 0, 0, copy=True, destination_target="cta", destination_extension_index=2)
    assert copied.raw == _edid(block_map, _block(header + _DTD + _INTERLACED + _TEXT),
                                _cta("e2 0d 83"), _timing_vtb(_INTERLACED))
    moved = move_detailed_timing(copied, 0, 0, target="cta", extension_index=2,
                                 destination_target="vtb", destination_extension_index=4)
    assert moved.raw == _edid(block_map, legacy, _cta("e2 0d 82"), _timing_vtb(_DTD, _INTERLACED))
    assert move_detailed_timing(moved, 1, 1, target="vtb", extension_index=4) is moved
    assert edit_list(moved, "extension", "reset", block=4, source=saved).raw == saved
    with pytest.raises(ValueError, match="readable CTA"):
        move_detailed_timing(source, 0, 0, target="cta", extension_index=4)
    with pytest.raises(ValueError, match="Select a DisplayID"):
        remove_detailed_timing(source, 0, target="displayid", extension_index=2)
    with pytest.raises(ValueError, match="base timing"):
        move_detailed_timing(source, 0, 0, target="base", extension_index=2)


@pytest.mark.parametrize("revision,reason", [(1, "No room"), (2, "No room"), (4, "Unsupported CTA revision")])
def test_copy_obeys_legacy_cta_capacity_and_does_not_invent_future_layouts(revision, reason):
    original = _block(bytes([2, revision, 4, 0]) + _INTERLACED * (1 if revision == 4 else 6))
    source = parse_edid(_edid(original))
    with pytest.raises(ValueError, match=reason):
        move_detailed_timing(source, 0, 0, destination_target="cta", copy=True)
    assert source.extension(1).raw == original


def test_copy_before_last_native_dtd_refuses_a_sixteenth_native_slot():
    six = _cta(flags=15, tail=_DTD * 6)
    saved = _edid(six, six, _cta(flags=15, tail=_INTERLACED * 2))
    source = parse_edid(saved)
    with pytest.raises(ValueError, match="native CTA prefix"):
        move_detailed_timing(source, 0, 0, copy=True, destination_target="cta", destination_extension_index=3)
    assert source.raw == saved


def _displayid_panel_pair(*, clock_khz=148500):
    # Base RGBW is 10-bit. The independently encoded 12-bit record keeps the
    # same values, unspecified luminance, standard scan and no integrated speakers.
    assert clock_khz % 10 == 0  # Type I uses 10 kHz ticks, Type VII uses 1 kHz.
    old = _record(3, _timing(clock_khz // 10), 1)
    new = _record(0x22, _timing(clock_khz), 1)
    shared = _record(0x81, bytes.fromhex("41 04"))
    params = _record(0x21, bytes.fromhex(
        "0000 0000 8007 3804 80 3c8a54 cc8499 68420f 004554 0080 0080 0080 00 ff"
    ))
    base = bytearray(_edid(_cta())[:128])
    base[24] |= 4
    base[25:35] = SRGB_CHROMATICITY
    original = checksum_block(base) + _section((old + shared).ljust(121, b"\0"), version=0x12, product=0)
    expected = checksum_block(base) + _section((new + shared + params).ljust(121, b"\0"))
    fields = {
        "panel_features": 128, "native_pixels": [1920, 1080],
        "confirmed_native_rgbw": [code / 1024 for code in (655, 338, 307, 614, 154, 61, 320, 337)],
    }
    return original, expected, fields


def test_displayid_convert_generic_requires_native_panel_evidence_and_resets_exactly():
    original, expected, fields = _displayid_panel_pair()
    result = change(original, "extension", "to-displayid-2", 1, **fields)
    assert result == expected
    review = review_document(original, result)
    assert review["can_draft"] and review["valid_export"]
    assert not review["can_activate"]  # A new panel declaration is still subject to the device checks.
    assert not any("omits" in warning for warning in review["new_warnings"])
    edited = set_serial_number(parse_edid(result), 1357)
    assert change(edited.raw, "extension", "reset", 1, source=original.hex()) == edited.raw[:128] + original[128:]
    with pytest.raises(ValueError, match="0x21"):
        change(result, "extension", "to-displayid-1", 1)
    unrelated = set_displayid_timing(edited, 0, pixel_clock_khz=148510)
    with pytest.raises(ValueError, match="losing other DisplayID edits"):
        change(unrelated.raw, "extension", "reset", 1, source=original.hex())


@pytest.mark.parametrize(("key", "bad", "reason"), [
    ("confirmed_native_rgbw", None, "RGBW"),
    ("confirmed_native_rgbw", [0.25] * 8, "RGBW"),
    ("native_pixels", None, "native pixel"),
    ("native_pixels", [1280, 720], "native pixel"),
    ("panel_features", None, "scan orientation"),
    ("panel_features", 0x40, "scan orientation"),
])
def test_displayid_convert_never_infers_native_panel_values_from_srgb(key, bad, reason):
    original, _, fields = _displayid_panel_pair()
    if bad is None:
        del fields[key]
    else:
        fields[key] = bad
    with pytest.raises(ValueError, match=reason):
        change(original, "extension", "to-displayid-2", 1, **fields)


@pytest.mark.parametrize(("red", "valid"), [
    ((181, 75), True),  # x + y == 1 is representable.
    ((181, 76), False),
    ((0, 75), False),
    ((181, 0), False),
    ((77, 153), False),  # Duplicates the green primary.
])
def test_displayid_convert_checks_the_confirmed_base_rgbw_points(red, valid):
    original, _, fields = _displayid_panel_pair()
    base = bytearray(original[:128])
    base[24] &= ~4  # Use the panel's stated coordinates without an sRGB claim.
    base[25:35] = b"\0\0" + bytes((*red, 77, 153, 38, 15, 80, 84))
    source = checksum_block(base) + original[128:]
    # The low two bits of every coordinate are zero. Confirm exactly what the file says.
    coords = [v / 256 for v in base[27:35]]
    fields["confirmed_native_rgbw"] = coords
    if valid:
        result = change(source, "extension", "to-displayid-2", 1, **fields)
        assert parse_edid(result).displayid.display_params.chromaticity == tuple(coords)
    else:
        with pytest.raises(ValueError, match="complete set of valid base EDID RGBW"):
            change(source, "extension", "to-displayid-2", 1, **fields)


def test_displayid_convert_requires_one_full_section_of_the_source_version():
    original, modern, _ = _displayid_panel_pair()
    for group, block in (("extension", 0), ("records", 1)):
        with pytest.raises(ValueError, match="Conversion must target one extension"):
            change(original, group, "to-displayid-2", block)
    compact = _section(_record(3, _timing(14850)), version=0x12, product=1)
    for source in (_edid(compact), modern):
        with pytest.raises(ValueError, match="full DisplayID .* opposite version"):
            change(source, "extension", "to-displayid-2", 1)


def test_displayid_convert_refuses_unreadable_nested_cta_and_bad_section_checksum():
    # The collection is correctly framed, but the HDMI Audio record omits its stream header.
    records = _record(3, _timing(14850)) + _record(0x81, bytes.fromhex("e1 12"))
    section = _section(records.ljust(121, b"\0"), version=0x12, product=1)
    source = _edid(section)
    assert parse_edid(source).displayid.nested_cta_records[0].error == "HDMI Audio header too short"
    with pytest.raises(ValueError, match="Repair unreadable DisplayID or embedded CTA"):
        change(source, "extension", "to-displayid-2", 1)

    # Recomputing only the outer EDID checksum cannot legitimize a damaged inner section.
    original, _, fields = _displayid_panel_pair()
    damaged = bytearray(original[128:])
    damaged[-2] ^= 1
    with pytest.raises(ValueError, match="DisplayID block checksum invalid"):
        change(original[:128] + checksum_block(damaged), "extension", "to-displayid-2", 1, **fields)


def test_displayid_convert_rejects_generic_panel_inputs_for_test_equipment():
    original, _, fields = _displayid_panel_pair()
    equipment = set_displayid_product_type(parse_edid(original), 1)
    with pytest.raises(ValueError, match="test equipment cannot use generic display parameters"):
        change(equipment.raw, "extension", "to-displayid-2", 1, **fields)


def test_displayid_convert_preserves_every_timing_slot_and_nested_cta_selection():
    mapping = _block(bytes.fromhex("f0 02 70"))
    cta = _cta("41 04")
    embedded = _record(0x81, bytes.fromhex("41 10"))
    # The second timing has different sync polarity, clock and preference.
    def section(version, tag, step):
        second = bytearray(_timing(148510 // step))
        second[3] &= 127
        second[9] &= 127
        items = _record(tag, _timing(148500 // step) + second, 1) + embedded + _record(tag, _timing(148520 // step))
        return _section(items.ljust(121, b"\0"), version=version, product=1)

    legacy = _edid(mapping, cta, section(0x12, 3, 10))
    modern = _edid(mapping, cta, section(0x20, 0x22, 1))
    result, origins, reset = edit_with_origins(legacy, [{
        "type": "edit_list", "params": {"action": "to-displayid-2", "group": "extension", "block": 3},
    }])
    assert result.raw == modern and origins == (None, 2, 3) and not reset
    restored = edit_list(result.with_cta_collection(3, 1), "extension", "to-displayid-1", block=3)
    assert restored.raw == legacy
    assert (restored.displayid_index, restored.cta_collection_index) == (3, 1)


@pytest.mark.parametrize(("version", "record", "reason"), [
    # 2.x -> 1.x Product IDs and unmapped/invalid records cannot be converted.
    (0x20, _record(0x20, bytes.fromhex("01 23 45") + bytes(9)) + _record(0x22, _timing(148500)), "tag 0x20"),
    (0x12, _record(3, _timing(1 << 24)), "pixel_clock_khz"),
    (0x12, _record(3, _timing(14850)[:3] + b"\x04" + _timing(14850)[4:]), "explicitly preferred"),
    (0x12, _record(3, _timing(14850)[:3] + b"\x94" + _timing(14850)[4:]), "progressive"),
    (0x12, _record(3, _timing(14850)[:3] + b"\xa4" + _timing(14850)[4:]), "stereo"),
    (0x12, _record(3, _timing(14850)) + _record(0x81, b"\x41\x10", 1), "0x81"),
    (0x12, _record(3, _timing(14850)) + _record(1, bytes(12)), "RGBW"),
    (0x12, _record(3, _timing(14850)) + _record(0x6D, b"opaque"), "0x6D"),
    (0x20, _record(0x22, _timing(148501)), "multiple of 10"),
    (0x20, _record(0x22, _timing(148500), 2), "flags 0x02"),
    (0x20, _record(0x22, _timing(148500), 9), "flags 0x09"),
    (0x20, _record(0x22, _timing(148500) + b"\x33", 0x11), "flags 0x11"),
])
def test_displayid_convert_refuses_unrepresentable_records(version, record, reason):
    product = 3 if reason == "RGBW" else 1
    original = _edid(_section(record.ljust(121, b"\0"), version=version, product=product))
    action = "to-displayid-1" if version == 0x20 else "to-displayid-2"
    with pytest.raises(ValueError, match=reason):
        change(original, "extension", action, 1)


@pytest.mark.parametrize("active,blank", [("h_active", 280), ("v_active", 45)])
def test_displayid_conversion_checks_drm_totals_after_the_preferred_timing(active, blank):
    # Each count fits DisplayID separately, but DRM stores the sum in 16 bits.
    record = _record(3, _timing(14850) + _timing(14851))
    source = parse_edid(_edid(_section(record.ljust(121, b"\0"), version=0x12, product=1)))

    def with_total(total):
        return set_displayid_timing(source, 1, preferred=False, **{active: total - blank}).raw

    limit = with_total(65535)
    converted = change(limit, "extension", "to-displayid-2", 1)
    assert change(converted, "extension", "to-displayid-1", 1) == limit
    with pytest.raises(ValueError, match="timing totals exceed the Linux DRM limit"):
        change(with_total(65536), "extension", "to-displayid-2", 1)


def test_displayid_convert_refuses_ambiguous_chains_roles_and_insufficient_space():
    original, expected, fields = _displayid_panel_pair()
    for sibling in (original[128:], expected[128:]):
        with pytest.raises(ValueError, match="one DisplayID"):
            change(_edid(original[128:], sibling), "extension", "to-displayid-2", 1, **fields)
    valid = _record(3, _timing(14850))
    repeater = _section(valid.ljust(121, b"\0"), version=0x12, product=5)
    with pytest.raises(ValueError, match="product type"):
        change(_edid(repeater), "extension", "to-displayid-2", 1, **fields)
    for role in (2, 3, 4, 6):
        other = _section(valid.ljust(121, b"\0"), version=0x12, product=role)
        converted = change(original[:128] + other, "extension", "to-displayid-2", 1, **fields)
        assert parse_edid(converted).displayid.version_major == 2
    full = _section(_record(3, _timing(14850) * 5).ljust(121, b"\0"), version=0x12, product=0)
    with pytest.raises(ValueError, match="enough space"):
        change(original[:128] + full, "extension", "to-displayid-2", 1, **fields)
    with pytest.raises(ValueError, match="Panel inputs require"):
        change(original, "extension", "clear", 1, **fields)


def test_convert_moved_block_keeps_map_origins_and_six_exact_timing_slots():
    rows = (_INTERLACED, _DTD, _INTERLACED, _DTD, _DTD, _INTERLACED)
    timings = _cta(flags=0xF1, tail=b"".join(rows))
    # The sibling's DTD is second in the source and eighth after the move.
    sibling = _cta("e2 0d 82", flags=0xF1, tail=_DTD)
    moved_sibling = _cta("e2 0d 88", flags=0xF1, tail=_DTD)
    original_map = _block(bytes.fromhex("f0 02 02"))
    changed_map = _block(bytes.fromhex("f0 10 02"))
    source = _edid(original_map, sibling, timings)
    converted, origins, reset = edit_with_origins(source, [
        {"type": "move_extension", "params": {"index": 3, "destination": 2}},
        {"type": "edit_list", "params": {"group": "extension", "action": "to-vtb", "block": 2}},
    ])
    assert origins == (None, 3, 2) and not reset
    assert converted.raw == _edid(changed_map, _timing_vtb(*rows), sibling)
    first = converted.extension(2).decoded.detailed_timings[0]
    assert (first.interlaced, first.v_active, first.frame_v_total, first.refresh_rate) == (True, 540, 1125, 60)
    moved = _edid(original_map, timings, moved_sibling)
    assert change(converted.raw, "extension", "to-cta", 2) == moved
    assert change(moved, "extension", "reset", 2, source=converted.raw.hex()) == converted.raw
    assert change(converted.raw, "extension", "reset", 2, source=moved.hex()) == moved
    assert change(converted.raw, "extension", "reset", 2, source=source.hex(), source_block=3) == moved


def test_convert_reindexes_surviving_physical_and_embedded_links_even_for_duplicate_timings():
    # All three DTDs are identical. The references select the third copy,
    # which becomes the second when the first CTA stops contributing slots.
    source = _edid(_cta(tail=_DTD), _cta("e3 0d 81 83", tail=_DTD), _nested("e2 08 83"))
    expected = _edid(_timing_vtb(_DTD), _cta("e3 0d 81 82", tail=_DTD), _nested("e2 08 82"))
    assert change(source, "extension", "to-vtb", 1) == expected
    assert change(expected, "extension", "to-cta", 1) == source
    assert change(expected, "extension", "reset", 1, source=source.hex()) == source


@pytest.mark.parametrize("carrier", [_cta, _nested])
@pytest.mark.parametrize("link", ["e3 0d 81 82", "e2 08 82"])
def test_convert_refuses_to_redirect_a_link_to_the_identical_base_copy(carrier, link):
    source = _edid(_cta(tail=_DTD), carrier(link))
    doc = parse_edid(source)
    with pytest.raises(ValueError, match="referenced detailed timing"):
        edit_list(doc, "extension", "to-vtb", block=1)
    assert doc.raw == source


def test_convert_refuses_to_push_a_preference_past_the_last_addressable_dtd():
    six = _cta(tail=_DTD * 6)
    source = _edid(_timing_vtb(_INTERLACED), six, six, _cta("e2 0d 90", tail=_DTD * 3))
    with pytest.raises(ValueError, match="position 16"):
        change(source, "extension", "to-cta", 1)


@pytest.mark.parametrize("action", ["to-cta", "to-vtb"])
def test_convert_cannot_change_which_detailed_timings_are_native(action):
    first = _timing_vtb(_INTERLACED) if action == "to-cta" else _cta(flags=2, tail=_INTERLACED)
    source = _edid(first, _cta(flags=2, tail=_DTD))
    with pytest.raises(ValueError, match="native"):
        change(source, "extension", action, 1)


@pytest.mark.parametrize("siblings, flags", [((), 0), ((_nested("23 09 07 07"),), 0x40)])
def test_convert_first_cta_declares_basic_audio_only_when_needed(siblings, flags):
    source = _edid(_timing_vtb(_INTERLACED), *siblings)
    assert change(source, "extension", "to-cta", 1) == _edid(_cta(flags=flags, tail=_INTERLACED), *siblings)


@pytest.mark.parametrize("action, blocks", [
    ("to-vtb", (_cta(flags=0x80, tail=_DTD),)),
    ("to-vtb", (_cta(flags=0x80, tail=_DTD), _cta())),
    ("to-cta", (_timing_vtb(_DTD), _cta(flags=0x40), _cta())),
])
def test_convert_refuses_to_discard_or_guess_shared_cta_flags(action, blocks):
    with pytest.raises(ValueError, match="shared CTA header"):
        change(_edid(*blocks), "extension", action, 1)


@pytest.mark.parametrize("action, block, reason", [
    ("to-vtb", _cta("41 04", tail=_DTD), "CTA data blocks"),
    ("to-vtb", _cta(tail=_DTD + _TEXT), "non-timing descriptors"),
    ("to-vtb", _block(bytes.fromhex("02 02 04 00") + _DTD), "revision 3 CTA"),
    ("to-cta", _block(bytes.fromhex("10 01 01 01 00") + _DTD + bytes.fromhex("1b 24 3f")), "CVT or standard"),
    ("to-cta", _block(bytes.fromhex("10 01 01 00 01") + _DTD + bytes.fromhex("81 c0")), "CVT or standard"),
    ("to-cta", _nested("41 10"), "version 1 VTB"),
])
def test_convert_rejects_other_formats_or_data_that_would_be_lost(action, block, reason):
    doc = parse_edid(_edid(block))
    if block[0] == 0x10 and block[4]:
        doc = set_standard_timings(doc, [(1280, "16:9", hz) for hz in range(60, 68)])
    with pytest.raises(ValueError, match=reason):
        edit_list(doc, "extension", action, block=1)


@pytest.mark.parametrize("action, block", [("to-vtb", _cta(tail=_DTD)), ("to-cta", _timing_vtb(_DTD))])
def test_convert_requires_a_single_extension_and_a_compatible_base(action, block):
    with pytest.raises(ValueError, match=r"requires EDID 1\.3"):
        change(_edid(block, rev=2), "extension", action, 1)
    doc = parse_edid(_edid(block))
    for group, index in (("extension", 0), ("records", 1)):
        with pytest.raises(ValueError, match="one extension"):
            edit_list(doc, group, action, block=index)
    for unsupported in ({"source": doc.raw}, {"source_block": 1}, {"index": 0}):
        with pytest.raises(ValueError):
            edit_list(doc, "extension", action, block=1, **unsupported)


@pytest.mark.parametrize("carrier", [_cta, _nested])
def test_convert_tv_list_preserves_native_bytes_extended_codes_and_vic_links(carrier):
    # 90 and C0 mark native VICs 16 and 64. C1 and DB are VICs 193 and 219.
    other = _cta("e2 0e 61 e3 0d 10 db e2 08 40")
    original = _edid(other, carrier("41 04 44 90 c0 c1 db"))
    expected = _edid(other, carrier("41 04 e5 0e 90 c0 c1 db"))
    options = {"collection_index": 0} if carrier is _nested else {}
    params = {"group": "video", "action": "to-y420", "block": 2, "index": 1, **options}
    result, origins, _ = edit_with_origins(original, [{"type": "edit_list", "params": params}])
    assert result.raw == expected and origins == (1, 2)
    assert review_document(original, expected)["can_draft"]
    assert change(expected, "video", "to-video", 2, index=1, **options) == original


def test_convert_tv_list_relinks_a_sibling_map_and_hdmi_3d_by_position():
    # Both links target VIC 97 in the next collection. Its old index is 2.
    hdmi = "6b 03 0c 00 10 00 00 44 20 80 01 "
    original = _edid(_cta("42 04 10 " + hdmi + "20", flags=1, tail=_DTD), _nested("41 61 e2 0f 04"))
    expected = _edid(_cta("e3 0e 04 10 " + hdmi + "00", flags=1, tail=_DTD), _nested("41 61 e2 0f 01"))
    assert change(original, "video", "to-y420", 1, index=0) == expected
    assert change(expected, "video", "to-video", 1, index=0) == original


def test_convert_tv_list_accepts_exactly_thirty_codes_and_keeps_sibling_selection():
    values = bytes(range(1, 31)).hex()
    doc = parse_edid(_edid(_cta("5e " + values), _cta("41 61"))).with_extension(2)
    changed = edit_list(doc, "video", "to-y420", block=1, index=0)
    assert changed.raw == _edid(_cta("ff 0e " + values), _cta("41 61"))
    assert changed.cta_index == 2
    assert edit_list(changed, "video", "to-video", block=1, index=0).raw == doc.raw


@pytest.mark.parametrize("data, sibling, reason", [
    ("40", "", "Empty video block"),
    ("5f " + bytes(range(1, 32)).hex(), "", "1 to 30"),
    ("41 00", "", "reserved"),
    ("41 80", "", "reserved"),
    ("41 dc", "", "reserved"),
    ("42 90 10", "", "duplicate"),
    ("41 10", "41 90", "duplicate"),
    ("41 10", "e2 0e 90", "duplicate"),
    ("41 10", "e1 0f", "capability map"),
    ("41 10", "41 04 e2 0f 01", "capability map"),
    ("41 10", "6b 03 0c 00 10 00 00 44 20 80 01 00", "HDMI 3D"),
    ("41 5f", "6b 03 0c 00 10 00 00 44 20 00 20 01", "HDMI resolution"),
    ("41 10" + (" 7f" + " 01" * 31) * 3 + " 78" + " 01" * 24, "", "space"),
])
def test_convert_tv_list_refuses_loss_without_changing_the_document(data, sibling, reason):
    blocks = [_cta(data)]
    if sibling:
        blocks.append(_nested(sibling))
    original = _edid(*blocks)
    doc = parse_edid(original)
    with pytest.raises(ValueError, match=reason):
        edit_list(doc, "video", "to-y420", block=1, index=0)
    assert doc.raw == original


@pytest.mark.parametrize("link, reason", [
    ("e2 0f 02", "capability map"),
    ("6b 03 0c 00 10 00 00 44 20 80 01 10", "HDMI 3D"),
])
def test_convert_tv_list_never_redirects_a_linux_link_when_physical_and_nested_order_differ(link, reason):
    # Document order is 16, 97, 96 but Linux reads 97, 96, 16.
    original = _edid(_nested("41 10"), _cta("42 61 60 " + link))
    with pytest.raises(ValueError, match=reason):
        change(original, "video", "to-y420", 1, index=0, collection_index=0)


@pytest.mark.parametrize("group, action, extra", [
    ("video", "to-y420", {}), ("video", "to-y420", {"index": True}),
    ("video", "to-y420", {"index": 2}), ("video", "to-y420", {"index": 1}),
    ("video", "to-video", {"index": 0}), ("extension", "to-video", {"index": 1}),
    ("video", "to-video", {"index": 1, "collection_index": 0}),
    ("video", "to-video", {"index": 1, "source_block": 1}),
    ("records", "clear", {"collection_index": 0}),
])
def test_convert_tv_list_requires_an_explicit_matching_target(group, action, extra):
    original = _edid(_cta("41 10 e2 0e 61"))
    with pytest.raises(ValueError):
        edit_list(parse_edid(original), group, action, block=1, **extra)


def test_convert_tv_list_addresses_only_the_selected_embedded_collection():
    first = _record(0x81, bytes.fromhex("41 04 e2 0d 61"))
    original = _edid(_section(first, _record(0x81, bytes.fromhex("41 61"))))
    converted = _edid(_section(first, _record(0x81, bytes.fromhex("e2 0e 61"))))
    source = parse_edid(original).with_cta_collection(1, 0)
    result = edit_list(source, "video", "to-y420", block=1, index=0, collection_index=1)
    assert result.raw == converted and result.cta_collection_index == 0
    assert change(converted, "video", "to-video", 1, index=0, collection_index=1) == original
    with pytest.raises(ValueError, match="embedded CTA"):
        edit_list(source, "video", "to-y420", block=1, index=0)


@pytest.mark.parametrize("wire, reason", [
    ("41 10 e1 0f e2 0e 61", "exactly"),
    ("41 10 41 90 e2 0e 10", "duplicate"),
    ("41 10 41 04 e2 0e 80", "reserved"),
])
def test_convert_tv_list_refuses_irreversible_promotion_to_regular_video(wire, reason):
    original = _edid(_cta(wire))
    with pytest.raises(ValueError, match=reason):
        change(original, "video", "to-video", 1, index=2)


@pytest.mark.parametrize("restricted", [False, True])
def test_convert_tv_list_does_not_prove_display_support_for_the_new_encoding(restricted):
    from tests.test_transport_aliases import _source

    original = _source("base", restricted=restricted).raw
    action = "to-video" if restricted else "to-y420"
    changed = change(original, "video", action, 1, index=0)
    review = review_document(original, changed)
    assert review["can_draft"] and review["valid_export"]
    assert not review["can_activate"] and "4:2:0" in review["activation_errors"][0]
