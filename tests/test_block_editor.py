"""End-to-end extension, physical selection and linked-structure checks."""
import subprocess
import sys

import pytest

from edid_wizard import modifier as edit
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.layout import (
    checksum_block,
    cta_descriptors,
    cta_records,
    displayid_records,
    encode_cta,
    encode_displayid,
    pack_cta,
    pack_displayid,
)
from edid_wizard.parser import parse_edid


def document(*extensions, revision=4):
    base = bytearray(128)
    base[:8] = bytes.fromhex("00 FF FF FF FF FF FF 00")
    base[8:10] = bytes.fromhex("1e 6d")
    base[18:20] = bytes([1, revision])
    base[38:54] = b"\1\1" * 8
    base[126] = len(extensions)
    return parse_edid(checksum_block(base) + b"".join(extensions))


def test_import_order():
    subprocess.run(
        [sys.executable, "-B", "-c", "from edid_wizard._invariants import validate_complete_edid"], check=True
    )


def test_repeat_and_rejected_target(lg_g4):
    original = lg_g4.cta.raw
    invalid = checksum_block(original[:2] + b"\1" + original[3:])
    d = document(invalid, original, original)
    assert d.cta_index == 2
    assert d.extensions[0].error
    assert "Extension 1" in d.parse_warnings[0]
    q = edit.set_allm(d.with_extension(3), False)
    assert q.cta_index == 3
    assert q.raw[:384] == d.raw[:384]
    assert [i for i, (a, b) in enumerate(zip(d.raw, q.raw, strict=True)) if a != b] == [464, 511]
    with pytest.raises(ValueError, match="Extension 1"):
        validate_complete_edid(q.raw)
    with pytest.raises(ValueError, match="Extension 1"):
        d.with_extension(1)
    assert edit.remove_extension(q, 1).raw[128:] == q.raw[256:]


def test_eeodb_add_reorder_and_delete():
    d = edit.add_extension(document(), "cta")
    d = edit.add_extension(d, "vtb")
    d = edit.set_extension_override(d, True)
    assert (d.base.extension_count, d.effective_extension_count) == (1, 2)
    d = edit.add_extension(d, "displayid-1")
    assert d.raw[132:135] == b"\xe2\x78\x03"
    assert (d.base.extension_count, d.effective_extension_count) == (1, 3)
    with pytest.raises(ValueError, match="first"):
        edit.move_extension(d, 1, 3)
    d = edit.move_extension(d, 3, 2)
    assert [e.tag for e in d.extensions] == [2, 0x70, 0x10]
    d = edit.remove_extension(d, 2)
    assert d.raw[134] == 2
    d = edit.set_extension_override(d, False)
    assert (d.base.extension_count, d.effective_extension_count) == (2, 2)
    assert d.raw[132:134] != b"\xe2\x78"
    validate_complete_edid(d.raw)


def test_block_map_13():
    d = edit.add_extension(document(revision=3), "cta")
    assert d.base.extension_count == 1
    d = edit.add_extension(d, "displayid-2")
    assert d.base.extension_count == 3
    assert d.extension(1).raw[:4] == b"\xf0\2\x70\0"
    assert d.effective_extension_count == 3
    d = edit.move_extension(d, 3, 2)
    assert d.extension(1).raw[:4] == b"\xf0\x70\2\0"
    assert edit.remove_extension(d, 2).base.extension_count == 1
    with pytest.raises(ValueError, match="maps"):
        edit.remove_extension(d, 1)
    broken = bytearray(d.extension(1).raw)
    broken[1] = 2
    with pytest.raises(ValueError, match="Block map"):
        validate_complete_edid(d.raw[:128] + checksum_block(broken) + d.raw[256:])


def test_displayid_sections():
    d = edit.add_extension(document(), "displayid-2")
    d = edit.add_extension(d, "displayid-2")
    assert d.extension(1).raw[:5] == bytes.fromhex("70 20 79 02 00")
    assert d.extension(2).raw[:5] == bytes.fromhex("70 20 79 00 00")
    mixed = edit.add_extension(d, "displayid-1")
    assert mixed.extension(1).raw[:5] == bytes.fromhex("70 12 79 00 00")
    assert mixed.raw[256:] == d.raw[128:]
    assert edit.remove_extension(mixed, 1).raw == d.raw
    d = edit.edit_record(d, 2, "add", wire=encode_displayid(0x7E, 0, b"ABC\x00\x01"))
    assert displayid_records(d.extension(2).raw)[0].payload == b"ABC\0\1"
    d = edit.remove_extension(d, 1)
    assert d.displayid.raw[3:5] == b"\2\0"
    validate_complete_edid(d.raw)


def test_shared_header_and_capacity():
    d = edit.add_extension(document(), "cta")
    d = edit.add_extension(d, "cta")
    d = edit.edit_record(d, 2, "add", wire=encode_cta(1, b"\x09\x07\x07"))
    assert d.extension(1).raw[3] == d.extension(2).raw[3] == 64
    with pytest.raises(ValueError, match="audio"):
        edit.set_cta_header(d, basic_audio=False)
    d = edit.set_cta_header(d, ycbcr444=True)
    assert d.extension(1).raw[3] == d.extension(2).raw[3] == 96
    for _ in range(3):
        d = edit.edit_record(d, 2, "add", wire=encode_cta(3, bytes(range(31))))
    with pytest.raises(ValueError, match="space"):
        edit.edit_record(d, 2, "copy", position=1)
    assert len(cta_records(d.extension(2).raw)) == 4
    validate_complete_edid(d.raw)


def test_does_not_steal_a_descriptor_slot():
    d = edit.add_extension(document(), "cta")
    desc = bytes.fromhex("000000fc00") + b"Name\n".ljust(13, b" ")
    block = pack_cta(d.cta.raw, [], [desc])
    assert cta_descriptors(block) == (desc,)
    r = encode_cta(3, bytes(range(31)))
    with pytest.raises(ValueError, match="space"):
        pack_cta(block, [r, r, r, encode_cta(3, bytes(9))])
    assert cta_descriptors(pack_cta(block, [r, r, r])) == (desc,)
    with pytest.raises(ValueError, match="31"):
        encode_cta(2, bytes(32))


def test_nested_integrity_rejects_structural_errors():
    d = edit.add_extension(document(), "displayid-1")
    bad = bytearray(pack_displayid(d.displayid.raw, [encode_displayid(0x81, 0, b"\x41\x61")]))
    bad[8] = 0x42
    bad[126] = (bad[126] - 1) & 255
    with pytest.raises(ValueError, match="crosses"):
        validate_complete_edid(d.base.raw + checksum_block(bad))
    bad[126] ^= 1
    with pytest.raises(ValueError, match="checksum"):
        validate_complete_edid(d.base.raw + checksum_block(bad))


def test_no_half_header_written():
    d = edit.add_extension(document(), "cta")
    for raw in (b"\xE0", b"\x42\x61", b"\x40", b"\x00"):
        with pytest.raises(ValueError):
            edit.edit_record(d, 1, "add", wire=raw)
    validate_complete_edid(d.raw)


def test_keep_dtd_references_across_identical_sections(lg_g4):
    # A priority list in another CTA refers to the second of two equal DTDs.
    dtd = lg_g4.base.raw[54:72]
    empty = edit.add_extension(document(), "cta").cta.raw
    timing_block = pack_cta(empty, [], [dtd], flags=1)
    preferred = pack_cta(empty, [encode_cta(7, bytes([13, 130]))], flags=1)
    d = document(timing_block, timing_block, preferred)
    d = edit.move_extension(d, 2, 1)
    assert cta_records(d.extension(3).raw)[0].payload == bytes([13, 129])
    d = edit.add_extension(d, "cta", copy_from=1, before=1)
    assert cta_records(d.extension(4).raw)[0].payload == bytes([13, 130])
    assert all(e.raw[3] == 2 for e in d.extensions)
    d = edit.remove_extension(d, 2)
    assert not cta_records(d.extension(3).raw)
    assert all(e.raw[3] == 1 for e in d.extensions)
    validate_complete_edid(d.raw)


def _cta(*rows):
    return pack_cta(edit.add_extension(document(), "cta").cta.raw, list(rows))


def _collections(*groups):
    blank = edit.add_extension(document(), "displayid-2").displayid.raw
    return pack_displayid(blank, [encode_displayid(0x81, 0, group) for group in groups])


def _nested(*rows):
    return _collections(b"".join(rows))


def test_maps_cross_section_order_and_copy():
    first = _cta(encode_cta(2, bytes([16, 97])))
    second = _cta(encode_cta(2, bytes([16, 97])))
    last = _cta(encode_cta(7, bytes([15, 6])))
    d = document(first, second, last)
    swapped = edit.move_extension(d, 2, 1)
    assert cta_records(swapped.extension(3).raw)[0].payload == bytes([15, 9])
    assert edit.move_extension(swapped, 1, 2).raw == d.raw
    copied = edit.add_extension(d, copy_from=1, before=1)
    assert cta_records(copied.extension(4).raw)[0].payload == bytes([15, 24])
    assert edit.remove_extension(copied, 1).raw == d.raw


def test_nested_cta_positions_and_removed_preference():
    first = _cta(encode_cta(2, bytes([4])))
    embedded = _nested(encode_cta(2, bytes([16, 97])))
    links = _cta(encode_cta(7, bytes([15, 5])), encode_cta(7, bytes([13, 16, 4, 97])))
    d = document(first, embedded, links)
    moved = edit.move_extension(d, 2, 1)
    assert cta_records(moved.extension(3).raw)[0].payload == bytes([15, 6])
    assert edit.move_extension(moved, 1, 2).raw == d.raw
    cut = edit.remove_extension(d, 2)
    assert [r.payload for r in cta_records(cut.extension(2).raw)] == [bytes([15, 1]), bytes([13, 4])]
    validate_complete_edid(cut.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_raw_video_replacement_preserves_related_maps(nested):
    first = (_nested if nested else _cta)(encode_cta(2, bytes([16, 97, 16])))
    links = _cta(encode_cta(7, bytes([15, 5])), encode_cta(7, bytes([13, 16, 97])))
    d = document(first, links)

    def replace(codes):
        row = encode_cta(2, bytes(codes))
        if nested:
            row = encode_displayid(0x81, 0, encode_cta(7, bytes([5, 0, 0])) + row)
        result = edit.edit_record(d, 1, "replace", position=0, wire=row)
        validate_complete_edid(result.raw)
        return [r.payload for r in cta_records(result.extension(2).raw)]

    assert replace([144, 97, 16]) == [bytes([15, 5]), bytes([13, 16, 97])]
    assert replace([97, 16, 144]) == [bytes([15, 6]), bytes([13, 16, 97])]
    assert replace([97, 4]) == [bytes([13, 97])]


def test_block_map_toggle_has_no_effect_on_link_order():
    d = document(_cta(encode_cta(2, bytes([16]))), _cta(encode_cta(7, bytes([15, 1]))))
    mapped = edit.set_block_map(d, True)
    assert mapped.raw[128:132] == bytes([240, 2, 2, 0])
    assert mapped.raw[256:] == d.raw[128:]
    assert edit.set_block_map(mapped, False).raw == d.raw
    with pytest.raises(ValueError, match="requires a block map"):
        edit.set_block_map(document(mapped.extension(1).raw, *[e.raw for e in d.extensions], revision=3), False)


def test_nested_decoded_video_has_global_420_indices():
    d = document(_cta(encode_cta(2, bytes([4]))), _nested(
        encode_cta(2, bytes([16, 97])), encode_cta(7, bytes([15, 5]))))
    first, mapped = d.displayid.nested_cta_records
    assert first.offset == 8 and first.error is None
    assert [(v.vic, v.svd_index, v.y420_capable) for v in first.decoded] == [(16, 1, False), (97, 2, True)]
    assert mapped.decoded.svd_indices == [0, 2]
    assert d.cta.video_data_block[0].y420_capable


def test_nested_vendor_errors_cannot_be_hidden_in_displayid():
    from edid_wizard.validation import validate_draft

    d = document(_nested(encode_cta(3, bytes.fromhex("1a 00 00 03 01 28 90 00"))))
    assert "AMD VSDB" in d.displayid.nested_cta_records[0].error
    with pytest.raises(ValueError, match="byte 8: AMD VSDB"):
        validate_draft(d.raw)


def test_target_specific_nested_collection_and_preserve_links():
    from edid_wizard.editor import edit_document

    raw = edit.add_extension(document(), "displayid-2").displayid.raw
    initial = encode_displayid(0x81, 0, encode_cta(2, bytes([16])))
    second = encode_displayid(0x81, 0, encode_cta(2, bytes([4, 97])))
    embedded = pack_displayid(raw, [initial, second])
    plain = _cta(encode_cta(2, bytes([19])), encode_cta(7, bytes([15, 9])))
    d = document(plain, embedded)
    ops = [
        {"type": "move_video_mode", "extension": 2, "collection": 1, "params": {"index": 0, "new_index": 1}},
        {"type": "set_video_mode", "extension": 2, "collection": 1, "params": {"index": 1, "native": True}},
        {"type": "set_hdr_static", "extension": 2, "collection": 1, "params": {"eotf_pq": True}},
    ]
    out = edit_document(d.raw, ops)
    validate_complete_edid(out.raw)
    assert cta_records(out.cta.raw)[1].payload == bytes([15, 5])
    assert displayid_records(out.displayid.raw)[0].wire == initial
    a, b, c = out.displayid.nested_cta_records
    assert a.payload == bytes([16]) and b.payload == bytes([97, 132])
    assert c.decoded.eotf_pq and c.record_index == 1
    assert b.decoded[0].y420_capable
    assert not b.decoded[1].y420_capable
    assert not out.cta.hdr_static
    with pytest.raises(ValueError, match="collection"):
        edit_document(d.raw, [dict(ops[0], collection=True)])
    with pytest.raises(ValueError, match="collection"):
        edit_document(d.raw, [dict(ops[0], collection=2)])
    with pytest.raises(ValueError, match="DisplayID"):
        edit_document(d.raw, [dict(ops[0], extension=1)])


def test_nested_audio_and_hdmi_headers():
    from edid_wizard.editor import edit_document
    from edid_wizard.validation import validated_document

    d = document(_cta(), _nested(encode_cta(2, bytes([16]))))
    ops = [
        {"type": "add_hdmi_support", "params": {"address": "1.0.0.0"}},
        {"type": "add_hdmi_forum"},
        {"type": "add_audio_format", "params": {
            "format_code": 1, "channels": 2, "sample_rates_khz": [32, 44.1, 48], "bit_depths": [16],
        }},
    ]
    result = edit_document(d.raw, [dict(op, extension=2, collection=0) for op in ops])
    validated_document(result.raw)
    assert result.cta.basic_audio and not result.cta.audio_data_block
    assert [r.tag for r in result.displayid.nested_cta_records] == [2, 3, 3, 1]
    assert result.displayid.nested_cta_records[-1].decoded[0].bit_depths == [16]
    assert result.displayid.nested_cta_records[1].decoded.source_physical_address == "1.0.0.0"


def test_remove_final_embedded_item_does_not_leave_a_placeholder():
    d = document(_nested(encode_cta(2, bytes([4]))))
    result = edit.remove_video_mode(d.with_cta_collection(1, 0), 4)
    validate_complete_edid(result.raw)
    assert result.displayid.nested_cta_records == []
    assert displayid_records(result.displayid.raw) == ()


def test_nested_raw_edits_preserve_distinct_repeated_positions():
    same = encode_cta(2, bytes([16, 97]))
    links = _cta(encode_cta(7, bytes([15, 6])))
    d = document(_nested(same, same), links)
    args = {"index": 1, "collection_index": 0, "position": 0}
    moved = edit.edit_record(d, action="move", destination=1, **args)
    assert cta_records(moved.extension(2).raw)[0].payload == bytes([15, 9])
    assert edit.edit_record(moved, action="move", destination=1, **args).raw == d.raw
    copy = edit.edit_record(d, action="copy", destination=0, **args)
    assert cta_records(copy.extension(2).raw)[0].payload == bytes([15, 24])
    assert edit.edit_record(copy, action="remove", **args).raw == d.raw
    replaced = edit.edit_record(d, action="replace", wire=encode_cta(2, bytes([97, 16])), **args)
    assert cta_records(replaced.extension(2).raw)[0].payload == bytes([15, 5])
    with pytest.raises(ValueError):
        edit.edit_record(d, action="add", wire=same + same, **args)
    with pytest.raises(ValueError):
        edit.edit_record(d, 2, "add", wire=same, collection_index=0)


def test_nested_raw_edits_update_audio_flags_and_remove_empty_collections():
    d = document(_nested(encode_cta(2, bytes([16]))), _cta())
    sound = encode_cta(1, bytes([9, 7, 1]))
    inserted = edit.edit_record(d, 1, "add", wire=sound, collection_index=0)
    assert inserted.cta.basic_audio and inserted.displayid.nested_cta_records[-1].tag == 1
    removed = edit.edit_record(inserted, 1, "remove", position=1, collection_index=0)
    last = edit.edit_record(removed, 1, "remove", position=0, collection_index=0)
    assert displayid_records(last.extension(1).raw) == ()


@pytest.mark.parametrize("location", ["physical", "same", "sibling"])
def test_direct_nested_edits_keep_selection_when_capability_maps_change(location):
    video, bitmap = bytes.fromhex("42 10 04"), bytes.fromhex("e2 0f 04")
    outer, groups = [bytes.fromhex("42 5f 61")], [video]
    if location == "physical":
        outer.append(bitmap)
    elif location == "same":
        groups[0] += bitmap
    else:
        groups.append(bitmap)
    doc = document(_cta(*outer), _collections(*groups)).with_cta_collection(2, 0)
    moved = edit.move_video_mode(doc, 0, 1)
    result = edit.set_video_mode(moved, 0, vic=31)
    assert result.cta is None and result.cta_index is None and result.cta_collection_index == 0
    assert cta_records(result.extension(1).raw)[0].wire == bytes.fromhex("42 5f 61")
    assert displayid_records(result.extension(2).raw)[0].payload.startswith(bytes.fromhex("42 1f 10"))
    assert bytes.fromhex("e2 0f 08") in result.raw


def test_nested_selection_tracks_removed_sibling_and_clears_on_last_item():
    groups = _collections(bytes.fromhex("e2 0f 04"), bytes.fromhex("42 10 04"), bytes.fromhex("41 20"))
    doc = document(_cta(bytes.fromhex("42 5f 61")), groups).with_cta_collection(2, 1)
    shifted = edit.remove_video_mode(doc, 16)
    assert shifted.cta_collection_index == 0 and shifted.displayid_index == 2
    empty = edit.remove_video_mode(shifted, 4)
    assert empty.displayid_index == 2 and empty.cta_collection_index is None
    assert empty.cta is None and empty.cta_index is None
    with pytest.raises(ValueError, match="No CTA"):
        edit.set_video_mode(edit.set_model_code(empty, 42), 0, vic=31)


def test_duplicate_collections_follow_record_origins_and_displayid_field_edits():
    same = bytes.fromhex("41 10")
    doc = document(_cta(same), _collections(same, same)).with_cta_collection(2, 0)
    moved = edit.edit_record(doc, 2, "move", position=0, destination=1)
    assert moved.raw == doc.raw and moved.cta_collection_index == 1
    shifted = edit.set_displayid_product_identity(
        moved, create=True, manufacturer="AA-BB-CC", product_code=1, model_year=2025,
    )
    assert shifted.cta_collection_index == 2
    removed = edit.edit_record(shifted, 2, "remove", position=2)
    assert removed.cta_collection_index is None and removed.cta is None


def test_raw_nested_edit_preserves_other_cta_and_displayid_selections():
    video = bytes.fromhex("41 10")
    doc = edit.add_extension(document(_cta(video), _cta(video), _nested(video)), "displayid-2")
    selected = doc.with_extension(2).with_extension(4)
    result = edit.edit_record(selected, 3, "replace", position=0, collection_index=0, wire=bytes.fromhex("41 04"))
    assert (result.cta_index, result.displayid_index, result.cta_collection_index) == (2, 4, None)
    revised = edit.set_video_mode(result, 0, vic=31)
    assert revised.extension(1).raw == doc.extension(1).raw
    assert cta_records(revised.extension(2).raw)[0].wire == bytes.fromhex("41 1f")


def test_selected_extensions_follow_moves_and_maps_but_never_jump_after_deletion():
    video = bytes.fromhex("41 10")
    doc = edit.add_extension(document(_cta(video), _cta(video), _nested(video)), "displayid-2")
    selected = doc.with_extension(2).with_extension(4)
    mapped = edit.set_block_map(selected, True)
    assert (mapped.cta_index, mapped.displayid_index) == (3, 5)
    moved = edit.move_extension(mapped, 2, 5)
    assert (moved.cta_index, moved.displayid_index) == (2, 4)
    removed = edit.remove_extension(moved, 2)
    assert removed.cta is None and removed.cta_index is None and removed.displayid_index == 3
    removed = edit.remove_extension(removed, 3)
    assert removed.displayid is None and removed.displayid_index is None and removed.cta is None
    with pytest.raises(ValueError, match="No DisplayID"):
        edit.set_displayid_product_type(removed, 2)


def test_first_added_sections_are_selectable_and_survive_other_kinds_of_edits():
    cta = edit.add_extension(document(), "cta")
    with_video = edit.add_video_mode(cta, 16)
    display = edit.add_extension(with_video, "displayid-2")
    with_product = edit.set_displayid_product_type(display, 3)
    inserted = edit.add_extension(with_product, "vtb", before=1)
    revised = edit.set_model_code(inserted, 42)
    assert (revised.cta_index, revised.displayid_index) == (2, 3)
    assert cta_records(revised.cta.raw)[0].wire == bytes.fromhex("41 10")
    assert revised.displayid.raw[3] == 3


def test_cleaning_up_rejected_block_retains_explicit_selection():
    video = _cta(bytes.fromhex("41 10"))
    damaged = checksum_block(video[:2] + b"\1" + video[3:])
    doc = document(damaged, video, video)
    assert doc.cta_index == 2
    selected = edit.remove_extension(doc.with_extension(3), 1)
    assert selected.cta_index == 2
    edited = edit.set_video_mode(selected, 0, vic=31)
    assert edited.extension(1).raw == video


def test_nested_binding_follows_its_displayid_extension_across_map_and_override_shifts():
    video = bytes.fromhex("41 10")
    doc = edit.add_extension(document(_cta(video), _nested(video)), "displayid-2")
    selected = doc.with_cta_collection(2, 0)
    mapped = edit.set_block_map(selected, True)
    assert (mapped.displayid_index, mapped.cta_collection_index) == (3, 0)
    direct = edit.set_extension_override(mapped, True)
    assert (direct.displayid_index, direct.cta_collection_index) == (2, 0)
    moved = edit.move_extension(direct, 2, 3)
    assert (moved.displayid_index, moved.cta_collection_index) == (3, 0)
    deleted = edit.remove_extension(moved, 3)
    assert deleted.displayid is None and deleted.cta is None and deleted.cta_collection_index is None
