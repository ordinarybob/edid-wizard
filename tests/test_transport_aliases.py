"""Advertised pixel encoding follows the physical signal, and HDMI 3D follows its SVD slots."""

from dataclasses import replace

import pytest

from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_projections
from edid_wizard.editor import review_document
from edid_wizard.layout import checksum_block, encode_cta, pack_cta
from edid_wizard.modifier import (
    add_extension,
    add_video_mode,
    program_timing,
    set_detailed_timing,
    set_display_range_limits,
    set_y420_video_modes,
)
from edid_wizard.signals import Inventory, Mode, _lookup, detailed_signal, inventory
from edid_wizard.validation import (
    _drm_mandatory_3d,
    _only_420,
    _restricted_clocks,
    displayid_rb3_rates,
    validate_candidate,
    validate_draft,
    validate_export,
)
from tests.test_range_limits import _change, _document


def _cta(*records):
    return pack_cta(checksum_block(bytes([2, 3, 4]).ljust(128, b"\0")), records, [])


def _source(target, *, restricted=True, vic=97):
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44"))
    forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 00"))
    video = encode_cta(7, bytes([14, vic])) if restricted else encode_cta(2, bytes([vic]))
    source = _document(continuous=False, extensions=[_cta(video, hdmi, forum)])
    source = set_display_range_limits(source, max_pixel_clock_mhz=600)
    if target == "displayid":
        source = add_extension(source, "displayid-2")
    validate_candidate(source.raw, source.raw)
    return source


@pytest.mark.parametrize("target", ["base", "cta", "displayid"])
@pytest.mark.parametrize("remove_only", [False, True])
def test_vic_97_only_in_420_cannot_implicitly_become_full_color(target, remove_only):
    original = _source(target)
    copy = set_y420_video_modes(original, []) if remove_only else original
    candidate = program_timing(copy, 3840, 2160, 60, method="automatic-hdtv", target=target)
    validate_draft(candidate.raw)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(original.raw, candidate.raw)
    assert not review_document(original.raw, candidate.raw)["can_activate"]


@pytest.mark.parametrize("target", ["base", "cta", "displayid"])
def test_vic_97_already_full_can_be_reencoded_on_a_discrete_display(target):
    original = _source(target, restricted=False)
    candidate = program_timing(original, 3840, 2160, 60, method="automatic-hdtv", target=target)
    validate_candidate(original.raw, candidate.raw)


@pytest.mark.parametrize("vic", [2, 3])
@pytest.mark.parametrize("target", ["base", "cta"])
def test_full_vic_retains_its_fractional_dtd_clock_pair(vic, target):
    original = _source(target, restricted=False, vic=vic)
    candidate = program_timing(original, 720, 480, 59.94, method="automatic-hdtv", target=target)
    (mode, alias), = drm_mode_aliases(candidate, inventory(candidate))
    assert (mode.signal.pixel_clock_khz, alias.pixel_clock_khz, alias.hz) == (27000, 27027, 60)
    validate_candidate(original.raw, candidate.raw)
    # Both VIC clocks were already below the unchanged horizontal minimum.
    # Encoding the 27,000 kHz DTD exposes its 27,027 kHz partner to DRM.
    assert mode.signal.h_rate_khz < alias.h_rate_khz < 32
    validate_candidate(
        set_display_range_limits(original, min_h_rate_khz=32).raw,
        set_display_range_limits(candidate, min_h_rate_khz=32).raw,
    )
    # D3.12: 27,030 kHz snaps within 5 kHz of VIC 2/3's 27,027 kHz partner and passes.
    snapped = set_detailed_timing(candidate, int(target == "base"), target=target, pixel_clock_khz=27030)
    validate_candidate(original.raw, snapped.raw)
    # Beyond 5 kHz (27,040 kHz) is still rejected as absent from the original discrete modes.
    changed = set_detailed_timing(candidate, int(target == "base"), target=target, pixel_clock_khz=27040)
    with pytest.raises(ValueError, match="absent from the original discrete display modes"):
        validate_candidate(original.raw, changed.raw)


def test_skipped_or_restricted_vic_cannot_authorize_a_full_color_dtd_partner():
    analog = _change(_document(continuous=False, extensions=[_cta(encode_cta(2, b"\x02"))]), 20, b"\0")
    candidate = program_timing(analog, 720, 480, 59.94, method="automatic-hdtv", target="base")
    with pytest.raises(ValueError, match="absent from the original discrete display modes"):
        validate_candidate(analog.raw, candidate.raw)
    limited = _change(_source("base", vic=2), 24, b"\x03")
    candidate = program_timing(set_y420_video_modes(limited, []), 720, 480, 59.94,
                               method="automatic-hdtv", target="base")
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(limited.raw, candidate.raw)


@pytest.mark.parametrize("target", ["base", "cta", "displayid"])
def test_cleared_420_list_still_protects_the_fractional_pair(target):
    original = _change(_source(target), 24, b"\x03")
    validate_candidate(original.raw, original.raw)
    cleared = set_y420_video_modes(original, [])
    candidate = program_timing(cleared, 3840, 2160, 60000 / 1001, method="automatic-hdtv", target=target)
    validate_draft(candidate.raw)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(original.raw, candidate.raw)
    assert not review_document(original.raw, candidate.raw)["can_activate"]


@pytest.mark.parametrize(("target", "index"), [("base", 1), ("cta", 0)])
def test_no_stereo_wildcard_preserves_vic_97_transport_limits(target, index):
    original = _source(target)
    cleared = set_y420_video_modes(original, [])
    candidate = program_timing(cleared, 3840, 2160, 60, method="automatic-hdtv", target=target)
    candidate = set_detailed_timing(candidate, index, target=target, stereo_mode=1)
    # A discrete full-color display already lists this exact signal.
    validate_candidate(_source(target, restricted=False).raw, candidate.raw)
    # Even a continuous range cannot upgrade the same 4:2:0-only timing.
    continuous = _change(original, 24, b"\x03")
    edited = _change(candidate, 24, b"\x03")
    validate_export(continuous.raw, edited.raw)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(continuous.raw, edited.raw)


@pytest.mark.parametrize(("target", "vic", "fields"), [
    ("base", 97, {"h_border": 1}),
    ("cta", 5, {"v_border": 1}),
    ("base", 5, {"sync_type": 2, "serrated": True}),
    ("cta", 97, {"sync_type": 1, "serrated": True, "sync_on_green": False}),
    ("base", 97, {"sync_type": 0, "serrated": True, "sync_on_green": False}),
    ("cta", 5, {"stereo_mode": 4}),
])
def test_linux_dtd_alias_can_refuse_but_never_authorize_full_color(target, vic, fields):
    original = _source(target, vic=vic)
    cleared = set_y420_video_modes(original, [])
    width, height = (1920, 1080) if vic == 5 else (3840, 2160)
    candidate = program_timing(cleared, width, height, 60, method="automatic-hdtv", interlaced=vic == 5, target=target)
    candidate = set_detailed_timing(candidate, int(target == "base"), target=target, **fields)
    # A Linux alias does not establish that the display advertised the full DTD.
    direct = _source(target, restricted=False, vic=vic)
    with pytest.raises(ValueError, match="absent from the original discrete display modes"):
        validate_candidate(direct.raw, candidate.raw)
    # Even with ample range and link capacity, the same DRM signal stays restricted.
    continuous = _change(original, 24, b"\x03")
    edited = _change(candidate, 24, b"\x03")
    validate_export(continuous.raw, edited.raw)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(continuous.raw, edited.raw)


def test_full_primary_does_not_release_a_420_only_fractional_clock():
    base = _change(_source("displayid"), 24, b"\x03")

    def add(doc, rate):
        return program_timing(doc, 3840, 2160, rate, method="automatic-hdtv", target="displayid")

    # The 594 MHz Type VII timing supplies no second clock. In this source
    # only the 4:2:0-only VIC 97 supplies the fractional rate.
    original = add(base, 60)
    validate_candidate(original.raw, original.raw)
    cleared = set_y420_video_modes(original, [])
    validate_candidate(original.raw, cleared.raw)
    candidate = add(cleared, 60000 / 1001)
    validate_export(original.raw, candidate.raw)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(original.raw, candidate.raw)

    # Independent detail at the exact partner or an ordinary VIC 107
    # (the same timings at aspect 64:27) establishes both clocks here.
    validate_candidate(add(original, 60000 / 1001).raw, candidate.raw)
    validate_candidate(add_video_mode(original, 107).raw, candidate.raw)


@pytest.mark.parametrize(("offset", "value"), [(69, 1), (70, 1), (71, 0x16)])
def test_linux_dtd_cannot_remove_the_stereo_only_requirement(offset, value):
    # A 148.4 MHz base DTD and a 148.5 MHz CTA Type VII slot share the same totals.
    # Generic DRM skips the CTA slot and ignores borders on a new 148.5 MHz DTD.
    def source(stereo):
        timing = f"22 02 134402 {4 | stereo << 5:02x} 7f07 1701 5780 2b00 3704 2c00 0380 0400"
        return _document(clock=14840, extensions=[_cta(encode_cta(7, bytes.fromhex(timing)))])

    required = source(1)
    alias = _change(_document(), offset, bytes([value]))
    validate_export(required.raw, alias.raw)
    with pytest.raises(ValueError, match="only in stereo"):
        validate_candidate(required.raw, alias.raw)
    validate_candidate(source(2).raw, alias.raw)  # Either mono or stereo is permitted.
    validate_candidate(required.raw, _change(alias, 71, b"\x1c").raw)  # Different H polarity.
    inherited = _change(required, 54, alias.raw[54:72])
    validate_candidate(inherited.raw, alias.raw)
    with pytest.raises(ValueError, match="only in stereo"):
        validate_candidate(inherited.raw, _document().raw)


@pytest.mark.parametrize(("offset", "value"), [(69, 1), (70, 1), (71, 0x16)])
def test_linux_stereo_only_dtd_cannot_become_mono_by_removing_a_border_or_changing_sync(offset, value):
    mono = _document()
    alias = _change(mono, offset, bytes([value]))
    # Bit 6 marks stereo. Generic DRM skips the timing only if bit 5 is set.
    required = _change(alias, 71, bytes([alias.raw[71] | 0x40]))
    validate_export(required.raw, mono.raw)
    validate_candidate(required.raw, required.raw)
    validate_candidate(required.raw, _change(mono, 71, b"\x1c").raw)  # Opposite H polarity.
    independent = _document(descriptor=required.raw[54:72], extensions=[_cta(encode_cta(2, b"\x10"))])
    validate_candidate(independent.raw, mono.raw)
    with pytest.raises(ValueError, match="only in stereo"):
        validate_candidate(required.raw, mono.raw)


def test_interlaced_transport_preserves_sync_polarity_and_ignores_skipped_stereo():
    source = _lookup(1, 5)
    index = _restricted_clocks(Inventory([Mode(1, "4:2:0 only", 0, 0, source, 5)]), {})
    # 540 active lines, 22 blanking lines, 2-line porch and 5-line pulse per field.
    prefix = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 01")
    assert _only_420(detailed_signal(prefix + b"\x9e"), index)
    for flags in (0x9C, 0x9A, 0xBE):
        assert not _only_420(detailed_signal(prefix + bytes([flags])), index)


def test_rb3_dtd_accepts_only_the_two_equivalent_non_stereo_flags():
    # CVT-RB3 1360 × 768 at nominal 60 Hz, 68,280 kHz with 1440 × 790 totals.
    prefix = bytes.fromhex("ac 1a 50 50 50 00 16 30 08 20 88 00 00 00 00 00 00")
    for flags in range(256):
        signal = detailed_signal(prefix + bytes([flags]))
        modes = Inventory([Mode(0, "DTD", 0, 0, signal)])
        expected = {60} if flags in (0x1A, 0x1B) else set()
        assert displayid_rb3_rates(modes) == expected, hex(flags)


@pytest.mark.parametrize(("vic", "clock", "lines"), [
    (97, 593407, 0), (97, 593410, 0), (97, 594003, 0),
    (8, 27027, 1), (23, 27000, 2), (2, 27027, 0),
])
def test_restricted_clocks_follow_cta_timing_variants_only(vic, clock, lines):
    source = _lookup(1, vic)
    inventory = Inventory([Mode(1, "4:2:0 only", 0, 0, source, vic)])
    index = _restricted_clocks(inventory, {})
    sync = list(source.sync)
    sync[2] += lines
    match = replace(source, pixel_clock_khz=clock, v_total=source.v_total + lines, sync=tuple(sync))
    assert _only_420(match, index)
    assert not _only_420(replace(match, h_total=source.h_total + 1), index)
    assert not _only_420(replace(match, pixel_clock_khz=clock + 2000), index)


@pytest.mark.parametrize("tail", ["80 01 10", "c0 04 00 01 00 02"])
def test_3d_indices_or_masks_must_address_existing_short_video_descriptors(tail):
    ordinary = encode_cta(2, bytes([16]))

    def source(bits):
        hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44 20 " + bits))
        return _document(continuous=False, extensions=[_cta(ordinary, hdmi)]).raw

    good = source("80 01 00")
    validate_candidate(good, good)
    bad = source(tail)
    with pytest.raises(ValueError, match="3D references a missing"):
        validate_draft(bad)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="3D references a missing"):
            check(good, bad)


# HDMI_Video_present, 3D_present, no optional structures or aliases.
_MANDATORY = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44 20 80 00"))


def test_hdmi_3d_probes_regular_vics_before_vendor_records_but_y420_only_in_order():
    from tests.test_cta_records import _nested

    regular = encode_cta(2, b"\x84")
    restricted = encode_cta(7, b"\x0e\x84")

    def modes(*blocks):
        doc = _document(continuous=False, extensions=blocks)
        return _drm_mandatory_3d(doc, drm_mode_projections(doc, inventory(doc)))

    shown = modes(_cta(_MANDATORY, regular))
    assert shown and {(s.width, s.height, s.hz) for s in shown} == {(1280, 720, 60)}
    assert modes(_cta(restricted, _MANDATORY)) == shown
    assert modes(_cta(_MANDATORY, restricted)) == set()
    assert modes(_nested("41 84"), _cta(_MANDATORY)) == shown
    assert modes(_nested("e2 0e 84"), _cta(_MANDATORY)) == set()
    assert modes(_cta(regular)) is None
    # The 60 Hz display already declares the standard stereo formats.
    # A newly visible one is not itself evidence of a capability increase.
    before = _document(continuous=False, extensions=[_cta(_MANDATORY, restricted)])
    after = _document(continuous=False, extensions=[_cta(restricted, _MANDATORY)])
    validate_candidate(before.raw, after.raw)
    validate_candidate(after.raw, before.raw)


@pytest.mark.parametrize(("clock", "vic"), [(14850, 17), (14850, 19), (12375, 4)])
def test_first_new_hdmi_3d_family_requires_more_than_a_continuous_2d_range(clock, vic):
    # A 50 Hz 576p timing (17) is itself outside the mandatory rasters,
    # but its presence would also promise 720p50 and 1080i50 stereo.
    source = _document(clock=clock, extensions=[_cta(_MANDATORY)])
    candidate = _document(clock=clock, extensions=[_cta(_MANDATORY, encode_cta(2, bytes([vic])))])
    validate_candidate(source.raw, source.raw)
    validate_export(source.raw, candidate.raw)
    with pytest.raises(ValueError, match="mandatory HDMI 3D"):
        validate_candidate(source.raw, candidate.raw)
    validate_candidate(candidate.raw, source.raw)


@pytest.mark.parametrize(("clock", "front", "supported"), [
    (7425, 110, True),    # Exact VIC 4.
    (7418, 110, True),    # A 10 kHz DTD within 5 kHz of the fractional clock.
    (7425, 111, False),   # Same raster and clock but different sync.
    (7375, 110, False),   # Linux rounds 59.596 Hz to 60.
    (7350, 110, True),    # Rounds to 59, so DRM does not add a stereo copy.
])
def test_linux_mandatory_stereo_keeps_exact_signal_identity(clock, front, supported):
    source = _document(extensions=[_cta(_MANDATORY)])
    dtd = bytearray.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 00 00 00 00 00 1e")
    dtd[:2] = clock.to_bytes(2, "little")
    dtd[8] = front
    candidate = _change(source, 72, dtd + source.raw[72:90])
    validate_export(source.raw, candidate.raw)
    if supported:
        validate_candidate(source.raw, candidate.raw)
    else:
        with pytest.raises(ValueError, match="mandatory HDMI 3D"):
            validate_candidate(source.raw, candidate.raw)
    # A previously exposed quirk may remain on an unrelated gamma edit.
    validate_candidate(candidate.raw, _change(candidate, 23, b"\x81").raw)


def test_linux_hdmi_3d_does_not_include_later_native_displayid_timings():
    from tests.test_displayid_records import _record, _section

    # Nonstandard 111-pixel front porch. Linux adds the native Type VII
    # after HDMI stereo, but a base DTD with the very same timing before it.
    slot = bytes.fromhex("09 22 01 04 ff04 7101 6e80 2700 cf02 1d00 0480 0400")
    section = _section(_record(0x22, slot, 2))
    source = _document(continuous=False, extensions=[_cta(_MANDATORY), section])
    dtd = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6f 28 55 00 00 00 00 00 00 1e")
    promoted = _change(source, 72, dtd + source.raw[72:90])
    assert _drm_mandatory_3d(source, drm_mode_projections(source, inventory(source))) == set()
    assert _drm_mandatory_3d(promoted, drm_mode_projections(promoted, inventory(promoted)))
    validate_export(source.raw, promoted.raw)
    with pytest.raises(ValueError, match="mandatory HDMI 3D"):
        validate_candidate(source.raw, promoted.raw)


@pytest.mark.parametrize(("tail", "earlier_nested"), [
    ("80 01 00", False),           # Individual entry.
    ("a0 02 00 01", False),        # Structure_ALL.
    ("c0 04 00 01 00 01", False),  # Structure_ALL and first SVD mask.
    ("80 01 00", True),            # Linux slot zero differs from the physical EDID order.
])
def test_hdmi_frame_packing_requires_double_clock_on_each_order(tail, earlier_nested):
    from tests.test_cta_records import _nested

    def panel(mhz, flags=tail):
        hdmi = encode_cta(3, bytes.fromhex(f"03 0c 00 10 00 00 {mhz // 5:02x} 20 {flags}"))
        blocks = [_cta(encode_cta(2, b"\x10"), hdmi)]
        if earlier_nested:
            blocks.insert(0, _nested("41 04"))
        return _document(continuous=False, extensions=blocks)

    original, low = panel(340), panel(165)
    # VIC 16 carries 148.5 MHz in 2D, 297 MHz in frame packing.
    validate_candidate(original.raw, panel(300).raw)
    for check in (validate_export, validate_candidate):
        for target in (panel(295), low):
            with pytest.raises(ValueError, match="frame packing"):
                check(original.raw, target.raw)
    validate_candidate(low.raw, _change(low, 23, b"\x81").raw)
    validate_candidate(original.raw, panel(165, "80 00").raw)


@pytest.mark.parametrize("tail", ["80 01 06", "80 02 08 10"])
def test_hdmi_top_bottom_and_side_by_side_half_do_not_double_the_clock(tail):
    def panel(cap):
        hdmi = encode_cta(3, bytes.fromhex(f"03 0c 00 10 00 00 {cap} 20 {tail}"))
        return _document(continuous=False, extensions=[_cta(encode_cta(2, b"\x10"), hdmi)])

    validate_candidate(panel("44").raw, panel("21").raw)
