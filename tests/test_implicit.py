"""Regression checks for inferred timings observed via Linux KMS."""

import pytest

from edid_wizard._implicit import established, inferred, standard
from edid_wizard.editor import edit_document
from edid_wizard.parser import DisplayRangeLimits
from edid_wizard.signals import inventory, standard_signal


def limits(kind, data):
    return DisplayRangeLimits(24, 155, 10, 255, 1120, kind, bytes.fromhex(data))


def test_all_established_modes_have_transmission_rates(lg_g4):
    names = [m.signal for m in inventory(lg_g4).modes if m.source == "Established"]
    assert all(m.pixel_clock_khz and m.h_rate_khz for m in names)
    assert established(720, 400, 70, False).actual_refresh_hz == pytest.approx(70.081663)
    assert established(1152, 870, 75, False).v_total == 915
    assert established(640, 480, 67, False).pixel_clock_khz == 30240
    assert established(1024, 768, 87, True).interlaced
    assert established(832, 624, 75, False).h_total == 1152
    assert established(720, 400, 88, False).h_sync_width == 108
    with pytest.raises(ValueError, match="established"):
        established(1, 2, 3, False)


def test_gtf_and_cvt_inferred_clocks():
    # A 1152×864 at 60 standard timing has no matching DMT identifier.
    pair = bytes.fromhex("71 40")
    assert standard_signal(pair, 1).pixel_clock_khz == 0
    assert standard_signal(pair, 3).pixel_clock_khz == 81579
    assert standard_signal(pair, 4).pixel_clock_khz == 81768
    assert standard_signal(pair, 3).hz == pytest.approx(59.96692149)
    assert standard_signal(pair, 3).ceiling_hz == 60
    assert standard_signal(bytes.fromhex("45 40"), 3).ceiling_hz == pytest.approx(60.316541)
    assert standard_signal(b"\1\1", 3) is None


def test_secondary_gtf_is_selected_only_above_breakpoint():
    gtf2 = limits(2, "00 1a 58 58 02 80 28")
    before = standard(848, 678, 70, 3, gtf2, True)
    after = standard(1152, 864, 60, 3, gtf2, True)
    assert (before.pixel_clock_khz, before.h_sync_positive) == (55364, False)
    assert (after.pixel_clock_khz, after.h_total, after.h_sync_positive) == (84156, 1568, True)
    with pytest.raises(ValueError, match="coefficients"):
        standard(1152, 864, 60, 4, limits(2, "00 1a 00 00 00 00 00"), True)


@pytest.mark.parametrize(("coefficients", "clock", "total", "front", "sync"), [
    ("50 10 0e 00 28", 190686, 2000, 40, 160),  # K=0 leaves J=20 and zero slope.
    ("3c 00 00 80 14", 190686, 2000, 40, 160),  # M=0 with nonzero K also gives constant 20%.
    ("3c 58 02 00 50", 254756, 2672, 320, 216),  # GTF 1.1 Figure 4, C=30, J=40, K=0.
    ("2d 58 02 80 2e", 190686, 2000, 40, 160),  # (-1 * 128) / 256 truncates to 0 before adding 46.
])
def test_secondary_gtf_coefficients(coefficients, clock, total, front, sync):
    # At 95,343 Hz, 20% blanking adds 400 pixels. 40% adds 1,072 after cell rounding.
    curve = limits(2, "00 2f " + coefficients)
    for revision in (3, 4):
        mode = standard(1600, 900, 100, revision, curve, True, drm=True)
        assert (mode.pixel_clock_khz, mode.h_total) == (clock, total)
        assert (mode.h_front_porch, mode.h_sync_width) == (front, sync)
        assert (mode.v_total, mode.h_sync_positive, mode.v_sync_positive) == (953, True, False)


@pytest.mark.parametrize(("slope", "ordinary", "linux"), [
    ("8c 21", (309080, 2432, 64, 192), (309080, 2432, 64, 192)),  # M'=4294
    ("8e 21", (309080, 2432, 64, 192), (542924, 4272, 832, 344)),  # M'=4295
    ("28 23", (302980, 2384, 40, 192), (522589, 4112, 768, 328)),  # M'=4500
])
def test_secondary_gtf_drm_slope_product(slope, ordinary, linux):
    # D1 28, C'=55, 127089 Hz. At M'=4500 DRM divides 205032704 by the line frequency.
    curve = limits(2, f"00 3f 63 {slope} 80 78")
    for drm, expected in ((False, ordinary), (True, linux)):
        mode = standard(1920, 1200, 100, 4, curve, True, drm=drm)
        assert (mode.pixel_clock_khz, mode.h_total, mode.h_front_porch, mode.h_sync_width) == expected
        assert mode.v_total == 1271


def test_inferred_gtf_uses_drm_slope_product():
    curve = limits(2, "00 00 63 28 23 80 78")
    extra = next(m for m in inferred(curve, 4, True, {(1920, 1200, 100)}) if (m.width, m.height) == (1024, 576))
    assert (extra.pixel_clock_khz, extra.h_total, extra.v_total) == (72174, 2016, 597)


@pytest.mark.parametrize(("width", "height", "rate", "j2", "total", "reason"), [
    (1024, 576, 60, 198, 102400, "16-bit"),  # Clock product fits but htotal does not.
    (1920, 1200, 100, 190, 38400, "32-bit"),  # 38400 × 127089 overflows before division by 1000.
])
def test_secondary_gtf_drm_rejects_unrepresentable_output(width, height, rate, j2, total, reason):
    curve = limits(2, f"00 00 50 10 0e 00 {j2:02x}")
    assert standard(width, height, rate, 4, curve, True).h_total == total
    with pytest.raises(ValueError, match=reason):
        standard(width, height, rate, 4, curve, True, drm=True)


def test_zero_gtf_breakpoint_depends_on_revision_and_timing_source():
    curve = limits(2, "00 00 50 10 0e 00 28")
    for revision, clock, total, secondary in ((3, 208991, 2192, False), (4, 190686, 2000, True)):
        mode = standard(1600, 900, 100, revision, curve, True, drm=True)
        assert (mode.pixel_clock_khz, mode.h_total, mode.h_sync_positive) == (clock, total, secondary)
        # drm_gtf2_modes_for_range calls the secondary resolver in both revisions.
        extras = inferred(curve, revision, True, {(1600, 900, 100)})
        extra = next(m for m in extras if (m.width, m.height) == (1024, 576))
        assert (extra.pixel_clock_khz, extra.h_total, extra.h_sync_positive) == (45825, 1280, True)


def test_secondary_gtf_still_requires_usable_duty_and_blanking():
    for j2, reason in ((0, "duty cycle"), (20, "usable blanking"), (200, "duty cycle")):
        with pytest.raises(ValueError, match=reason):
            standard(1600, 900, 100, 4, limits(2, f"00 2f 50 10 0e 00 {j2:02x}"), True, drm=True)


def test_dmt_blank_and_hdtv_selection():
    cvt = limits(4, "11 00 00 f8 18 00 3c")
    assert standard(1280, 800, 60, 3, None, True).code == 0x1B
    assert standard(1280, 800, 60, 3, None, False).code == 0x1C
    assert standard(1280, 800, 60, 4, None, True).code == 0x1C
    assert standard(1280, 800, 60, 4, cvt, True).code == 0x1B
    for w, h in ((1360, 765), (1368, 769)):
        hd = standard(w, h, 60, 3, None, True)
        assert (hd.width, hd.height, hd.h_front_porch, hd.pixel_clock_khz) == (1366, 768, 65, 84963)


def test_reprogram_same_displayid_geometry_preserves_picture_aspect(lg_g4_raw):
    before = edit_document(lg_g4_raw, [
        {"type": "set_displayid_timing", "params": {"index": 0, "aspect_code": 8}},
    ])
    t = before.displayid.timings[0]
    fields = {k: getattr(t, k) for k in (
        "h_front_porch", "h_sync_width", "v_front_porch", "v_sync_width", "pixel_clock_khz",
        "h_sync_positive", "v_sync_positive",
    )}
    fields.update(h_blanking=t.h_blank, v_blanking=t.v_blank)
    after = edit_document(before.raw, [{"type": "program_timing", "params": {
        "width": t.h_active, "height": t.v_active, "method": "manual", "manual": fields,
        "target": "displayid", "replace_index": 0,
    }}])
    assert after.raw == before.raw


# M=960 gives 1024×576 a usable 8-pixel front porch at 44,106 kHz.
_USABLE_GTF = bytes.fromhex("00 11 50 c0 03 80 28")


@pytest.mark.parametrize("explicit,min_hz,mhz,control", [
    ({(1024, 576, 60)}, 24, 300, 0x04),
    ({(800, 600, 60), (1280, 480, 60)}, 24, 300, 0x04),  # Neither raster covers both axes.
    ({(1280, 720, 75)}, 61, 300, 0x07),
    ({(1024, 576, 30)}, 24, 30, 0x04),
], ids=["duplicate", "size", "vertical", "clock"])
def test_ineligible_gtf_does_not_block_dmt_inference(explicit, min_hz, mhz, control):
    span = DisplayRangeLimits(min_hz, 144, 10, 170, mhz, 2, _USABLE_GTF)
    modes = list(inferred(span, 4, True, explicit))
    assert all((m.width, m.height) != (1024, 576) for m in modes)
    assert any(m.code == control for m in modes)  # 640×480 at 60 or 85 Hz.


def test_gtf_same_size_at_another_rate_is_eligible_inside_clock_tolerance():
    # Linux allows 5,001 kHz above a non-CVT ceiling during enumeration.
    span = DisplayRangeLimits(24, 144, 10, 170, 40, 2, _USABLE_GTF)
    modes = inferred(span, 4, True, {(1024, 576, 30)})
    extra, = (m for m in modes if (m.width, m.height) == (1024, 576))
    assert (extra.pixel_clock_khz, extra.h_total, extra.v_total) == (44106, 1232, 597)
    assert (extra.h_front_porch, extra.h_sync_width) == (8, 96)
