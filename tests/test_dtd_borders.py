"""E-EDID A2 Table 3.21 and §3.12. Compare addressable video with the Linux DTD projection."""

from dataclasses import replace

import pytest

from edid_wizard._capabilities import check_displayid_timing
from edid_wizard._frl import dsc_fits, primary
from edid_wizard.diagnostics import drm_mode_signal
from edid_wizard.editor import edit_document, inspect_document, preview_timing
from edid_wizard.modifier import cap_refresh, move_detailed_timing, program_timing, set_detailed_timing
from edid_wizard.parser import parse_edid
from edid_wizard.parser.models import DisplayIdRange
from edid_wizard.signals import inventory
from edid_wizard.timing import calculate_cvt_rb, calculate_gtf
from edid_wizard.validation import LinkLimits, _fits_link, hdmi_vrr_ceiling, validate_candidate
from tests.test_signal_limits_checks import FULL_HD, block, clock, displayid, edid, limits, reject_both

# GTF 1.1 §7.4, 60 kHz, 1.8% per side. The source DTD supplies only the physical image size.
_PROGRESSIVE = bytes.fromhex("e0 3d 80 90 72 38 22 40 78 d0 13 00 08 22 21 20 13 1c")
_INTERLACED = bytes.fromhex("e0 3d 80 90 72 1c 22 20 78 d0 13 00 08 22 21 20 0a 9c")


@pytest.mark.parametrize(("row", "fields", "lines", "drm_lines"), [
    (_PROGRESSIVE, 1, 1152, 1114),
    (_INTERLACED, 2, 1189, 1149),
])
def test_gtf_margins_round_trip_through_base_dtd(row, fields, lines, drm_lines):
    timing = calculate_gtf(1920, 1080, h_rate_khz=60, margins=True, interlaced=fields == 2)
    document = set_detailed_timing(parse_edid(edid()), 0, **timing.as_dtd())
    assert document.raw == edid(timings=(row,))
    parsed, = document.base.detailed_timings
    mode, = inventory(document).modes
    s = mode.signal
    assert (parsed.h_total, parsed.frame_v_total) == (s.h_total, s.v_total) == (2640, lines)
    assert (s.width, s.height, s.h_blanking, s.v_blanking) == (1920, 1080, 656, drm_lines - 1080)
    assert parsed.refresh_rate == s.hz == timing.refresh_rate == 60000 * fields / lines
    assert parsed.h_rate_khz == s.h_rate_khz == 60
    drm = drm_mode_signal(document, mode)
    assert (drm.h_total, drm.v_total) == (2576, drm_lines)
    assert drm.hz == 158400000 * fields / (2576 * drm_lines)
    assert set_detailed_timing(document, 0, pixel_clock_khz=158400).raw == document.raw


@pytest.mark.parametrize("method", ["gtf", "cvt", "cvt-rb", "cvt-rb2"])
def test_replacing_bordered_timing_without_margins_matches_formula_and_preview(method):
    source = edid(timings=(_PROGRESSIVE,))
    rate = {"h_rate_khz": 60} if method == "gtf" else {"refresh_hz": 60}
    args = dict(method=method, replace_index=0, width=1920, height=1080, **rate)
    preview = preview_timing(source, {"type": "program_timing", "params": args})
    changed = program_timing(parse_edid(source), **args)
    dtd, = changed.base.detailed_timings
    assert (preview["h_border"], preview["v_border"], dtd.h_border, dtd.v_border) == (0, 0, 0, 0)
    assert preview["h_total"] == dtd.h_total
    assert preview["frame_v_total"] == dtd.frame_v_total
    assert preview["h_rate_khz"] == dtd.h_rate_khz
    if method == "gtf":
        assert (dtd.h_total, dtd.pixel_clock_khz, dtd.h_rate_khz) == (2560, 153600, 60)


def test_gtf_fixed_clock_uses_the_same_type_i_range_as_line_rate():
    doc = parse_edid(edid(displayid(version=0x12, product=3)))
    args = dict(target="displayid", method="gtf", width=15360, height=8640)
    # 21824 pixels per line at 800 kHz. Type I stores 1745920 ten-kHz ticks, minus one.
    by_line = program_timing(doc, **args, h_rate_khz=800)
    fixed = dict(args, pixel_clock_khz=17459200)
    encoded = program_timing(doc, **fixed)
    assert encoded.raw == by_line.raw
    assert encoded.displayid.data_blocks[0].payload[:3] == bytes.fromhex("ff a3 1a")

    # A clipboard can target Type I later. A committed Type VII cannot hold this clock.
    modern = parse_edid(edid(displayid()))
    op = {"type": "program_timing", "params": fixed}
    assert preview_timing(modern.raw, op)["pixel_clock_khz"] == 17459200
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        program_timing(modern, **fixed)


@pytest.mark.parametrize(("version", "tick"), [(0x12, 10), (0x20, 1)])
def test_gtf_last_displayid_clock_tick(version, tick):
    doc = parse_edid(edid(displayid(version=version)))
    args = dict(target="displayid", method="gtf", width=15360, height=8640)
    maximum = (1 << 24) * tick
    encoded = program_timing(doc, **args, pixel_clock_khz=maximum)
    assert encoded.displayid.data_blocks[0].payload[:3] == bytes.fromhex("ff ff ff")
    assert encoded.displayid.timings[0].pixel_clock_khz == maximum
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        program_timing(doc, **args, pixel_clock_khz=maximum + tick)


def test_frl_and_dsc_transmit_the_borders_as_active_pixels():
    timing = calculate_cvt_rb(3840, 2160, 35.15, margins=True)
    document = set_detailed_timing(parse_edid(edid()), 0, **timing.as_dtd())
    mode, = inventory(document).modes
    s = mode.signal
    drm = drm_mode_signal(document, mode)
    assert (s.whole_clock_khz, s.width, s.transmitted_width, s.h_blanking) == (329750, 3840, 3968, 160)
    assert (s.h_total, s.v_total, drm.h_total, drm.transmitted_width) == (4128, 2273, 4000, 3840)
    link = LinkLimits(hdmi=True, tmds_mhz=300, forum_mhz=375, frl=1, scdc=True)
    assert not _fits_link(s, link)
    assert _fits_link(drm, link)
    # Four 960-pixel slices leave both borders uncovered. Four 992s cover the line.
    assert not dsc_fits(s, 6, 4, 960, 128)
    assert primary(s, 6, 4, 960, 128) is None
    assert dsc_fits(s, 6, 4, 992, 128)
    assert primary(s, 6, 4, 992, 128) is not None


def test_base_14_borders_leave_older_and_extension_totals_and_cru_targets_alone():
    row = FULL_HD[:15] + bytes([3, 2, 0x1E])
    cta = block(bytes([2, 3, 4, 0]) + row)
    vtb = block(bytes([0x10, 1, 1, 0, 0]) + row)
    document = parse_edid(edid(cta, vtb, timings=(row,)))
    legacy = parse_edid(edid(timings=(row,), revision=3))
    base, extension, video = inventory(document).modes
    old, = inventory(legacy).modes
    assert base.signal.hz == 148500000 / (2206 * 1129)
    assert extension.signal == video.signal == old.signal == drm_mode_signal(document, base)
    for carrier in (legacy.base, document.cta, document.extension(2).decoded):
        timing, = carrier.detailed_timings
        assert (timing.h_total, timing.frame_v_total, timing.refresh_rate) == (2200, 1125, 60)
    current = inspect_document(document)
    original = inspect_document(legacy)
    timing = current["base"]["detailed_timings"][0]
    assert timing.keys() == original["base"]["detailed_timings"][0].keys()
    assert current["modes"][0]["signal"].keys() == original["modes"][0]["signal"].keys()
    assert timing["refresh_rate"] == base.signal.hz
    assert timing["edit_refresh_hz"] == 60


_EXTENSION_HEADERS = [("cta", bytes([2, 3, 4, 0])), ("vtb", bytes([0x10, 1, 1, 0, 0]))]


@pytest.mark.parametrize(("target", "header"), _EXTENSION_HEADERS)
@pytest.mark.parametrize("copy", [False, True], ids=["move", "copy"])
def test_bordered_dtd_cannot_cross_the_14_base_boundary(target, header, copy):
    # Either border alone changes the refresh. Leave space on both sides and keep the preferred DTD.
    horizontal = _PROGRESSIVE[:16] + b"\0" + _PROGRESSIVE[17:]
    vertical = _INTERLACED[:15] + b"\0" + _INTERLACED[16:]
    raw = edid(block(header + vertical), timings=(FULL_HD, horizontal))
    document = parse_edid(raw)
    reason = "bordered timing.*refresh rate would change"
    with pytest.raises(ValueError, match=reason):
        move_detailed_timing(document, 1, 1, destination_target=target, copy=copy)
    params = dict(target=target, index=0, destination_target="base", destination=1, copy=copy)
    with pytest.raises(ValueError, match="Operation 1: .*" + reason):
        edit_document(raw, [{"type": "move_detailed_timing", "extension": 1, "params": params}])
    assert document.raw == raw


@pytest.mark.parametrize(("target", "header"), _EXTENSION_HEADERS)
@pytest.mark.parametrize(("revision", "row"), [(3, _INTERLACED), (4, FULL_HD)])
def test_dtd_crosses_base_boundary_when_totals_agree(target, header, revision, row):
    original = parse_edid(edid(block(header + row), timings=(clock(118800),), revision=revision))
    timing, = original.extension(1).decoded.detailed_timings
    copied = move_detailed_timing(original, 0, 1, target=target, destination_target="base", copy=True)
    assert copied.base.raw[72:90] == row and copied.base.detailed_timings[1].refresh_rate == timing.refresh_rate
    moved = move_detailed_timing(copied, 1, 1, destination_target=target)
    assert moved.base.raw == original.base.raw
    assert moved.extension(1).decoded.detailed_timings == [timing, timing]


def test_bordered_dtd_can_stay_in_the_base_or_move_between_extensions():
    header = bytes([2, 3, 4, 0])
    empty = block(bytes([0x10, 1, 0, 0, 0]))
    original = parse_edid(edid(block(header + _PROGRESSIVE), empty, timings=(_INTERLACED,)))
    copied = move_detailed_timing(original, 0, 1, copy=True)
    assert copied.base.raw[54:90] == _INTERLACED * 2
    moved = move_detailed_timing(copied, 0, 0, target="cta", destination_target="vtb")
    assert moved.extension(2).raw == block(bytes([0x10, 1, 1, 0, 0]) + _PROGRESSIVE)
    restored = move_detailed_timing(moved, 0, 0, target="vtb", destination_target="cta")
    assert restored.raw == copied.raw


def test_refresh_cap_and_display_range_check_both_rates():
    # The 52.083 Hz wire timing is a 55.198 Hz Linux mode.
    source = parse_edid(edid(timings=(clock(118800), _PROGRESSIVE)))
    capped = cap_refresh(source, 53)
    assert capped.raw == edid(timings=(clock(118800),))
    validate_candidate(source.raw, capped.raw)
    assert cap_refresh(source, 56).raw == source.raw

    def profile(low, high):
        return edid(timings=(_PROGRESSIVE,), span=limits(low, high))

    # D3.2: 55.198 Hz matches nominal max_v=55; genuine >0.5 Hz exceedance (max_v=54) still blocks.
    reject_both(profile(50, 60), profile(53, 60), "52.083 Hz.*edited display range")
    validate_candidate(profile(50, 60), profile(50, 55))
    reject_both(profile(50, 60), profile(50, 54), "55.198 Hz.*edited display range")


def test_borders_are_active_time_for_displayid_blanking_limits_and_hdmi_fva():
    mode, = inventory(parse_edid(edid(timings=(_PROGRESSIVE,)))).modes
    span = DisplayIdRange(100000, 200000, 48, 120, min_h_blank=656, min_v_blank=34)
    check_displayid_timing(mode.signal, [span])
    for stricter in (replace(span, min_h_blank=657), replace(span, min_v_blank=35)):
        with pytest.raises(ValueError, match="outside DisplayID timing ranges"):
            check_displayid_timing(mode.signal, [stricter])
    link = LinkLimits(hdmi=True, tmds_mhz=340, negative_mvrr=True, fva=True, vrr_min=40)
    # At a factor of two, scale the 34 blank lines alone, keeping 1080 + 2 × 19 active.
    assert hdmi_vrr_ceiling(link, [mode.signal]) == 316800000 / (2640 * (1118 + 68))
