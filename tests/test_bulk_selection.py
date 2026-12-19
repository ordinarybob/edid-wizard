"""A follow-up Python setter must never fall through to the first CTA after a bulk edit."""

import pytest

from edid_wizard import modifier as edit
from edid_wizard.layout import displayid_records, encode_cta, encode_displayid
from edid_wizard.parser import parse_edid
from tests.test_goals import _did
from tests.test_interchange import _checked, _cta, _display, _doc


def _child(*vics):
    return encode_displayid(0x81, 0, encode_cta(2, bytes(vics)))


def _check_nested(doc, block, position):
    assert (doc.cta_index, doc.displayid_index, doc.cta_collection_index) == (None, block, position)
    rows = [r.wire for r in displayid_records(doc.extension(block).raw)]
    updated = edit.set_video_mode(doc, 0, vic=31)
    assert [e.raw for e in updated.extensions if e.index != block] == [
        e.raw for e in doc.extensions if e.index != block
    ]
    rows[position] = _child(31, 4)
    assert [r.wire for r in displayid_records(updated.extension(block).raw)] == rows


def _check_removed(doc):
    assert doc.cta is None and doc.cta_index is None and doc.cta_collection_index is None
    with pytest.raises(ValueError, match="No CTA"):
        edit.set_video_mode(doc, 0, vic=31)


@pytest.mark.parametrize("embedded", [False, True])
def test_goals_and_pastes_keep_the_selected_sibling(embedded):
    first = _cta("42 5f 61")
    second = _display(_child(16, 4), _child(16, 4)) if embedded else _cta("42 10 04")
    doc = parse_edid(_doc(first, second))
    doc = doc.with_cta_collection(2, 1) if embedded else doc.with_extension(2)
    donor = _doc(_cta("41 04"))
    for result in (
        edit.add_localized_table(doc, model="Desk"),
        edit.cap_refresh(doc, 144),
        edit.set_vrr_goal(doc, 0, 0),
        edit.limit_color_depth(doc, 10),
        edit.copy_extension(doc, donor, 1, index=1),
        edit.copy_extension(doc, _doc(second), 1, index=2),
        edit.copy_resolutions(doc, _doc(first, second, donor=True)),
    ):
        if embedded:
            _check_nested(result, 2, 1)
        else:
            assert result.cta_index == 2
            updated = edit.set_video_mode(result, 0, vic=31)
            assert updated.extension(1).raw == result.extension(1).raw
            assert updated.extension(2).raw == _cta("42 1f 04")

    appended = edit.copy_extension(doc, donor, 1)
    if embedded:
        assert appended.extension(2).raw == _cta("41 04")
        _check_nested(appended, 3, 1)
    else:
        assert appended.extension(3).raw == _cta("41 04")
        assert appended.cta_index == 2
        assert edit.set_video_mode(appended, 0, vic=31).extension(2).raw == _cta("42 1f 04")


def test_filter_removes_or_shifts_selected_collection_even_with_identical_survivors():
    rows = [_child(63), _child(16, 4, 63), _child(16, 4)]
    doc = parse_edid(_doc(_cta("41 10"), _display(*rows)))
    removed = edit.cap_refresh(doc.with_cta_collection(2, 0), 60)
    assert removed.displayid_index == 2
    _check_removed(removed)
    _check_removed(edit.limit_color_depth(removed, 8))
    for pos in (1, 2):
        result = edit.cap_refresh(doc.with_cta_collection(2, pos), 60)
        _check_nested(result, 2, pos - 1)


def test_vrr_removal_and_temporary_depth_target_do_not_redirect_nested_edits():
    dynamic = encode_displayid(0x25, 1, bytes.fromhex("ff0000 ffff0f 30 78 00"))
    cta = _checked(bytes.fromhex("02 03 06 10 41 10"))
    nested = _display(_child(16, 4), dynamic, _child(16, 4))
    doc = parse_edid(_doc(cta, nested)).with_cta_collection(2, 2)
    muted = edit.set_vrr_goal(doc, 0, 0)
    _check_nested(muted, 2, 1)
    reduced = edit.limit_color_depth(muted, 8)
    assert reduced.extension(1).raw[3] == 0
    _check_nested(reduced, 2, 1)


def test_depth_cap_edits_earlier_displayid_without_taking_over_selection():
    params = encode_displayid(1, 0, bytes(11) + b"\xbb")
    doc = parse_edid(_doc(_cta("41 10"), _did(params, version=0x12)))
    donor = _doc(_did(_child(16, 4), version=0x12))
    joined = edit.copy_extension(doc, donor, 1)
    reduced = edit.limit_color_depth(joined.with_cta_collection(3, 0), 8)
    assert reduced.extension(2).decoded.display_params.color_depth == 8
    _check_nested(reduced, 3, 0)


def test_paste_tracks_insertion_of_a_required_block_map():
    section = _display(_child(16, 4), _child(16, 4))
    doc = parse_edid(_doc(section, rev=3)).with_cta_collection(1, 1)
    # CTA goes ahead of DisplayID. The localized table may follow it.
    pasted = edit.copy_extension(doc, _doc(_cta("41 10")), 1)
    assert [e.tag for e in pasted.extensions] == [0xF0, 0x02, 0x70]
    _check_nested(pasted, 3, 1)
    localized = edit.add_localized_table(doc, model="Desk")
    assert [e.tag for e in localized.extensions] == [0xF0, 0x70, 0x50]
    _check_nested(localized, 2, 1)


@pytest.mark.parametrize("second", [_cta("42 10 04"), _display(_child(16, 4))])
def test_donor_replacing_selected_target_leaves_no_implicit_cta(second):
    first = _cta("41 10")
    doc = parse_edid(_doc(first, second))
    doc = doc.with_extension(2) if second[0] == 2 else doc.with_cta_collection(2, 0)
    donor = _doc(first)
    _check_removed(edit.copy_extension(doc, donor, 1, index=2))
    _check_removed(edit.copy_resolutions(doc, donor))
