"""Pastes and default blocks must not capture another physical slot's references."""

import pytest

from edid_wizard.editor import edit_document
from edid_wizard.interchange import (
    copy_indexed_extensions,
    default_extension_indices,
    inf_extension_source,
    resolve_defaults,
)
from edid_wizard.modifier import copy_extension
from edid_wizard.parser import parse_edid
from tests.test_cru_interchange_parity import _DTD, _DUMMY, _block, _edid, _reg
from tests.test_cta_records import _cta
from tests.test_video_references import _TYPE7, _X1, _nested

_TYPE10 = f"e8 2a 00 {_X1}"
_TYPE8 = "e3 23 01 48"
_HDMI_3D = "6b 03 0c 00 10 00 00 44 20 80 01 00"


def _replace_first(target: bytes, incoming: bytes, indexed: bool) -> bytes:
    if indexed:
        result, indices = copy_indexed_extensions(target, _reg(1, incoming))
        assert indices == (1,)
        return result
    return copy_extension(parse_edid(target), _edid(incoming), 1, index=1).raw


def test_paste_cta_over_vtb_preserves_duplicate_physical_and_embedded_targets() -> None:
    vtb = _block(b"\x10\x01\x01\0\0" + _DTD)
    local = _edid(vtb, _cta("e3 0d 81 82", tail=_DTD), _nested("e2 08 82"))
    source = _edid(_cta(tail=_DTD), _cta("e3 0d 81 83", tail=_DTD), _nested("e2 08 83"))
    doc = parse_edid(local).with_cta_collection(3, 0)
    pasted = copy_extension(doc, source, 1, index=1)
    assert pasted.raw == source
    assert (pasted.displayid_index, pasted.cta_collection_index) == (3, 0)
    assert doc.raw == local


@pytest.mark.parametrize("indexed", [False, True], ids=["ordinary", "indexed"])
@pytest.mark.parametrize("extension", [1, 2], ids=["edit-incoming", "edit-retained"])
def test_post_paste_edits_keep_both_links_on_the_original_timing(indexed: bool, extension: int) -> None:
    # Indexed donors must match the existing block type. Neither starting block has a CTA DTD.
    first = _cta() if indexed else _block(b"\x10\x01\x01\0\0" + _DTD)
    local = _edid(first, _cta("e3 0d 81 82", tail=_DTD), _nested("e2 08 82"))
    pasted = _replace_first(local, _cta(tail=_DTD), indexed)
    assert pasted == _edid(_cta(tail=_DTD), _cta("e3 0d 81 83", tail=_DTD), _nested("e2 08 83"))

    edited = edit_document(pasted, [{
        "type": "set_detailed_timing", "extension": extension,
        "params": {"target": "cta", "index": 0, "pixel_clock_khz": 148350},
    }])
    changed = (14835).to_bytes(2, "little") + _DTD[2:]
    incoming, retained = (changed, _DTD) if extension == 1 else (_DTD, changed)
    assert edited.raw == _edid(_cta(tail=incoming), _cta("e3 0d 81 83", tail=retained), _nested("e2 08 83"))

    # Resolve the two independently decoded references against the edited timing list.
    original = edited.extension(2).decoded
    preference = original.video_preferences[1]
    native = edited.extension(3).decoded.nested_cta_records[0].decoded.reference
    timings = [*edited.base.detailed_timings, *edited.extension(1).decoded.detailed_timings, *original.detailed_timings]
    assert timings[preference - 0x81] is timings[native - 0x81] is original.detailed_timings[0]
    assert original.detailed_timings[0].pixel_clock_khz == (148500 if extension == 1 else 148350)


@pytest.mark.parametrize("indexed", [False, True])
def test_paste_moves_both_links_with_the_second_local_copy_in_either_direction(indexed: bool) -> None:
    before = _edid(_cta(), _cta("e3 0d 81 83", tail=_DTD * 2), _nested("e2 08 83"))
    added = _cta(tail=_DTD)
    after = _edid(added, _cta("e3 0d 81 84", tail=_DTD * 2), _nested("e2 08 84"))
    assert _replace_first(before, added, indexed) == after
    # The old last ordinal no longer exists in the shorter list.
    assert _replace_first(after, _cta(), indexed) == before
    if indexed:
        assert inf_extension_source(after, _reg(1, _cta()), 1) == before


@pytest.mark.parametrize("indexed", [False, True])
def test_paste_rejects_removing_the_referenced_copy_when_an_identical_sibling_remains(indexed: bool) -> None:
    local = _edid(_cta(tail=_DTD), _cta(tail=_DTD), _nested("e2 08 82"))
    with pytest.raises(ValueError, match="redirect a referenced detailed timing"):
        _replace_first(local, _cta(), indexed)


@pytest.mark.parametrize("indexed", [False, True])
def test_paste_refuses_to_move_a_surviving_link_beyond_slot_sixteen(indexed: bool) -> None:
    six = _cta(tail=_DTD * 6)
    local = _edid(_cta(), six, six, _cta(tail=_DTD * 3), _nested("e2 08 90"))
    with pytest.raises(ValueError, match="past position 16"):
        _replace_first(local, _cta(tail=_DTD), indexed)


def test_paste_keeps_the_donor_link_separate_from_the_retained_duplicate() -> None:
    incoming = _cta("e2 0d 82", tail=_DTD)
    local = _edid(_cta(), _cta(tail=_DTD), _nested("e2 08 82"))
    assert _replace_first(local, incoming, False) == _edid(incoming, _cta(tail=_DTD), _nested("e2 08 83"))
    # Slot two in the donor belongs to the incoming CTA. Appending that CTA
    # after another copy would put its target in slot three instead.
    with pytest.raises(ValueError, match="redirect a donor"):
        copy_extension(parse_edid(_edid(_cta(tail=_DTD))), _edid(incoming), 1)


def test_embedded_donor_cannot_switch_a_cta_reference_to_a_duplicate_in_the_base() -> None:
    donor = _edid(_cta(tail=_DTD), _nested("e2 08 82"))
    local = _edid(_cta(tail=_DTD), _nested("41 04"), descriptors=_DTD + _DUMMY * 2)
    with pytest.raises(ValueError, match="redirect a donor"):
        copy_extension(parse_edid(local), donor, 2, index=2)


def test_paste_rejects_displacing_a_native_duplicate_out_of_the_shared_prefix() -> None:
    local = _edid(_cta(flags=2), _cta(flags=2, tail=_DTD))
    with pytest.raises(ValueError, match="redirect a native"):
        _replace_first(local, _cta(tail=_DTD), False)


def test_append_relinks_across_map_insertion_and_a_later_physical_cta() -> None:
    local = _edid(_nested("e2 08 82"), _cta(tail=_DTD), rev=3)
    donor = _edid(_cta(tail=_DTD))
    expected = _edid(_block(b"\xf0\x02\x70\x02"), _cta(tail=_DTD), _nested("e2 08 83"), _cta(tail=_DTD), rev=3)
    assert copy_extension(parse_edid(local), donor, 1).raw == expected


@pytest.mark.parametrize(("added", "original", "link"), [
    (_cta(tail=_DTD), _cta(tail=_DTD), "e2 08 82"),
    (_cta(tail=_DTD), _cta(tail=_DTD * 2), "e2 0d 83"),
    (_cta(_TYPE7), _cta(_TYPE7), "e2 0d 91"),
    (_cta(_TYPE10), _cta(_TYPE10 * 2), "e2 08 92"),
    (_cta(_TYPE8), _cta(_TYPE8), "e2 08 fe"),
    (_cta("41 04"), _cta("41 04"), "e2 0f 01"),
    (_cta("41 04"), _cta("41 04"), _HDMI_3D),
])
def test_default_detection_and_resolution_reject_an_identical_target_in_another_slot(
    added: bytes, original: bytes, link: str,
) -> None:
    before = _edid(_cta(), original, _nested(link))
    after = _edid(added, original, _nested(link))
    assert default_extension_indices(before, after) == [2]
    with pytest.raises(ValueError, match="redirect"):
        resolve_defaults(before, after[:384], "bin")


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("timing", [_TYPE7, _TYPE10])
def test_duplicate_cta_timings_keep_incoming_and_retained_links_separate(timing: str, indexed: bool) -> None:
    before = _edid(_cta(), _cta(timing + " e2 0d 91"), _nested("e2 08 91"))
    incoming = _cta(timing + " e2 0d 91")
    after = _edid(incoming, _cta(timing + " e2 0d 92"), _nested("e2 08 92"))
    assert _replace_first(before, incoming, indexed) == after
    assert _replace_first(after, _cta(), indexed) == before


def test_appended_donor_reference_follows_its_own_duplicate_timing() -> None:
    local = _edid(_cta(_TYPE10), _nested("e2 08 91"))
    donor = _edid(_cta(_TYPE10 + " e2 0d 91"))
    expected = _edid(_cta(_TYPE10), _cta(_TYPE10 + " e2 0d 92"), _nested("e2 08 91"))
    assert copy_extension(parse_edid(local), donor, 1).raw == expected


@pytest.mark.parametrize("indexed", [False, True])
def test_nested_type_x_keeps_its_collection_and_cannot_be_replaced_by_a_duplicate(indexed: bool) -> None:
    groups = _nested(_TYPE10, _TYPE10)
    before = _edid(_cta(), groups, _cta("e2 08 92"))
    assert _replace_first(before, _cta(_TYPE10), indexed) == _edid(_cta(_TYPE10), groups, _cta("e2 08 93"))
    changed = _nested(_TYPE10 * 2)
    with pytest.raises(ValueError, match="redirect"):
        if indexed:
            copy_indexed_extensions(before, _reg(2, changed))
        else:
            copy_extension(parse_edid(before), _edid(changed), 1, index=2)


@pytest.mark.parametrize("indexed", [False, True])
def test_type_x_duplicate_cannot_capture_a_target_pushed_beyond_slot_sixteen(indexed: bool) -> None:
    eight = _cta(_TYPE10 * 8)
    local = _edid(_cta(), eight, eight, _nested("e2 08 a0"))
    with pytest.raises(ValueError, match="first 16"):
        _replace_first(local, _cta(_TYPE10), indexed)


@pytest.mark.parametrize("indexed", [False, True])
def test_type_eight_has_no_second_reference_to_preserve_a_displaced_target(indexed: bool) -> None:
    local = _edid(_cta(), _cta(_TYPE8), _nested("e2 08 fe"))
    with pytest.raises(ValueError, match="redirect"):
        _replace_first(local, _cta(_TYPE8), indexed)


@pytest.mark.parametrize("indexed", [False, True])
@pytest.mark.parametrize("link", ["e2 0f 01", _HDMI_3D])
def test_duplicate_vic_cannot_capture_a_map_in_either_order(link: str, indexed: bool) -> None:
    added = _cta("41 04")
    direct = _edid(_cta(), added, _nested(link))
    with pytest.raises(ValueError, match="redirect a 4:2:0 or HDMI 3D"):
        _replace_first(direct, added, indexed)
    # The first file-order slot survives, but Linux reads physical CTA first.
    embedded = _edid(_nested("41 10 " + link), _cta(), added)
    with pytest.raises(ValueError, match="redirect a Linux"):
        if indexed:
            copy_indexed_extensions(embedded, _reg(2, added))
        else:
            copy_extension(parse_edid(embedded), _edid(added), 1, index=2)
