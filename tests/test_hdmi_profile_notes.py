"""HDMI compatibility advice for physical HDMI sinks."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard.diagnostics import compare_observations, drm_mode_omission, observations
from edid_wizard.editor import review_document
from edid_wizard.modes import CTA_MODES
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_displayid_records import _TIMING, _record, _section, _timing
from tests.test_signal_limits_checks import HDMI, block, cta, displayid, edid

_TYPE_I = _timing(14850)  # 1920×1080p60 at 148.5 MHz in 10 kHz units.
_TYPE_I_480 = bytes.fromhex("8b0a00 82 cf02 8900 0f00 3d00 df01 2c00 0800 0500")
_VTB = block(b"\x10\x01")


def _pairs(*sections, interface=0x80):
    doc = parse_edid(edid(*sections, interface=interface))
    return [line for line in observations(doc) if "HDMI code pairing" in line]


@pytest.mark.parametrize("vic,hdmi", [(95, 1), (94, 2), (93, 3), (98, 4)])
def test_hdmi_uhd_pairs_across_physical_video_lists_are_advisory(vic, hdmi):
    video = cta(f"41 {vic:02x}")
    vendor = cta(f"6b 03 0c 00 10 00 00 44 20 00 20 {hdmi:02x}")
    assert not _pairs(vendor, video)
    assert not _pairs(video, vendor)
    message, = _pairs(vendor, displayid(f"81 00 02 41 {vic:02x}"))
    assert message.endswith(f"lack CTA VIC {vic}.")
    message, = _pairs(video, video, interface=0x82)
    assert message.endswith(f"lack HDMI VIC {hdmi}.")
    # An HDMI sink without proof of its edition must not be forced to add a legacy block.
    before = edid(cta(f"41 {vic:02x} 67 03 0c 00 10 00 00 44"))
    validate_export(before, before)
    validate_candidate(before, before)


@pytest.mark.parametrize("prefix", ["67 d8 5d c4", "e7 79 00 00"])
@pytest.mark.parametrize("clock,rate,warning", [
    (0, 345, "unspecified"), (300, 600, "300 MHz"), (335, 345, "335 MHz"),
    (340, 600, None), (300, 0, None), (300, 340, None), (300, 605, None),
])
def test_tmds_compatibility_is_advice_for_the_physical_hdmi_pair(prefix, clock, rate, warning):
    # Samsung C49RG9x reports 300 MHz next to 600 Mcsc. The rest is synthetic.
    legacy = f"67 03 0c 00 10 00 00 {clock // 5:02x}"

    def messages(interface=0x80, version=1):
        data = edid(cta(f"{legacy} {prefix} {version:02x} {rate // 5:02x} 80 00"), interface=interface)
        doc = parse_edid(data)
        advice = [s for s in observations(doc) if "legacy HDMI TMDS clock" in s]
        assert doc.raw == data
        return advice

    assert messages(interface=0x85) == []
    assert messages(version=2) == []
    if warning:
        note, = messages()
        assert warning in note and f"{rate} Mcsc" in note and "HDMI 1.4" not in note
        split = parse_edid(edid(cta(legacy), cta(f"{prefix} 01 {rate // 5:02x} 80 00")))
        assert not any("legacy HDMI TMDS clock" in s for s in observations(split))
    else:
        assert messages() == []


def test_hdmi_uhd_pairing_does_not_infer_an_hdmi_sink_or_regular_video_code():
    video = cta("41 5f")
    assert not _pairs(video)
    assert not _pairs(video, displayid("81 00 08 " + HDMI))
    assert not _pairs(video, cta(HDMI), interface=0x85)
    assert not _pairs(cta(HDMI + " e2 0e 5f"))
    assert not _pairs(cta("41 df " + HDMI))  # VIC 223 is not a native alias of 95.
    assert len(_pairs(cta("44 5f 5e 5d 62 " + HDMI))) == 4


def _notes(document):
    return [message for message in observations(document) if "HDMI compatibility profile" in message]


@pytest.mark.parametrize(("interface", "records"), [(0x80, HDMI), (0x82, ""), (0xA3, "")])
def test_hdmi_profile_groups_other_extension_and_displayid_tags(interface, records):
    localized = mod.add_localized_table(parse_edid(edid()), language="eng", country=833, model="A")
    first = displayid("22 02 14 " + _TIMING.hex() + " 81 00 02 41 10")
    second = displayid("22 02 14 " + _TIMING.hex(), product=0)
    raw = edid(cta(records), localized.extension(1).raw, _VTB, _VTB, first, second, interface=interface)
    original = parse_edid(raw)
    extensions, tags = _notes(original)
    assert "other extension tags (10h, 50h)" in extensions
    assert "other DisplayID tags (22h, 81h)" in tags
    assert original.raw == raw


def test_hdmi_profile_skips_displayport_nested_vsdb_and_generic_cta():
    # The physical CTA can coexist with a DisplayPort identity in either header.
    for raw in (
        edid(cta(HDMI), _VTB, interface=0xB5),
        edid(cta(HDMI), _VTB, displayid("7e 00 05 3a 02 92 01 00")),
        edid(cta(), _VTB, displayid("81 00 08 " + HDMI)),
        edid(cta("41 10"), _VTB),
        edid(cta(), _VTB, revision=3, interface=0x82),
    ):
        assert not _notes(parse_edid(raw))


def _bitmap(first):
    # DisplayID 1.3 Table 4-30 uses all 80 DMT positions, including the clear bits.
    return _record(7, bytes([first]) + bytes(9))


def test_hdmi_profile_distinguishes_cta_carriage_and_legacy_bitmap():
    # CTA Type VII and native DisplayID Type VII use the same tag in different carriers.
    video = cta(HDMI + " f6 22 02 " + _TIMING.hex())
    # DMT 04h has a 25.175 MHz clock. A DTD can only store a multiple of 10 kHz.
    section = _section(_record(3, _TYPE_I), _bitmap(0x08), version=0x12)
    note, = _notes(parse_edid(edid(video, section)))
    assert "CTA Type VII in place of DisplayID Type I" in note
    bitmap = _section(_bitmap(0x08), version=0x12)
    assert not _notes(parse_edid(edid(video, bitmap)))
    eighth = cta("e3 23 00 04")
    note, = _notes(parse_edid(edid(cta(HDMI), eighth, bitmap)))
    assert "CTA Type VIII in place of a DisplayID VESA timing bitmap" in note
    assert not _notes(parse_edid(edid(cta(HDMI), eighth, bitmap, interface=0x85)))
    # An embedded CTA collection does not replace a physical CTA timing block.
    nested = _section(_record(0x81, bytes.fromhex("e3 23 00 04")), product=0)
    assert not any("Both are present" in m for m in _notes(parse_edid(edid(cta(HDMI), bitmap, nested))))


def test_hdmi_alternative_timing_families_are_paired_once_across_physical_blocks():
    seven = cta("f6 22 02 " + _TIMING.hex())
    eight = cta("e3 23 00 04")
    first = _section(_record(3, _timing(65536)), version=0x12, following=1)
    second = _section(_bitmap(0x08), version=0x12, product=0)
    both = _notes(parse_edid(edid(cta(HDMI), seven, eight, eight, first, second)))
    assert len(both) == 2 and all("Both are present" in m for m in both)
    assert not _notes(parse_edid(edid(cta(HDMI), eight, _section(_record(3, _timing(65536)), version=0x12))))


@pytest.mark.parametrize("bitmap,expected", [(0x10, True), (0x08, False), (0x18, False), (0, False)])
@pytest.mark.parametrize("mixed", [False, True])
def test_hdmi_whole_bitmap_and_mixed_section_must_fit_dtd_clocks(bitmap, expected, mixed):
    # DMT 05h is exactly 31.50 MHz, while DMT 04h cannot be represented.
    entries = [_record(3, _TYPE_I)] if mixed else []
    section = _section(*entries, _bitmap(bitmap), version=0x12)
    messages = _notes(parse_edid(edid(cta(HDMI), section)))
    assert any("fit 18-byte" in m for m in messages) == (expected or mixed and not bitmap)


@pytest.mark.parametrize(("vendor", "product", "exact", "offset", "bit"), [
    # EPIE780. Linux assigns 1088 ticks of 10 kHz to every DTD.
    ("1609", 59264, "3f0400 82 3f01 4f00 0f80 1f00 ef00 1f00 0280 0300", 0, 1),
    # SAM021D. Changing either sync sign conflicts with forced positive H and V.
    ("4c2d", 541, _TYPE_I.hex(), 9, 128),
    ("4c2d", 541, _TYPE_I.hex(), 17, 128),
    # VSC139C. Linux RB1 at 1944 x 1080 has a 15006 ns line estimate,
    # 2104 x 1111 total and floor(2104000000 / 15006) = 140210 kHz.
    ("5a63", 5020, "c43600 88 9707 9f00 2f80 1f00 3704 1e00 0200 0900", 8, 1),
])
def test_hdmi_dtd_advice_matches_linux_panel_overrides(vendor, product, exact, offset, bit):
    def fits(panel, record):
        raw = edid(cta(HDMI), _section(record, version=0x12))
        base = block(raw[:8] + panel + raw[12:127])
        return any("fit 18-byte" in note for note in _notes(parse_edid(base + raw[128:])))

    mfg = bytes.fromhex(vendor)
    code = product.to_bytes(2, "little")
    panel = mfg + code
    timing = bytearray.fromhex(exact)
    assert fits(panel, _record(3, bytes(timing), 1))
    timing[offset] ^= bit
    changed = _record(3, bytes(timing), 1)
    assert not fits(panel, changed)
    assert not fits(panel, _bitmap(0x10))  # DMT 05h would also change.
    for neighbor in (mfg + (product - 1).to_bytes(2, "little"), mfg + (product + 1).to_bytes(2, "little"),
                     mfg + code[::-1], bytes.fromhex("0443") + code):
        assert fits(neighbor, changed)
        assert fits(neighbor, _bitmap(0x10))


def test_hdmi_reads_inherited_short_bitmap_without_recommending_it():
    short = _section(_record(3, _TYPE_I), _record(7, b"\x10"), version=0x12)
    original = parse_edid(edid(cta(HDMI), short))
    section = original.extension(2).decoded
    assert [mode.code for mode in section.enumerated_timings] == [5]
    assert any("DMT bitmap requires 10 bytes" in warning for warning in section.parse_warnings)
    assert original.extension(2).raw == short and not _notes(original)


def _converted_cta(physical, timing, width_mm, height_mm):
    # Exercise the real descriptor writer on a CTA with space for the candidate.
    fields = 2 if timing.interlaced else 1
    output = mod.add_detailed_timing(
        parse_edid(edid(physical)), target="cta", pixel_clock_khz=timing.pixel_clock_khz,
        h_active=timing.h_active, h_blanking=timing.h_blank, h_front_porch=timing.h_front_porch,
        h_sync_width=timing.h_sync_width, h_sync_positive=timing.h_sync_positive,
        v_active=timing.v_active // fields, v_blanking=timing.v_blank // fields,
        v_front_porch=timing.v_front_porch // fields, v_sync_width=timing.v_sync_width // fields,
        v_sync_positive=timing.v_sync_positive, interlaced=timing.interlaced,
        h_image_size_mm=width_mm, v_image_size_mm=height_mm,
    )
    if timing.interlaced:
        stored, = parse_edid(output.raw).cta.detailed_timings
        assert stored.frame_v_total == timing.v_active + (timing.v_blank // 2) * 2 + 1
    return output


def _stored_cta_dtd(physical, timing, width_mm, height_mm):
    raw = _converted_cta(physical, timing, width_mm, height_mm).extension(1).raw
    return raw[raw[2]:raw[2] + 18]


@pytest.mark.parametrize("vic,flags,size", [(2, 0x82, (4, 3)), (3, 0x84, (16, 9)), (76, 0x86, (64, 27))])
def test_hdmi_type_i_preserves_the_cta_picture_aspect(vic, flags, size):
    # CTA-861-I §§4.1 and 7.2.1. VICs 2 and 3 share every timing field.
    physical = cta(f"{HDMI} 41 {vic:02x}")
    if vic == 76:
        signal = _TYPE_I
        prefix, suffix = "023a 801871 382d40 582c4500", "00001e"
    else:
        signal = _TYPE_I_480
        prefix, suffix = "8c0a d08a20 e02d10 103e9600", "000018"
    raw = signal[:3] + bytes([flags]) + signal[4:]
    section = _section(_record(3, raw, 1), version=0x12)
    source = parse_edid(edid(physical, section))
    assert any("fit 18-byte" in message for message in _notes(source))
    timing, = source.extension(2).decoded.timings
    assert _stored_cta_dtd(physical, timing, *size) == bytes.fromhex(prefix) + bytes([*size, 0]) + bytes.fromhex(suffix)
    # A close clock or a shifted porch cannot establish the same DTV format.
    for offset in (0, 8):
        altered = bytearray(raw)
        altered[offset] ^= 1
        changed = _section(_record(3, bytes(altered), 1), version=0x12)
        assert not _notes(parse_edid(edid(physical, changed)))


def test_hdmi_mixed_picture_aspects_need_explicit_dtd_dimensions():
    physical = cta(f"{HDMI} 42 02 03")
    wide = _TYPE_I_480[:3] + b"\x84" + _TYPE_I_480[4:]
    section = _section(_record(3, _TYPE_I_480 + wide, 1), version=0x12)
    source = parse_edid(edid(physical, section))
    note, = _notes(source)
    assert "set the DTD image dimensions" in note
    assert "Linux may merge identical timings" in note and "matching CTA video codes" in note
    first, second = source.extension(2).decoded.timings
    # The default size depends on the raster alone and collapses both pictures.
    assert _stored_cta_dtd(physical, first, None, None) == _stored_cta_dtd(physical, second, None, None)
    assert _stored_cta_dtd(physical, first, 4, 3) != _stored_cta_dtd(physical, second, 16, 9)


@pytest.mark.parametrize("video,special", [("", False), ("41 26", False), ("41 27", True), ("41 a7", True)])
def test_hdmi_type_i_special_interlace_avoids_ambiguous_dtd(video, special):
    # CTA-861-I Table 57. These two frames would store the same DTD bytes.
    physical = cta(f"{HDMI} {video}")
    assert CTA_MODES[39].v_total == 1250
    for blank, fits in ((170, False), (171, not special)):
        signal = bytes.fromhex(f"1f1c00 94 7f07 7f01 1f80 a700 3704 {blank - 1:02x}00 2d00 0900")
        section = _section(_record(3, signal, 1), version=0x12)
        source = parse_edid(edid(physical, section))
        assert any("fit 18-byte" in message for message in _notes(source)) == fits
        timing, = source.extension(2).decoded.timings
        assert _stored_cta_dtd(physical, timing, 16, 9) == bytes.fromhex(
            "201c 808071 1c5520 20a87504 100900 00009a"
        )


@pytest.mark.parametrize("signal,usable", [
    pytest.param("840e00 94 ff04 7101 6d80 2700 cf02 1e00 0980 0900", False, id="1280x720i"),
    pytest.param("001d00 94 7f07 1701 5780 2b00 3704 2c00 0380 0900", True, id="1920x1080i"),
])
def test_hdmi_interlaced_type_i_advice_matches_linux_dtd_height(signal, usable):
    physical = cta(HDMI)
    section = _section(_record(3, bytes.fromhex(signal), 1), version=0x12)
    source = mod.set_block_map(parse_edid(edid(physical, section)), True)
    assert any("fit 18-byte" in message for message in _notes(source)) == usable

    # Both fields fit on disk. DRM only doubles the 540-line field in this pair.
    timing, = source.extension(3).decoded.timings
    converted = _converted_cta(physical, timing, 16, 9)
    validate_export(source.raw, converted.raw)
    if usable:
        validate_candidate(source.raw, converted.raw)
    else:
        with pytest.raises(ValueError, match="Linux DRM reads the field height"):
            validate_candidate(source.raw, converted.raw)


def test_hdmi_interlaced_type_i_checks_the_actual_dtd_fields():
    # 1920x1080i60, full-frame blanking 45 with a four-line front and ten-line sync.
    signal = _timing(7425)
    field = signal[:3] + b"\x94" + signal[4:18] + b"\x09\x00"
    for raw, fits in (
        (field, True),
        (field[:14] + b"\x2b" + field[15:], False),
        (field[:16] + b"\x02" + field[17:], False),
        (field[:18] + b"\x08\x00", False),
    ):
        section = _section(_record(3, raw), version=0x12)
        assert any("fit 18-byte" in m for m in _notes(parse_edid(edid(cta(HDMI), section)))) == fits


@pytest.mark.parametrize("width,height,usable", [(63, 64, False), (64, 63, False), (64, 64, True)])
def test_hdmi_type_i_advice_respects_linux_minimum_dtd_size(width, height, usable):
    signal = bytearray.fromhex("630000 88 3f00 3f00 0700 0700 3f00 3f00 0700 0700")
    signal[4], signal[12] = width - 1, height - 1
    physical = cta(HDMI)
    section = _section(_record(3, bytes(signal), 1), version=0x12)
    source = parse_edid(edid(physical, section))
    timing, = source.extension(2).decoded.timings
    converted = _converted_cta(physical, timing, 0, 0)
    mode, = [m for m in inventory(converted).modes if m.block == 1 and m.source == "DTD"]
    assert (not drm_mode_omission(converted, mode)) == usable
    assert any("fit 18-byte" in m for m in _notes(source)) == usable


@pytest.mark.parametrize("clock,usable", [(2516, True), (2517, False), (2518, False), (2519, True), (2520, True)])
def test_hdmi_type_i_advice_checks_both_edges_of_drm_clock_fixup(clock, usable):
    # VIC 1 uses 25175 kHz. DTDs exactly 5 kHz either side snap to it.
    vga = _timing(clock)[:3] + bytes.fromhex("82 7f02 9f00 0f00 5f00 df01 2c00 0900 0100")
    section = _section(_record(3, vga, 1), version=0x12)
    source = parse_edid(edid(cta(HDMI), section))
    assert any("fit 18-byte" in m for m in _notes(source)) == usable


def test_hdmi_type_i_clock_fixup_needs_exact_geometry():
    # The 148350 kHz clock becomes 148352 kHz for VIC 16 only with matching sync.
    near = _timing(14835)
    shifted = near[:8] + b"\x58" + near[9:]
    for signal, fits in ((near, False), (shifted, True), (_timing(14836), True), (_TYPE_I, True)):
        section = _section(_record(3, signal, 1), _bitmap(0x10), version=0x12)
        assert any("fit 18-byte" in m for m in _notes(parse_edid(edid(cta(HDMI), section)))) == fits


@pytest.mark.parametrize("record", [_record(3, _TYPE_I, 1), _bitmap(0x10)])
def test_hdmi_dtd_advice_checks_stereo_across_the_displayid_chain(record):
    physical = cta(HDMI)
    for flags, fits in ((0x01, True), (0x81, False)):
        interface = _record(0x10, bytes.fromhex("02 00 00"), flags)
        for first, second in ((record, interface), (interface, record)):
            sections = _section(first, version=0x12), _section(second, version=0x12, product=0)
            source = parse_edid(edid(physical, *sections))
            assert any("fit 18-byte" in m for m in _notes(source)) == fits

    # A separate 2.x chain has its own all-timings selector.
    other = _section(_record(0x27, bytes.fromhex("02 00 00"), 0x80))
    source = parse_edid(edid(physical, _section(record, version=0x12), other))
    assert any("fit 18-byte" in m for m in _notes(source))


def test_hdmi_profile_reports_whole_type_i_sections_and_tracks_relocation():
    first = _section(_record(3, _TYPE_I, 1), _record(3, _timing(65535)), version=0x12)
    second = _section(_record(3, _TYPE_I), version=0x12, product=0)
    source = parse_edid(edid(cta(HDMI), first, second))
    message, = _notes(source)
    assert "DisplayID extensions 2, 3 fit 18-byte" in message and "preference" in message
    moved = mod.set_block_map(source, True)
    relocated, = _notes(moved)
    assert "DisplayID extensions 3, 4" in relocated
    assert relocated in compare_observations(source, moved)[1]


@pytest.mark.parametrize("other", [
    _record(3, _timing(65536)),  # One clock tick above the EDID limit.
    _record(3, _TYPE_I[:14] + bytes.fromhex("6300 3f80") + _TYPE_I[18:]),  # 64-line front porch.
    _record(3, _TYPE_I[:3] + b"\x94" + _TYPE_I[4:16] + b"\x02" + _TYPE_I[17:]),  # Odd field split.
    _record(3, _TYPE_I[:3] + b"\xa4" + _TYPE_I[4:]),  # Stereo.
    _record(3, _TYPE_I[:3] + b"\x82" + _TYPE_I[4:]),  # Explicit 4:3 on a 16:9 raster.
    _record(3, _TYPE_I, 2),  # Unreadable revision alongside an otherwise usable timing.
])
def test_hdmi_profile_never_suggests_a_partial_type_i_conversion(other):
    section = _section(_record(3, _TYPE_I), other, version=0x12)
    assert not _notes(parse_edid(edid(cta(HDMI), section)))


def test_hdmi_profile_advice_allows_existing_displayid_transport():
    # Only the Type X timing supports this 120 Hz VRR goal on the 340 MHz link.
    hdmi = cta("67 03 0c 00 10 00 00 44 6a d8 5d c4 01 00 00 00 00 28 90")
    section = displayid("26 00 09 02 00 00 01 08 00 01 00 00 2a 00 06 82 7f0c 9f05 77")
    source = mod.set_extension_override(parse_edid(edid(hdmi, section)), True)
    result = mod.set_vrr_goal(source, 48, 120)
    message, = _notes(result)
    assert "other DisplayID tags (26h, 2Ah)" in message
    assert result.extension(2).raw == section
    validate_export(source.raw, result.raw)
    validate_candidate(source.raw, result.raw)
    assert message in review_document(source.raw, result.raw)["existing_warnings"]


def test_jetson_type_i_height_cannot_wrap_to_a_base_timing():
    # Jetson Xavier NX report 293403, complete 384-byte read. The two
    # structures coexist. Their similarity gives no basis for merging them.
    raw = bytes.fromhex(
        "00ffffffffffff004db0906801000000321b010380462778ee4455a9554d9d26"
        "0f505400000001010101010101010101010101010101da6618b4b0e028007814"
        "440418e0c04b0a1eda6618b4b0e028007814440418e0c000001e000000100000"
        "00000000000000000000000000000010000000000000000000000000000002af"
        "02032f7040230000008300000068030c001000983c006dd85dc4017880000000"
        "00000023056000e30600e40f0100000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000057"
        "7012790000030114d6660080170bb30077001300df1027001300030000000000"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000001690"
    )
    assert all(sum(raw[i:i + 128]) % 256 == 0 for i in (0, 128, 256))
    assert sum(raw[257:262 + raw[258]]) % 256 == 0
    doc = parse_edid(raw)
    assert len(doc.base.detailed_timings) == 2
    for mode in doc.base.detailed_timings:
        assert (mode.h_active, mode.v_active, mode.pixel_clock_khz) == (2840, 224, 263300)
        assert mode.h_sync_positive and mode.v_sync_positive
    timing, = doc.extension(2).decoded.timings
    assert (timing.h_active, timing.v_active, timing.pixel_clock_khz) == (2840, 4320, 263270)
    assert not timing.h_sync_positive and not timing.v_sync_positive
    assert timing.v_active & 0xFFF == doc.base.detailed_timings[0].v_active
    assert not any("fit 18-byte" in message for message in _notes(doc))
    with pytest.raises(ValueError, match="v_active"):
        _converted_cta(cta(HDMI), timing, 0, 0)
    assert doc.raw == raw


@pytest.mark.parametrize("height", [4095, 4096])
def test_hdmi_type_i_vertical_limit_independent_of_aspect(height):
    # The same porches and clock as the Jetson Type I, with aspect undefined.
    signal = bytearray.fromhex("d66600 88 170b b300 7700 1300 df10 2700 1300 0300")
    signal[12:14] = (height - 1).to_bytes(2, "little")
    section = _section(_record(3, bytes(signal), 1), version=0x12)
    source = parse_edid(edid(cta(HDMI), section))
    assert any("fit 18-byte" in note for note in _notes(source)) == (height == 4095)
