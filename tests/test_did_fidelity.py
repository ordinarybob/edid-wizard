"""DisplayID section creation and timing fidelity inside embedded CTA collections."""

import pytest

from edid_wizard.interchange import copy_indexed_extensions, copy_resolutions
from edid_wizard.modifier import add_extension, copy_extension, remove_extension
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_cru_interchange_parity import _edid, _reg
from tests.test_displayid_records import _TIMING, _UNRELATED, _did, _document, _record, _section


@pytest.mark.parametrize(("bounds", "reason"), [
    ("307500 2f7500 0f aa", "clock or vertical refresh range"),  # 300.01 to 300 MHz
    ("000000 2f7500 ab aa", "horizontal frequency range"),       # 171 to 170 kHz
])
def test_inverted_displayid_legacy_range_preserves_the_following_timing_but_blocks_delivery(bounds, reason):
    timing = _record(3, bytes.fromhex("013a00") + _TIMING[3:])  # Type I, 148.5 MHz
    valid = _did(timing, version=0x13)
    validate_draft(valid.raw)
    payload = bytes.fromhex(bounds + " 2000 18 90 0a00 60")
    malformed = _did(_record(9, payload), timing, version=0x13)
    section = malformed.displayid
    assert not section.timing_ranges and section.data_blocks[0].payload == payload
    assert any(reason in warning for warning in section.parse_warnings)
    assert [t.pixel_clock_khz for t in section.timings] == [148500]
    with pytest.raises(ValueError, match=reason):
        validate_draft(malformed.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            check(valid.raw, malformed.raw)


@pytest.mark.parametrize("version", [0x12, 0x20])
@pytest.mark.parametrize("option,stereo", [(0xA4, 1), (0xE4, 3), (0xAF, 1)])
def test_nested_type_vii_summary_preserves_flags_and_warnings(version, option, stereo):
    timing = _TIMING[:3] + bytes([option]) + _TIMING[4:]
    collection = _record(0x81, bytes.fromhex("41 90 f6 22 02") + timing)
    doc = _did(_UNRELATED, collection, version=version)
    section = doc.displayid
    child = section.nested_cta_records[1]
    detail, = child.decoded
    vic, flat = section.enumerated_timings
    modes = inventory(doc)
    mode = modes.modes[1]
    start = 10 + len(_UNRELATED)
    assert child.offset == flat.offset == start
    assert (flat.record_index, detail.offset, mode.record) == (1, start + 3, 1)
    assert flat.slot == detail.slot == mode.slot == 0
    assert flat.stereo == detail.stereo == mode.displayid_stereo == stereo
    assert flat.ycbcr420 and detail.ycbcr420 and mode.ycbcr420
    assert not flat.preferred and not detail.preferred
    assert flat.aspect_code == detail.aspect_code == option & 15
    assert flat.h_blank == detail.h_blank == 280
    assert flat.v_blank == detail.v_blank == 45
    assert not vic.stereo and not vic.ycbcr420
    warnings = [text for text in section.parse_warnings if "reserved stereo code" in text]
    assert warnings == ([f"DisplayID timing at offset {start}: reserved stereo code"] if stereo == 3 else [])
    assert (mode in modes.reserved_stereo) == (stereo == 3)
    aspect_warning = f"DisplayID timing at offset {start}: reserved aspect code"
    assert (aspect_warning in section.parse_warnings) == (option == 0xAF)
    assert (mode in modes.misplaced) == (option == 0xAF)
    assert section.raw == _section(_UNRELATED, collection, version=version)


def test_nested_type_viii_and_x_summaries_match_each_physical_slot():
    # DMT 52h, then two Type X RB2 descriptors. Only the second advertises the alternate rate.
    codes = bytes.fromhex("e3 23 21 52")
    formulas = bytes.fromhex("ee 2a 00 02 7f07 3704 3b b2 7f07 3704 3b")
    doc = _did(_record(0x81, codes + formulas))
    section = doc.displayid
    code, row = section.nested_cta_records
    flattened = section.enumerated_timings
    assert [(t.offset, t.slot) for t in flattened] == [(8, 0), (12, 0), (12, 1)]
    assert flattened[0].code == 0x52
    expected = [(0, True, False), (0, False, False), (1, True, True)]
    children = code.decoded + row.decoded
    for flat, child, mode, flags in zip(flattened, children, inventory(doc).modes, expected, strict=True):
        assert (flat.stereo, flat.ycbcr420, flat.alternate_rate) == flags
        assert (child.stereo, child.ycbcr420, child.alternate_rate) == flags
        assert (mode.displayid_stereo, mode.ycbcr420, mode.fractional_signal is not None) == flags
        assert flat.method == child.method
        assert flat.min_vblank_us == child.min_vblank_us == mode.requested_vblank_us
        assert flat.slot == child.slot == mode.slot


def test_nested_type_x_keeps_early_sync_and_blanking_at_the_original_slot():
    # An invalid formula can hide the decoded child list, but the second physical slot remains readable.
    for first in ("02", "07"):
        data = bytes.fromhex(f"ee 2a 00 {first} 7f07 3704 3b 0b 7f07 3704 3b")
        doc = _did(_record(0x81, data))
        section = doc.displayid
        child, = section.nested_cta_records
        flat = section.enumerated_timings[-1]
        assert (flat.offset, flat.slot) == (8, 1)
        assert (flat.method, flat.early_vsync, flat.h_blank, flat.min_vblank_us) == ("cvt-rb3", True, 80, 460)
        assert inventory(doc).modes[-1].requested_vblank_us == flat.min_vblank_us
        if first == "02":
            primary, secondary = child.decoded
            assert section.enumerated_timings[0].method == primary.method == "cvt-rb2"
            assert flat.method == secondary.method and flat.early_vsync == secondary.early_vsync
            assert flat.h_blank == secondary.h_blank and flat.min_vblank_us == secondary.min_vblank_us
        else:
            assert child.error and len(section.enumerated_timings) == 1


def test_nested_type_vii_legacy_preference_and_420_only_vic_stay_distinct():
    # A non-CTA revision is visible for diagnosis without authorizing a new timing.
    nested = bytes.fromhex("e2 0e 61 f6 22 01") + _TIMING
    doc = _did(_record(0x81, nested))
    vic, flat = doc.displayid.enumerated_timings
    assert vic.ycbcr420 and not vic.preferred
    assert flat.preferred and not flat.ycbcr420
    assert flat.preferred == doc.displayid.nested_cta_records[1].decoded[0].preferred
    modes = inventory(doc)
    assert modes.modes[1] in modes.misplaced


@pytest.mark.parametrize("version,kind", [(0x14, "displayid-1"), (0x22, "displayid-2")])
def test_unsupported_displayid_section_can_be_inspected_and_removed_but_not_extended(version, kind):
    doc = _did(_UNRELATED, version=version)
    assert doc.displayid.raw == _section(_UNRELATED, version=version)
    assert any("Unsupported DisplayID section version" in warning for warning in doc.displayid.parse_warnings)
    with pytest.raises(ValueError, match="Unsupported DisplayID section version"):
        add_extension(doc, kind)
    with pytest.raises(ValueError, match="Unsupported DisplayID section version"):
        add_extension(doc, copy_from=1)
    assert remove_extension(doc, 1).raw == _document().raw


@pytest.mark.parametrize("version,kind", [(0x13, "displayid-1"), (0x21, "displayid-2")])
def test_supported_imported_section_versions_are_preserved_on_extension(version, kind):
    doc = _did(_UNRELATED, version=version)
    for updated in (add_extension(doc, kind), add_extension(doc, copy_from=1)):
        assert updated.extension(1).raw == doc.displayid.raw
        assert updated.extension(2).raw[1] == version
        assert updated.extension(2).raw[3:5] == b"\0\0"


@pytest.mark.parametrize("version", [0x14, 0x22])
def test_unsupported_displayid_donor_cannot_be_appended_replaced_or_copied(version):
    incoming = _section(_UNRELATED, version=version)
    source = _edid(incoming)
    target = parse_edid(_edid())
    local = _edid(_section(version=version))
    reason = "Unsupported DisplayID section version"
    with pytest.raises(ValueError, match=reason):
        copy_extension(target, source, 1)
    with pytest.raises(ValueError, match=reason):
        copy_extension(parse_edid(local), source, 1, index=1)
    with pytest.raises(ValueError, match=reason):
        copy_resolutions(target, source)
    with pytest.raises(ValueError, match=reason):
        copy_indexed_extensions(local, _reg(1, incoming))
    assert target.raw == _edid()
