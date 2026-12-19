"""Exact pins for clocks, cycle counts, thresholds and rounding.

Reference readings are independent v4l-utils 1.32.0 edid-decode results. The
additional numeric cases use VESA CVT 1.2 §§3.4 and 5.2–5.4 and GTF 1.1 §§7.3,
7.6. The test never calculates an expected timing with the production engine.
"""

from fractions import Fraction

import pytest

from edid_wizard.timing import (
    TimingParams,
    _v_sync_lines,
    calculate_cvt,
    calculate_cvt_rb,
    calculate_cvt_rb2,
    calculate_gtf,
    calculate_timing,
)

METHODS = ("cvt", "cvt-rb", "cvt-rb2", "gtf")
REFERENCE = {
    (1920, 1080, 60): (
        (173000, 128, 200, 328, 3, 5, 32),
        (138500, 48, 32, 80, 3, 5, 23),
        (133320, 8, 32, 40, 17, 8, 6),
        (172798, 120, 208, 328, 1, 3, 34),
    ),
    (2560, 1440, 120): (
        (661250, 224, 280, 504, 3, 5, 97),
        (497750, 48, 32, 80, 3, 5, 77),
        (483120, 8, 32, 40, 71, 8, 6),
        (660651, 216, 288, 504, 1, 3, 99),
    ),
    (3840, 2160, 60): (
        (712750, 312, 424, 736, 3, 5, 69),
        (533250, 48, 32, 80, 3, 5, 54),
        (522614, 8, 32, 40, 48, 8, 6),
        (712339, 312, 424, 736, 1, 3, 71),
    ),
    (1280, 720, 60): (
        (74500, 64, 128, 192, 3, 5, 20),
        (64000, 48, 32, 80, 3, 5, 13),
        (60465, 8, 32, 40, 7, 8, 6),
        (74481, 56, 136, 192, 1, 3, 22),
    ),
    (1920, 1200, 60): (
        (193250, 136, 200, 336, 3, 6, 36),
        (154000, 48, 32, 80, 3, 6, 26),
        (148200, 8, 32, 40, 21, 8, 6),
        (193156, 128, 208, 336, 1, 3, 38),
    ),
}


@pytest.mark.parametrize(
    "geometry,method,expected",
    [(geometry, method, row) for geometry, rows in REFERENCE.items()
     for method, row in zip(METHODS, rows, strict=True)],
)
def test_independent_decoder_reference(geometry, method, expected):
    t = calculate_timing(*geometry, method=method)
    assert (t.pixel_clock_khz, t.h_front_porch, t.h_sync_width, t.h_back_porch,
            t.v_front_porch, t.v_sync_width, t.v_back_porch) == expected
    assert (t.h_active, t.v_active) == geometry[:2]
    assert t.h_total == t.h_active + sum(expected[1:4])
    assert t.v_total == t.v_active + sum(expected[4:7])


@pytest.mark.parametrize(
    "method,w,h,hz,clock,hb,hf,hs,vb,vf,vs,ht,vt",
    [
        ("gtf", 1920, 1080, 60, 172798, 656, 120, 208, 38, 1, 3, 2576, 1118),
        ("gtf", 1920, 1080, 75, 220637, 688, 136, 208, 48, 1, 3, 2608, 1128),
        ("gtf", 1280, 1024, 60, 108883, 432, 80, 136, 36, 1, 3, 1712, 1060),
        ("gtf", 1600, 1200, 60, 160963, 560, 104, 176, 42, 1, 3, 2160, 1242),
        ("gtf", 800, 600, 60, 38216, 224, 32, 80, 22, 1, 3, 1024, 622),
        ("gtf", 1280, 720, 75, 95654, 416, 72, 136, 32, 1, 3, 1696, 752),
        ("gtf", 1920, 1200, 60, 193156, 672, 128, 208, 42, 1, 3, 2592, 1242),
        ("gtf", 1024, 768, 60, 64109, 320, 56, 104, 27, 1, 3, 1344, 795),
        ("gtf", 640, 480, 60, 23856, 160, 16, 64, 17, 1, 3, 800, 497),
        ("gtf", 1280, 720, 60, 74481, 384, 56, 136, 26, 1, 3, 1664, 746),
        ("gtf", 3840, 2160, 30, 339568, 1312, 240, 416, 37, 1, 3, 5152, 2197),
        ("gtf", 800, 600, 75, 48906, 240, 40, 80, 27, 1, 3, 1040, 627),
        ("gtf", 1024, 768, 30, 28903, 208, 8, 96, 14, 1, 3, 1232, 782),
        ("cvt", 1366, 768, 60, 84750, 416, 72, 136, 30, 3, 5, 1776, 798),
        ("cvt", 1680, 1050, 60, 146250, 560, 104, 176, 39, 3, 6, 2240, 1089),
        ("cvt", 2560, 1600, 60, 348500, 944, 192, 280, 58, 3, 6, 3504, 1658),
        ("cvt", 1024, 600, 60, 49000, 288, 40, 104, 24, 3, 10, 1312, 624),
        ("cvt", 1280, 800, 60, 83500, 400, 72, 128, 31, 3, 6, 1680, 831),
        ("cvt", 1920, 1080, 60, 173000, 656, 128, 200, 40, 3, 5, 2576, 1120),
        ("cvt", 1280, 720, 60, 74500, 384, 64, 128, 28, 3, 5, 1664, 748),
        ("cvt", 640, 480, 60, 23750, 160, 16, 64, 20, 3, 4, 800, 500),
        ("cvt", 3840, 2160, 30, 338750, 1296, 240, 408, 40, 3, 5, 5136, 2200),
        ("cvt", 1920, 1200, 60, 193250, 672, 136, 200, 45, 3, 6, 2592, 1245),
        ("cvt", 2560, 1440, 60, 312250, 928, 192, 272, 53, 3, 5, 3488, 1493),
        ("cvt", 800, 600, 75, 49000, 240, 40, 80, 29, 3, 4, 1040, 629),
        ("cvt", 1024, 768, 85, 94500, 352, 72, 104, 41, 3, 4, 1376, 809),
        ("cvt", 800, 600, 60, 38250, 224, 32, 80, 24, 3, 4, 1024, 624),
        ("cvt-rb", 1920, 1080, 60, 138500, 160, 48, 32, 31, 3, 5, 2080, 1111),
        ("cvt-rb", 1280, 720, 60, 64000, 160, 48, 32, 21, 3, 5, 1440, 741),
        ("cvt-rb", 3840, 2160, 60, 533250, 160, 48, 32, 62, 3, 5, 4000, 2222),
        ("cvt-rb", 2560, 1440, 60, 241500, 160, 48, 32, 41, 3, 5, 2720, 1481),
        ("cvt-rb", 2560, 1440, 144, 604250, 160, 48, 32, 103, 3, 5, 2720, 1543),
        ("cvt-rb", 640, 480, 24, 9250, 160, 48, 32, 14, 3, 4, 800, 494),
        ("cvt-rb2", 1920, 1080, 60, 133320, 80, 8, 32, 31, 17, 8, 2000, 1111),
        ("cvt-rb2", 3840, 2160, 60, 522614, 80, 8, 32, 62, 48, 8, 3920, 2222),
        ("cvt-rb2", 2560, 1440, 144, 586586, 80, 8, 32, 103, 89, 8, 2640, 1543),
        ("cvt-rb2", 640, 480, 60, 21384, 80, 8, 32, 15, 1, 8, 720, 495),
        ("cvt-rb2", 1920, 1080, 59.94, 133186, 80, 8, 32, 31, 17, 8, 2000, 1111),
    ],
)
def test_all_fields(method, w, h, hz, clock, hb, hf, hs, vb, vf, vs, ht, vt):
    """GTF §§7.3, 7.6 and CVT §5. Expected values include total blanking."""
    fn = {"cvt": calculate_cvt, "cvt-rb": calculate_cvt_rb, "cvt-rb2": calculate_cvt_rb2, "gtf": calculate_gtf}[method]
    result = fn(w, h, hz)
    reduced = method in ("cvt-rb", "cvt-rb2")
    assert result == TimingParams(clock, ht - hb, hb, hf, hs, h, vb, vf, vs, reduced, not reduced, False)
    assert result.h_total == ht
    assert result.v_total == vt
    assert result.h_back_porch == hb - hf - hs
    assert result.v_back_porch == vb - vf - vs
    assert result.h_sync_positive is reduced
    assert result.v_sync_positive is not reduced
    assert result.interlaced is False
    if not reduced:
        assert hb % 16 == 0 and hs % 8 == 0
        assert hf + hs == result.h_back_porch == hb // 2
    assert calculate_timing(w, h, hz, method=method) == result


@pytest.mark.parametrize(
    "width,height,sync",
    [
        (848, 480, 5), (1064, 600, 5), (1704, 960, 5), (1864, 1050, 5),
        (2128, 1200, 5), (2728, 1536, 5), (3408, 1920, 5), (4264, 2400, 5),
        (768, 480, 6), (960, 600, 6), (1224, 768, 6), (2456, 1536, 6),
        (1280, 768, 7), (1280, 1024, 7), (2048, 1536, 4), (2560, 1920, 4),
        (1920, 1440, 4), (2560, 1080, 10), (4096, 2160, 10), (5120, 2880, 5),
    ],
)
def test_vsync_boundary_by_character_cell(width, height, sync):
    assert _v_sync_lines(width, height) == sync
    assert _v_sync_lines(width - 8, height) == 10
    assert _v_sync_lines(width + 8, height) == 10


@pytest.mark.parametrize("height", [1, 480, 599, 600, 601, 768, 899, 900, 901, 1080, 1199, 1200, 1201, 1440, 2160])
def test_vsync_is_aspect_dependent_at_former_height_cutoffs(height):
    # The old height-only cutoff returned different sync widths for the same aspect.
    assert calculate_cvt(2048, height, 60).v_sync_width == 10
    if height >= 480:
        assert calculate_cvt(8 * (height // 6), height, 60).v_sync_width == 4
        assert calculate_cvt(8 * (2 * height // 9), height, 60).v_sync_width == 5


@pytest.mark.parametrize("height", [-100, -1, 0])
def test_nonpositive_height_is_rejected(height):
    with pytest.raises(ValueError, match="v_active"):
        calculate_cvt(640, height, 60)


class TestCrossMethodComparisons:
    """Compare outputs across CVT, CVT-RB, CVT-RB2, GTF to ensure they differ correctly."""

    def test_h_blanking_ordering_1920x1080(self):
        """CVT > RB > RB2 for horizontal blanking."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert cvt.h_blanking > rb.h_blanking > rb2.h_blanking
        assert cvt.h_blanking == 656
        assert rb.h_blanking == 160
        assert rb2.h_blanking == 80

    def test_pixel_clock_ordering_1920x1080(self):
        """Higher blanking -> higher pixel clock for same resolution/refresh."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert cvt.pixel_clock_khz > rb.pixel_clock_khz > rb2.pixel_clock_khz

    def test_cvt_vs_gtf_v_front_porch(self):
        """CVT uses v_front_porch=3, GTF uses v_front_porch=1."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        gtf = calculate_gtf(1920, 1080, 60.0)
        assert cvt.v_front_porch == 3
        assert gtf.v_front_porch == 1

    def test_cvt_vs_gtf_v_sync(self):
        """CVT uses resolution-dependent v_sync, GTF uses fixed 3."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        gtf = calculate_gtf(1920, 1080, 60.0)
        assert cvt.v_sync_width == 5  # 16:9
        assert gtf.v_sync_width == 3  # always 3

    def test_rb_vs_rb2_polarity_same(self):
        """Both RB and RB2 use H positive, V negative."""
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert rb.h_sync_positive is True
        assert rb.v_sync_positive is False
        assert rb2.h_sync_positive is True
        assert rb2.v_sync_positive is False

    def test_cvt_gtf_polarity_same(self):
        """Both CVT and GTF use H negative, V positive."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        gtf = calculate_gtf(1920, 1080, 60.0)
        assert cvt.h_sync_positive is False
        assert cvt.v_sync_positive is True
        assert gtf.h_sync_positive is False
        assert gtf.v_sync_positive is True

    def test_rb_h_front_porch_vs_rb2(self):
        """RB uses 48-pixel front porch, RB2 uses 8-pixel."""
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert rb.h_front_porch == 48
        assert rb2.h_front_porch == 8

    def test_all_methods_share_h_sync_width_for_rb(self):
        """Both RB and RB2 use fixed 32-pixel H sync."""
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert rb.h_sync_width == 32
        assert rb2.h_sync_width == 32


# ===================================================================
# calculate_timing dispatcher: 4 survived mutants
# ===================================================================

class TestCalculateTimingDispatcher:
    """Test that calculate_timing routes correctly to each backend."""

    def test_default_method_is_cvt_rb2(self):
        tp = calculate_timing(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == rb2.pixel_clock_khz
        assert tp.h_blanking == rb2.h_blanking == 80
        assert tp.h_front_porch == rb2.h_front_porch == 8

    def test_cvt_method(self):
        tp = calculate_timing(1920, 1080, 60.0, method="cvt")
        cvt = calculate_cvt(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == cvt.pixel_clock_khz == 173000
        assert tp.h_blanking == cvt.h_blanking == 656

    def test_cvt_rb_method(self):
        tp = calculate_timing(1920, 1080, 60.0, method="cvt-rb")
        rb = calculate_cvt_rb(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == rb.pixel_clock_khz == 138500
        assert tp.h_blanking == rb.h_blanking == 160

    def test_cvt_rb2_method(self):
        tp = calculate_timing(1920, 1080, 60.0, method="cvt-rb2")
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == rb2.pixel_clock_khz == 133320

    def test_gtf_method(self):
        tp = calculate_timing(1920, 1080, 60.0, method="gtf")
        gtf = calculate_gtf(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == gtf.pixel_clock_khz == 172798
        assert tp.h_blanking == gtf.h_blanking == 656
        assert tp.v_sync_width == 3

    def test_invalid_method_raises(self):
        with pytest.raises(ValueError, match="Unknown timing method"):
            calculate_timing(1920, 1080, 60.0, method="bogus")

    def test_invalid_method_error_message_contains_name(self):
        with pytest.raises(ValueError, match="'bogus'"):
            calculate_timing(1920, 1080, 60.0, method="bogus")

    def test_interlaced_passed_through(self):
        t = calculate_timing(1920, 1080, 60, interlaced=True)
        assert t == calculate_cvt_rb2(1920, 1080, 60, interlaced=True)
        assert t.v_total == 1113
        assert t.interlaced is True

    def test_interlaced_false_by_default(self):
        tp = calculate_timing(1920, 1080, 60.0)
        assert tp.interlaced is False

    def test_each_method_gives_different_pixel_clock(self):
        """All four methods should produce different pixel clocks for same input."""
        clocks = set()
        for method in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
            tp = calculate_timing(1920, 1080, 60.0, method=method)
            clocks.add(tp.pixel_clock_khz)
        assert len(clocks) == 4


# ===================================================================
# TimingParams properties: edge cases
# ===================================================================

class TestTimingParamsEdgeCases:
    def test_refresh_rate_zero_totals(self):
        tp = TimingParams(
            pixel_clock_khz=100, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert tp.refresh_rate == 0.0

    def test_h_rate_zero_h_total(self):
        tp = TimingParams(
            pixel_clock_khz=100, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert tp.h_rate_khz == 0.0

    def test_interlaced_doubles_refresh(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=True,
        )
        assert abs(tp.refresh_rate - 120.0) < 0.1

    def test_h_total_property(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert tp.h_total == 2200
        assert tp.v_total == 1125

    def test_refresh_rate_non_interlaced(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert abs(tp.refresh_rate - 60.0) < 0.1

    def test_h_rate_khz_value(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert abs(tp.h_rate_khz - 67.5) < 0.01


# ===================================================================
# Additional mutant-killing: intermediate formula values
# ===================================================================

@pytest.mark.parametrize(
    "fn,clock,ht,vt,hf,hs,vf,vs",
    [
        (calculate_cvt, 82_000, 2432, 1125, 64, 192, 6, 10),
        (calculate_cvt_rb, 69_250, 2080, 1113, 48, 32, 6, 10),
        (calculate_cvt_rb2, 66_780, 2000, 1113, 8, 32, 4, 16),
        (calculate_gtf, 81_642, 2432, 1119, 64, 192, 2, 6),
    ],
)
def test_interlace_1080i60_full_frame(fn, clock, ht, vt, hf, hs, vf, vs):
    """Each field contributes half a line. A DTD stores truncated per-field intervals."""
    t = fn(1920, 1080, 60, interlaced=True)
    assert t.interlaced is True
    assert (t.pixel_clock_khz, t.h_total, t.v_total) == (clock, ht, vt)
    assert (t.h_front_porch, t.h_sync_width, t.v_front_porch, t.v_sync_width) == (hf, hs, vf, vs)
    assert t.v_active == 1080
    assert abs(t.refresh_rate - 60) < 0.25
    assert t.refresh_rate == 2 * t.frame_rate
    assert t.as_dtd()["v_blanking"] == (vt - 1081) // 2


@pytest.mark.parametrize("fn", [calculate_cvt_rb, calculate_cvt_rb2])
def test_vertical_blank_strictly_exceeds_boundary(fn):
    # 23 complete blank lines occupy exactly 460 us at 50 kHz horizontal.
    # Choosing a nominal field rate of 50,000 / (768 + 23) puts the quotient
    # exactly on the boundary in CVT 1.2 §5.4 step 9.
    rate = Fraction(50_000, 791)
    assert fn(1024, 768, rate - Fraction(1, 1000)).v_blanking == 23
    assert fn(1024, 768, rate).v_blanking == 24
    assert fn(1024, 768, rate + Fraction(1, 1000)).v_blanking == 24


@pytest.mark.parametrize("fn", [calculate_cvt, calculate_gtf])
@pytest.mark.parametrize("width,height", [(640, 480), (1024, 768), (1920, 1080), (2560, 1440)])
def test_trailing_edge_of_sync_is_centered(fn, width, height):
    t = fn(width, height, 60)
    assert t.h_blanking % 16 == 0
    assert t.h_front_porch + t.h_sync_width == t.h_back_porch == t.h_blanking // 2
    assert t.h_sync_width % 8 == 0 and t.h_sync_width >= 8


@pytest.mark.parametrize("fn", [calculate_cvt, calculate_gtf, calculate_cvt_rb, calculate_cvt_rb2])
@pytest.mark.parametrize("rate", [299, 300, 300.5, 301, 360, 480])
def test_valid_high_refresh_inputs(fn, rate):
    """Actual encoding limits replace the former arbitrary 300 Hz ceiling."""
    t = fn(640, 480, rate)
    assert t.pixel_clock_khz > 0
    assert abs(t.refresh_rate - rate) < 1.0


@pytest.mark.parametrize("fn", [calculate_cvt, calculate_gtf, calculate_cvt_rb, calculate_cvt_rb2])
def test_impossible_active_period(fn):
    with pytest.raises(ValueError, match="refresh_hz"):
        fn(640, 480, 2500)


def test_gtf_degenerate_low_rate():
    """GTF §7.3 gives negative duty at 5 Hz. Reject the impossible geometry."""
    with pytest.raises(ValueError, match="refresh_hz"):
        calculate_gtf(1024, 768, 5)


def test_cvt_and_gtf_duty_floor():
    assert calculate_cvt(1024, 768, 30).h_blanking == 256
    assert calculate_gtf(1024, 768, 30).h_blanking == 208


@pytest.mark.parametrize("size", [(640, 480, 24), (800, 600, 30), (1024, 768, 60)])
def test_reduced_blanking_porches(size):
    rb1 = calculate_cvt_rb(*size)
    rb2 = calculate_cvt_rb2(*size)
    assert rb1.v_back_porch >= 7
    assert rb1.v_front_porch == 3
    assert rb2.v_back_porch == 6
    assert rb2.v_front_porch == rb2.v_blanking - 14 >= 1
    assert rb2.v_sync_width == 8


@pytest.mark.parametrize("fn", [calculate_cvt, calculate_gtf, calculate_cvt_rb, calculate_cvt_rb2])
def test_increasing_rate_shortens_period(fn):
    slow, fast = fn(2560, 1440, 60), fn(2560, 1440, 144)
    assert fast.v_blanking > slow.v_blanking
    assert fast.h_rate_khz > slow.h_rate_khz
