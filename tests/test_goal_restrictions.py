"""Restriction goals on real declarations, including what must survive each edit."""

import pytest

from edid_wizard.diagnostics import drm_mode_projections
from edid_wizard.layout import collections, encode_cta, encode_displayid
from edid_wizard.modifier import (
    cap_refresh,
    limit_color_depth,
    program_timing,
    set_hdmi_forum_features,
    set_standard_timings,
    set_vrr_goal,
)
from edid_wizard.parser import parse_edid
from edid_wizard.parser.cta import OUI_DOLBY
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_cta_vesa import DEVICE
from tests.test_displayid_controls import _RANGE1
from tests.test_goals import _confirmed, _cta, _did
from tests.test_range_limits import _cvt_vrr
from tests.test_signal_limits_checks import DUMMY, FULL_HD, block, cta, edid, limits


@pytest.mark.parametrize(("maximum", "tail"), [(100, "22 00 00 00"), (101, "72 28 00 30")])
def test_cap_only_clears_media_refresh_when_mode_relative_vrr_would_widen_the_range(maximum, tail):
    # Losing the 120 Hz VIC leaves a CVT timing at 99.974 Hz, projected
    # as 100.012 Hz by Linux. Only the 101 Hz limit permits that fallback.
    original = _cvt_vrr(maximum, bytes.fromhex("00 ff09 9f05 63"), clock=14850, vics=(63,))
    source = set_hdmi_forum_features(
        original, allm=True, m_delta=True, cinema_vrr=True, qms=True, qms_tfr_min=True, qms_tfr_max=True,
    )
    prefix = source.cta.hf_vsdb.raw_payload[:7]
    capped = cap_refresh(source, 110)
    assert capped.cta.hf_vsdb.raw_payload == prefix + bytes.fromhex(tail)
    assert capped.displayid.raw == source.displayid.raw
    assert cap_refresh(capped, 110).raw == capped.raw
    _confirmed(source, capped, 110)

    # Explicitly turning VRR off also clears QMS and CinemaVRR, leaving ALLM and MDelta.
    off = set_vrr_goal(capped, 0, 0)
    assert off.cta.hf_vsdb.raw_payload == prefix + bytes.fromhex("22 00 00 00")
    assert (off.raw == capped.raw) is (maximum == 100)
    assert set_vrr_goal(off, 0, 0).raw == off.raw
    _confirmed(capped, off)


def test_legacy_displayid_scan_range_is_separate_from_both_amd_refresh_limits():
    # AMD v3 has a legacy maximum and an extended maximum. DisplayID 1.3
    # describes a separate scan envelope, even when the endpoints coincide.
    amd = cta("6f 1a0000 03 03 30 78 00 0000000000 7800")
    scan = _did(encode_displayid(9, 0, _RANGE1), version=0x13)
    source = parse_edid(edid(amd, scan))
    narrowed = set_vrr_goal(source, 50, 75)
    adjusted = cta("6f 1a0000 03 03 32 4b 00 0000000000 4b00")
    assert narrowed.raw == edid(adjusted, scan)
    _confirmed(source, narrowed)

    capped = cap_refresh(narrowed, 75)
    reduced = _did(encode_displayid(9, 0, _RANGE1[:11] + b"\x4b" + _RANGE1[12:]), version=0x13)
    assert capped.raw == edid(adjusted, reduced)
    assert cap_refresh(capped, 75).raw == capped.raw
    _confirmed(narrowed, capped, 75)

    off = set_vrr_goal(capped, 0, 0)
    assert off.raw == edid(cta("6f 1a0000 03 02 32 4b 00 0000000000 4b00"), reduced)
    _confirmed(capped, off)


def test_refresh_cap_preserves_a_future_cta_revision_until_its_timing_needs_editing():
    # The first CTA lists 640×480 at 85 Hz. The second lists it at 75 Hz.
    fast = bytes.fromhex("00 00 00 f7 00 0a 10").ljust(18, b"\0")
    slower = bytes.fromhex("00 00 00 fa 00 31 4f").ljust(17, b"\1") + b"\n"
    future = block(bytes([2, 4, 4, 0]) + slower)
    original = edid(_cta(dtds=[fast]), future)
    source = parse_edid(original)
    capped = cap_refresh(source, 75)
    assert capped.raw == edid(cta(), future)
    _confirmed(source, capped, 75)

    with pytest.raises(ValueError, match="Unsupported CTA revision 4"):
        cap_refresh(source, 60)
    assert source.raw == original


@pytest.mark.parametrize("with_range", [False, True])
def test_cap_rechecks_the_standard_timing_uncovered_by_a_removed_detailed_timing(with_range):
    # The detailed timing rounds to 60 Hz but exceeds a strict 60 Hz cap.
    # On a digital EDID 1.3 display Linux then uses the reduced blanking DMT.
    def baseline(maximum):
        # Leave the second slot for the DTD so the range stays in the third.
        span = limits(high=maximum, support=0) if with_range else None
        raw = edid(revision=3, timings=(FULL_HD, DUMMY), span=span)
        return set_standard_timings(parse_edid(raw), [(1280, "16:10", 60)])

    def standard_clocks(doc):
        return [(mode.signal.pixel_clock_khz, signal.pixel_clock_khz)
                for mode, signal in drm_mode_projections(doc, inventory(doc)) if mode.source == "Standard"]

    source = program_timing(baseline(75), 1280, 800, 60.1, method="cvt-rb-standard")
    assert source.base.detailed_timings[1].pixel_clock_khz == 71230
    assert standard_clocks(source) == []
    # Default nominal matching retains the 60.1 Hz timing; strict mode removes it.
    assert cap_refresh(source, 60).base.detailed_timings[1].pixel_clock_khz == 71230
    capped = cap_refresh(source, 60, strict=True)
    assert capped.raw == baseline(60).raw
    assert standard_clocks(capped) == [(83500, 71000)]
    assert cap_refresh(capped, 60, strict=True).raw == capped.raw
    if with_range:
        _confirmed(source, capped, 60, nominal=False)
    else:
        # The newly exposed 71 MHz signal fits the file's existing bounds,
        # but activation requires range evidence for this distinct timing.
        validate_export(source.raw, capped.raw)
        with pytest.raises(ValueError, match="1280×800p.*no original display range"):
            validate_candidate(source.raw, capped.raw)


def test_removing_dolby_vision_at_full_depth_preserves_every_other_cta_record(lg_g4):
    assert limit_color_depth(lg_g4, 16).raw == lg_g4.raw
    original = [row for group in collections(lg_g4) for row in group]
    dolby, = (row for row in original if row.tag == 7 and row.payload.startswith(b"\x01" + OUI_DOLBY))
    changed = limit_color_depth(lg_g4, 16, remove_dolby_vision=True)
    assert changed.base.raw == lg_g4.base.raw
    assert changed.displayid.raw == lg_g4.displayid.raw
    assert [row.wire for group in collections(changed) for row in group] == [
        row.wire for row in original if row != dolby
    ]
    assert limit_color_depth(changed, 16, remove_dolby_vision=True).raw == changed.raw
    _confirmed(lg_g4, changed)


@pytest.mark.parametrize("nested", [False, True])
def test_depth_edit_refuses_truncated_vesa_device_before_changing_input_bits(nested):
    # Truncate the VESA sample while keeping the containing lengths and checksums valid.
    device = encode_cta(7, bytes.fromhex(DEVICE)[1:-1])
    extension = _did(encode_displayid(0x81, 0, device)) if nested else _cta(device)
    original = edid(extension, interface=0xB0)
    source = parse_edid(original)
    with pytest.raises(ValueError, match="VESA Display Device requires exactly 30 bytes"):
        limit_color_depth(source, 8)
    assert source.raw == original
