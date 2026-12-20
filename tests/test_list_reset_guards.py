"""Extension replacements and resets must preserve physical owners and supported layouts."""

import pytest

from edid_wizard.modifier import edit_list, edit_record, move_extension
from edid_wizard.parser import parse_edid
from tests.test_cru_interchange_parity import _DTD, _block, _edid
from tests.test_cta_records import _cta, _nested
from tests.test_displayid_records import _record, _section

_VTB = _block(b"\x10\x01")


def test_combined_standard_clear_requires_a_revision_with_additional_timings():
    raw = _edid(rev=1)
    doc = parse_edid(raw)
    with pytest.raises(ValueError, match=r"require EDID 1\.2"):
        edit_list(doc, "combined", "clear")
    assert doc.raw == raw


@pytest.mark.parametrize("revision", [1, 2])
@pytest.mark.parametrize("changed_type", [False, True])
def test_legacy_cta_reset_restores_padding_and_reindexes_a_sibling_preference(revision, changed_type):
    padded = _block(bytes([2, revision, 8, 0]) + bytes(4) + _DTD)
    saved = _edid(padded, _cta("41 10", tail=_DTD))
    first = _VTB if changed_type else _block(bytes([2, revision, 4, 0]))
    # The base and both CTAs use the same timing. The new preference belongs to the last copy.
    current = parse_edid(_edid(first, _cta("e2 0d 82", tail=_DTD)))
    restored = edit_list(current, "extension", "reset", block=1, source=saved)
    assert restored.raw == _edid(padded, _cta("e2 0d 83", tail=_DTD))


@pytest.mark.parametrize("unknown", [_block(bytes.fromhex("02 04 04")), _section(version=0x22)])
def test_replacement_refuses_unsupported_layouts_in_either_direction(unknown):
    raw = _edid(unknown)
    current = parse_edid(raw)
    with pytest.raises(ValueError, match="Choose a readable CTA, VTB or DisplayID"):
        edit_list(current, "extension", "replace-vtb", block=1)
    with pytest.raises(ValueError, match="Choose a readable CTA, VTB or DisplayID"):
        edit_list(parse_edid(_edid(_VTB)), "extension", "reset", block=1, source=raw, restore_local=True)
    assert current.raw == raw


def test_displayid_generation_change_cannot_keep_a_nonexistent_list():
    doc = parse_edid(_edid(_section(bytes(121), version=0x12, product=0)))
    with pytest.raises(ValueError, match="No DisplayID records to keep"):
        edit_list(doc, "extension", "replace-displayid-2", block=1, keep_shared=True)


def test_cleared_displayid_requires_whole_block_reset_after_changing_generation():
    original = _edid(_nested("41 10"))
    cleared = edit_list(parse_edid(original), "records", "clear", block=1)
    assert cleared.raw == _edid(_section())
    with pytest.raises(ValueError, match="No DisplayID records to keep"):
        edit_list(cleared, "extension", "replace-displayid-1", block=1, keep_shared=True)

    replaced = edit_list(cleared, "extension", "replace-displayid-1", block=1)
    assert replaced.raw == _edid(_section(bytes(121), version=0x12, product=0))
    with pytest.raises(ValueError, match="Reset the whole block"):
        edit_list(replaced, "records", "reset", block=1, source=original)
    assert edit_list(replaced, "extension", "reset", block=1, source=original, restore_local=True).raw == original


def test_replacement_and_hdmi_reset_require_an_explicit_block():
    raw = _edid(_cta("65 03 0c 00 10 00"), _VTB)
    doc = parse_edid(raw)
    with pytest.raises(ValueError, match="Replacement must target one extension"):
        edit_list(doc, "extension", "replace-vtb")
    with pytest.raises(ValueError, match="HDMI list reset requires"):
        edit_list(doc, "hdmi", "reset", source=raw)
    assert doc.raw == raw


def test_hdmi_reset_requires_the_matching_carrier_and_collection():
    hdmi = "41 5f 6b 03 0c 00 10 00 00 44 20 00 20 01"
    physical = _edid(_cta(hdmi))
    embedded = parse_edid(_edid(_nested(hdmi)))
    with pytest.raises(ValueError, match="same type and revision"):
        edit_list(embedded, "hdmi", "reset", block=1, source=physical, collection_index=0)
    with pytest.raises(ValueError, match="readable CTA or embedded CTA"):
        edit_list(embedded, "hdmi", "reset", block=1, source=embedded.raw)
    assert embedded.raw == _edid(_nested(hdmi))


@pytest.mark.parametrize(("action", "collection"), [("replace-cta", None), ("replace-displayid-2", 0)])
def test_hdmi_reset_refuses_a_changed_carrier_or_revision_after_a_move(action, collection):
    saved = _record(0x81, bytes.fromhex("41 5f 6b 03 0c 00 10 00 00 44 20 00 20 01"))
    original = _edid(_VTB, _section(saved, version=0x21))
    moved = move_extension(parse_edid(original), 2, 1)
    current = edit_list(moved, "extension", action, block=1)
    video = bytes.fromhex("41 5f")
    hdmi = bytes.fromhex("65 03 0c 00 20 00")
    if collection is None:
        current = edit_record(current, 1, "add", wire=video)
        current = edit_record(current, 1, "add", wire=hdmi)
    else:
        current = edit_record(current, 1, "add", wire=_record(0x81, video + hdmi))
        assert current.extension(1).raw[1] == 0x20

    with pytest.raises(ValueError, match="same type and revision"):
        edit_list(current, "hdmi", "reset", block=1, source=original, source_block=2, collection_index=collection)
    restored = edit_list(current, "extension", "reset", block=1, source=original, source_block=2, restore_local=True)
    assert restored.raw == moved.raw


@pytest.mark.parametrize("link", ["e2 0d fe", "e2 08 a6"], ids=["type-viii", "video-format"])
def test_reordering_refuses_an_embedded_reference_without_its_first_record(link):
    raw = _edid(_cta("41 10"), _VTB, _nested(link))
    doc = parse_edid(raw)
    with pytest.raises(ValueError, match="Resolve missing video preferences"):
        move_extension(doc, 1, 2)
    assert doc.raw == raw
