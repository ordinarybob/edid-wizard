"""VESA timing vectors checked from CVT 1.2 §§3.4, 5.2–5.4 and GTF 1.1 §§7.2–7.6.

https://glenwing.github.io/docs/VESA-CVT-1.2.pdf
https://glenwing.github.io/docs/VESA-GTF-1.1.pdf
"""

import math

import pytest

from edid_wizard.timing import (
    MANUAL_FIELD_TYPES,
    PRESET_METHODS,
    TIMING_METHOD_GROUPS,
    TIMING_METHODS,
    MarginTiming,
    TimingParams,
    calculate_cvt,
    calculate_cvt_rb,
    calculate_cvt_rb2,
    calculate_cvt_rb3,
    calculate_gtf,
    calculate_timing,
)


class TestTimingParams:
    def test_h_total(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert tp.h_total == 2200
        assert tp.v_total == 1125

    def test_refresh_rate(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert abs(tp.refresh_rate - 60.0) < 0.1

    def test_h_rate(self):
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45, v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert abs(tp.h_rate_khz - 67.5) < 0.1


class TestCVT:
    def test_1920x1080_60(self):
        tp = calculate_cvt(1920, 1080, 60.0)
        assert tp.h_active == 1920
        assert tp.v_active == 1080
        assert not tp.interlaced
        assert not tp.h_sync_positive  # CVT: H negative
        assert tp.v_sync_positive      # CVT: V positive
        assert abs(tp.refresh_rate - 60.0) < 1.0

    def test_1280x720_60(self):
        tp = calculate_cvt(1280, 720, 60.0)
        assert tp.h_active == 1280
        assert tp.v_active == 720
        assert tp.h_blanking > 0
        assert tp.v_blanking > 0

    def test_pixel_clock_positive(self):
        tp = calculate_cvt(3840, 2160, 30.0)
        assert tp.pixel_clock_khz > 0


class TestCVTRB:
    def test_1920x1080_60(self):
        tp = calculate_cvt_rb(1920, 1080, 60.0)
        assert tp.h_active == 1920
        assert tp.h_blanking == 160  # fixed RB blanking
        assert tp.h_front_porch == 48
        assert tp.h_sync_width == 32
        assert tp.h_sync_positive    # RB: H positive
        assert not tp.v_sync_positive  # RB: V negative
        assert abs(tp.refresh_rate - 60.0) < 1.0

    def test_2560x1440_144(self):
        tp = calculate_cvt_rb(2560, 1440, 144.0)
        assert tp.h_active == 2560
        assert tp.h_blanking == 160
        assert tp.pixel_clock_khz > 0


class TestCVTMargins:
    @pytest.mark.parametrize("calculate,clock,ht,vt,hblank,vblank", [
        (calculate_cvt, 79250, 1712, 773, 400, 29),
        (calculate_cvt_rb, 67500, 1472, 766, 160, 22),
    ])
    def test_margins_preserve_addressable_aspect(self, calculate, clock, ht, vt, hblank, vblank):
        # The 1312 by 744 raster with margins would select the wrong sync width.
        timing = calculate(1280, 720, 60, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_active, timing.v_active, timing.v_sync_width) == (1280, 720, 5)
        assert (timing.h_margin, timing.v_margin) == (16, 12)
        assert (timing.pixel_clock_khz, timing.h_total, timing.v_total) == (clock, ht, vt)
        assert (timing.h_blanking, timing.v_blanking) == (hblank, vblank)
        wire = timing.as_dtd()
        assert (wire["h_border"], wire["v_border"]) == (16, 12)
        assert (wire["h_blanking"], wire["v_blanking"]) == (hblank, vblank)

    @pytest.mark.parametrize("calculate,clock,ht,vt,vblank", [
        (calculate_cvt, 87500, 2512, 1163, 23),
        (calculate_cvt_rb, 73750, 2144, 1149, 16),
    ])
    def test_interlaced_margins_floor_per_field(self, calculate, clock, ht, vt, vblank):
        timing = calculate(1920, 1080, 60, interlaced=True, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_margin, timing.v_margin, timing.v_blanking) == (32, 18, 2 * vblank + 1)
        assert (timing.pixel_clock_khz, timing.h_total, timing.v_total) == (clock, ht, vt)
        wire = timing.as_dtd()
        assert (wire["v_active"], wire["v_border"], wire["v_blanking"]) == (540, 9, vblank)
        assert (wire["v_front_porch"], wire["v_sync_width"]) == (3, 5)

    def test_round_addressable_width_before_margin(self):
        # The unrounded width would give 16 margin pixels on each side.
        timing = calculate_cvt(895, 500, 60, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_active, timing.h_margin, timing.v_margin) == (888, 8, 9)

    @pytest.mark.parametrize("method", ["cvt-rb2", "cvt-standard", "cvt-rb-standard", "gtf-standard"])
    def test_margin_option_requires_a_supported_direct_method(self, method):
        with pytest.raises(ValueError, match="Margins"):
            calculate_timing(1920, 1080, 60, method=method, margins=True)


class TestCVTRB2:
    def test_interlaced_rb2_and_rb3_rejected_with_suggestion(self):
        # CVT-RB2 interlaced remains supported for standards/timing/formulas.csv vector parity.
        rb2_i = calculate_timing(1920, 1080, 60, method="cvt-rb2", interlaced=True)
        assert rb2_i.interlaced is True
        with pytest.raises(ValueError, match=r"progressive.*cvt.*automatic-hdtv"):
            calculate_timing(1920, 1080, 60, method="cvt-rb3", interlaced=True)

    def test_1920x1080_60(self):
        tp = calculate_cvt_rb2(1920, 1080, 60.0)
        assert tp.h_active == 1920
        assert tp.h_blanking == 80  # fixed RB2 blanking
        assert tp.h_front_porch == 8
        assert tp.h_sync_width == 32
        assert abs(tp.refresh_rate - 60.0) < 1.0

    def test_3840x2160_60(self):
        tp = calculate_cvt_rb2(3840, 2160, 60.0)
        assert tp.h_active == 3840
        assert tp.v_active == 2160
        assert tp.pixel_clock_khz > 0

    def test_blanking_smaller_than_cvt(self):
        """CVT-RB2 should use less blanking than standard CVT."""
        cvt = calculate_cvt(1920, 1080, 60.0)
        rb2 = calculate_cvt_rb2(1920, 1080, 60.0)
        assert rb2.h_blanking < cvt.h_blanking


class TestGTF:
    def test_1024x768_60(self):
        tp = calculate_gtf(1024, 768, 60.0)
        assert tp.h_active == 1024
        assert tp.v_active == 768
        assert not tp.h_sync_positive  # GTF: H negative
        assert tp.v_sync_positive      # GTF: V positive
        assert abs(tp.refresh_rate - 60.0) < 1.0

    def test_v_sync_is_3(self):
        """GTF always uses 3-line V sync."""
        tp = calculate_gtf(1920, 1080, 60.0)
        assert tp.v_sync_width == 3

    def test_line_rate_and_clock_inputs(self):
        # 67.08 kHz is the line rate of the unrounded 1920x1080 GTF modeline.
        line = calculate_gtf(1920, 1080, h_rate_khz=67.08)
        assert line == calculate_gtf(1920, 1080, 60)
        assert line.pixel_clock_khz == 172798
        fixed = calculate_gtf(1920, 1080, pixel_clock_khz=172800)
        assert (fixed.h_total, fixed.v_total, fixed.pixel_clock_khz) == (2576, 1118, 172800)
        assert fixed.as_displayid(7)["pixel_clock_khz"] == 172800

    @pytest.mark.parametrize("clock,blank", [(52271, 288), (52272, 304), (52273, 304)])
    def test_clock_double_cell_boundary(self, clock, blank):
        # At 52.272 MHz the ideal total is exactly 1320. A blank of 18.5 double cells rounds up.
        result = calculate_gtf(1024, 768, pixel_clock_khz=clock)
        assert result.pixel_clock_khz == clock
        assert (result.h_blanking, result.v_blanking) == (blank, 23)

    def test_line_rate_holds_input_through_rounding(self):
        # 550 us at 30 kHz is exactly 16.5 lines. Margins round per field.
        timing = calculate_gtf(1024, 768, h_rate_khz=30, interlaced=True, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_margin, timing.v_margin, timing.v_blanking) == (16, 14, 37)
        assert (timing.h_total, timing.v_total, timing.pixel_clock_khz) == (1328, 833, 39840)
        assert timing.h_rate_khz == 30
        assert timing.refresh_rate == pytest.approx(60000 / 833)

    def test_margin_half_cells_and_half_lines_round_up(self):
        timing = calculate_gtf(2000, 1250, h_rate_khz=45, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_margin, timing.v_margin) == (40, 23)
        assert (timing.h_active, timing.v_active, timing.h_total, timing.v_total) == (2000, 1250, 2720, 1322)
        assert (timing.h_front_porch, timing.h_sync_width, timing.h_back_porch) == (104, 216, 320)
        assert (timing.v_front_porch, timing.v_sync_width, timing.v_back_porch) == (1, 3, 22)
        assert timing.pixel_clock_khz == 122400

    @pytest.mark.parametrize("interlaced,clock,ht,vt,vm", [
        (False, 185490, 2672, 1157, 19), (True, 88050, 2528, 1161, 20),
    ])
    def test_margins_at_requested_field_rate(self, interlaced, clock, ht, vt, vm):
        timing = calculate_gtf(1920, 1080, 60, interlaced=interlaced, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.pixel_clock_khz, timing.h_total, timing.v_total) == (clock, ht, vt)
        assert (timing.h_margin, timing.v_margin) == (32, vm)
        assert timing.refresh_rate == pytest.approx(60, abs=0.001)

    def test_margins_are_encoded_separately_per_field(self):
        from edid_wizard.modifier.dtd import _encode_dtd

        timing = calculate_gtf(1920, 1080, pixel_clock_khz=74250, interlaced=True, margins=True)
        assert isinstance(timing, MarginTiming)
        assert (timing.h_margin, timing.v_margin, timing.h_total, timing.v_total) == (32, 20, 2464, 1157)
        assert (timing.v_front_porch, timing.v_sync_width, timing.v_blanking) == (2, 6, 37)
        assert _encode_dtd(**timing.as_dtd()) == bytes.fromhex(
            "01 1d 80 e0 71 1c 12 20 28 c8 13 00 00 00 00 20 0a 9c"
        )

    def test_margin_conversion_refuses_lost_precision(self):
        from dataclasses import replace

        timing = calculate_gtf(1920, 1080, pixel_clock_khz=74250, interlaced=True, margins=True)
        assert isinstance(timing, MarginTiming)
        with pytest.raises(ValueError, match="10 kHz"):
            replace(timing, pixel_clock_khz=74251).as_dtd()
        with pytest.raises(ValueError, match="even"):
            replace(timing, v_margin=19).as_dtd()
        with pytest.raises(ValueError, match="h_border"):
            replace(timing, h_margin=256).as_dtd()
        with pytest.raises(ValueError, match="v_border"):
            replace(timing, v_margin=512).as_dtd()
        for kind in (1, 7):
            with pytest.raises(ValueError, match="margins"):
                timing.as_displayid(kind)

    @pytest.mark.parametrize("options", [
        {}, {"refresh_hz": 60, "h_rate_khz": 67}, {"h_rate_khz": 60, "pixel_clock_khz": 165000},
        {"refresh_hz": 60, "pixel_clock_khz": 165000}, {"h_rate_khz": True}, {"h_rate_khz": 10},
        {"pixel_clock_khz": 1}, {"pixel_clock_khz": 0}, {"pixel_clock_khz": 65000.5},
        {"h_rate_khz": 60, "interlaced": 1}, {"refresh_hz": 60, "margins": 1},
    ])
    def test_invalid_inputs(self, options):
        with pytest.raises(ValueError):
            calculate_gtf(1920, 1080, **options)

    def test_invalid_inverse_geometry(self):
        with pytest.raises(ValueError, match="character-cell"):
            calculate_gtf(3, 768, h_rate_khz=45)
        with pytest.raises(ValueError, match="even"):
            calculate_gtf(1024, 769, pixel_clock_khz=65000, interlaced=True)


class TestPixelClockQuantization:
    """Table 5-4 specifies the finer RB2 clock step."""

    @pytest.mark.parametrize("fn,step", [(calculate_cvt, 250), (calculate_cvt_rb, 250), (calculate_cvt_rb2, 1)])
    @pytest.mark.parametrize(
        "h,v,r",
        [(1920, 1080, 60), (1280, 720, 60), (2560, 1440, 60), (3840, 2160, 30), (800, 600, 60), (1024, 768, 75)],
    )
    def test_quantized_clock(self, fn, step, h, v, r):
        tp = fn(h, v, r)
        assert tp.pixel_clock_khz % step == 0
        if fn is calculate_cvt:
            raw = tp.h_total * (v + 3) * 1000 / (1_000_000 / r - 550)
        else:
            raw = tp.h_total * tp.v_total * r / 1000
        assert 0 <= raw - tp.pixel_clock_khz < step

    def test_cvt_rb2_1920x1080_60_known_value(self):
        """Known spec-conformant pixel clock for CVT-RB2 1920x1080@60."""
        tp = calculate_cvt_rb2(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == 133_320
        assert (tp.h_total, tp.v_total) == (2000, 1111)

    def test_cvt_rb_1920x1080_60_known_value(self):
        """CVT-RB: h_total=2080; rounded down to 0.25 MHz."""
        tp = calculate_cvt_rb(1920, 1080, 60.0)
        assert tp.pixel_clock_khz == 138_500

    def test_cvt_standard_800x600_60_known_value(self):
        """CVT standard 800x600@60 yields 38.25 MHz after 0.25 MHz quantization."""
        tp = calculate_cvt(800, 600, 60.0)
        assert tp.pixel_clock_khz == 38_250

    def test_round_down_not_round_nearest(self):
        # 3840 x 2160 at 59.94 has a fractional RB2 clock above half a tick.
        tp = calculate_cvt_rb2(3840, 2160, 59.94)
        raw = tp.h_total * tp.v_total * 59.94 / 1000
        assert tp.pixel_clock_khz == math.floor(raw)
        assert raw - tp.pixel_clock_khz > 0.5

    def test_boundary_just_above_step(self):
        tp = calculate_cvt_rb2(1920, 1080, 60.0001)
        assert tp.pixel_clock_khz == 133_320
        assert calculate_cvt_rb2(1920, 1080, 59.9999).pixel_clock_khz == 133_319


class TestDispatcher:
    @pytest.mark.parametrize("inputs,raw,coarse", [
        ({"refresh_hz": 60.008}, 185515, 185510),  # 185514.972032 kHz
        ({"h_rate_khz": 60.017}, 158445, 158440),  # 158444.88 kHz
    ])
    def test_gtf_quantizes_the_exact_clock_only_once(self, inputs, raw, coarse):
        args = dict(method="gtf", margins=True, **inputs)
        assert calculate_timing(1920, 1080, **args).pixel_clock_khz == raw
        assert calculate_timing(1920, 1080, dtd=True, **args).pixel_clock_khz == coarse
        assert calculate_timing(1920, 1080, clock_step_khz=10, **args).pixel_clock_khz == coarse

    def test_gtf_destination_precision_with_margins(self):
        raw = calculate_gtf(1024, 768, h_rate_khz=30.005, margins=True)
        assert raw.pixel_clock_khz == 39847
        with pytest.raises(ValueError, match="10 kHz"):
            raw.as_dtd()
        dtd = calculate_timing(1024, 768, method="gtf", h_rate_khz=30.005, margins=True, dtd=True)
        assert isinstance(dtd, MarginTiming)
        assert dtd.as_dtd()["pixel_clock_khz"] == 39850
        with pytest.raises(ValueError, match="multiple of 10 kHz"):
            calculate_timing(1024, 768, method="gtf", pixel_clock_khz=39847, margins=True, dtd=True)

    def test_valid_methods(self):
        for method in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
            tp = calculate_timing(1920, 1080, 60.0, method=method)
            assert tp.h_active == 1920

    def test_default_is_cvt_rb2(self):
        tp = calculate_timing(1920, 1080, 60.0)
        assert tp.h_blanking == 80  # CVT-RB2

    def test_invalid_method(self):
        with pytest.raises(ValueError, match="Unknown timing method"):
            calculate_timing(1920, 1080, 60.0, method="invalid")

    def test_interlaced_field_rate(self):
        timing = calculate_timing(1920, 1080, 60, method="automatic-hdtv", interlaced=True)
        assert timing.interlaced
        assert timing.frame_rate == 30
        assert timing.refresh_rate == 60
        assert timing.v_total == 1125


class TestCVTRBSpecFixedValues:
    """VESA CVT 1.2 Tables 3-2 and 5-4 distinguish the RB1 and RB2 rules."""

    @pytest.mark.parametrize(
        "h_active,v_active,refresh",
        [
            (1280, 720, 60.0),
            (1920, 1080, 60.0),
            (1920, 1080, 144.0),
            (2560, 1440, 60.0),
            (3840, 2160, 60.0),
            (3840, 2160, 30.0),
            (1024, 768, 75.0),
        ],
    )
    def test_cvt_rb1_vsync_by_aspect(self, h_active, v_active, refresh):
        tp = calculate_cvt_rb(h_active, v_active, refresh)
        assert tp.v_sync_width == (4 if (h_active, v_active) == (1024, 768) else 5)

    @pytest.mark.parametrize(
        "h_active,v_active,refresh",
        [
            (1280, 720, 60.0),
            (1920, 1080, 60.0),
            (1920, 1080, 144.0),
            (2560, 1440, 60.0),
            (3840, 2160, 60.0),
            (3840, 2160, 30.0),
            (1024, 768, 75.0),
        ],
    )
    def test_cvt_rb2_vsync_always_8(self, h_active, v_active, refresh):
        tp = calculate_cvt_rb2(h_active, v_active, refresh)
        assert tp.v_sync_width == 8

    @pytest.mark.parametrize(
        "h_active,v_active,refresh",
        [
            (1280, 720, 60.0),
            (1920, 1080, 60.0),
            (1920, 1080, 144.0),
            (2560, 1440, 60.0),
            (3840, 2160, 60.0),
            (3840, 2160, 30.0),
            (1024, 768, 75.0),
        ],
    )
    def test_cvt_rb2_fixed_back_porch(self, h_active, v_active, refresh):
        tp = calculate_cvt_rb2(h_active, v_active, refresh)
        assert tp.v_front_porch == tp.v_blanking - 14
        assert tp.v_back_porch == 6


class TestP37HSyncFloor:
    """P3.7: H sync width must be FLOORED (not rounded) to the 8-pixel
    character cell per VESA CVT 1.2.
    """

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb2, calculate_gtf],
    )
    @pytest.mark.parametrize(
        "h,v,r",
        [(1920, 1080, 60.0), (1280, 720, 60.0), (2560, 1440, 60.0)],
    )
    def test_h_sync_is_multiple_of_8_and_floored(self, fn, h, v, r):
        tp = fn(h, v, r)
        # Always a multiple of 8 (char cell quantization).
        assert tp.h_sync_width % 8 == 0
        if fn is calculate_gtf:
            assert tp.h_sync_width == math.floor(tp.h_total / 100 + 0.5) * 8
        elif fn is calculate_cvt_rb2:
            assert tp.h_sync_width == 32
        else:
            assert tp.h_sync_width == tp.h_total // 100 * 8

    def test_floor_differs_from_round_case(self):
        """Pick a case where round() and floor() of 0.08*h_total/8 differ.

        For h_total H, 0.08*H/8 = H/100. Round vs floor differ when the
        fractional part is >= 0.5. Use calculate_cvt (which computes h_sync,
        unlike RB1/RB2 which hardcode it).
        """
        # 1920x1080@60 CVT standard: h_blanking computed; h_total ends up
        # such that 0.08*h_total/8 has a non-trivial fractional part.
        tp = calculate_cvt(1920, 1080, 60.0)
        expected_floor = math.floor(0.08 * tp.h_total / 8) * 8
        expected_floor = max(expected_floor, 8)
        assert tp.h_sync_width == expected_floor
        # And the floor value is strictly <= the unfloored 0.08*h_total.
        assert tp.h_sync_width <= 0.08 * tp.h_total


class TestP37VBackPorchMin:
    """CVT 1.2 §3.4 sets seven lines for CRT/RB1 and six for RB2."""

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2],
    )
    @pytest.mark.parametrize(
        "h,v,r",
        [
            (1920, 1080, 60.0),
            (1280, 720, 60.0),
            (3840, 2160, 60.0),
            (1024, 768, 75.0),
        ],
    )
    def test_minimum_v_back_porch(self, fn, h, v, r):
        tp = fn(h, v, r)
        v_back_porch = tp.v_blanking - tp.v_front_porch - tp.v_sync_width
        minimum = 6 if fn is calculate_cvt_rb2 else 7
        assert v_back_porch >= minimum


class TestInterlaced:
    @pytest.mark.parametrize("fn", [calculate_cvt, calculate_cvt_rb, calculate_gtf])
    def test_interlaced_field_counts(self, fn):
        t = fn(1920, 1080, 60, interlaced=True)
        raw = t.as_dtd()
        assert t.v_active == 1080 and raw["v_active"] == 540
        assert raw["v_blanking"] * 2 + 1 == t.v_blanking
        assert raw["v_front_porch"] * 2 == t.v_front_porch
        assert raw["v_sync_width"] * 2 == t.v_sync_width
        assert abs(t.refresh_rate - 60) < 0.25
        with pytest.raises(ValueError, match="even"):
            fn(1920, 1079, 60, interlaced=True)


class TestP37InputValidation:
    """P3.7: CVT-family input validation."""

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_h_active_zero_raises(self, fn):
        with pytest.raises(ValueError, match="h_active"):
            fn(0, 1080, 60.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_h_active_negative_raises(self, fn):
        with pytest.raises(ValueError, match="h_active"):
            fn(-100, 1080, 60.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_v_active_zero_raises(self, fn):
        with pytest.raises(ValueError, match="v_active"):
            fn(1920, 0, 60.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_v_active_negative_raises(self, fn):
        with pytest.raises(ValueError, match="v_active"):
            fn(1920, -1, 60.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_refresh_zero_raises(self, fn):
        with pytest.raises(ValueError, match="refresh_hz"):
            fn(1920, 1080, 0.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_refresh_negative_raises(self, fn):
        with pytest.raises(ValueError, match="refresh_hz"):
            fn(1920, 1080, -60.0)

    @pytest.mark.parametrize(
        "fn", [calculate_cvt, calculate_cvt_rb, calculate_cvt_rb2, calculate_gtf],
    )
    def test_refresh_too_high_raises(self, fn):
        with pytest.raises(ValueError, match="refresh_hz"):
            fn(1920, 1080, 3000.0)


# ---------------------------------------------------------------------------
# M3.D: Mutation-survivor pins
# ---------------------------------------------------------------------------

class TestCalculateGtfExact:
    """M3.D: GTF — pin every relevant byte for multiple standard cases.

    Each row pins (pixel_clock_khz, h_blanking, h_front_porch, h_sync_width,
    v_blanking, v_front_porch, v_sync_width, h_total, v_total) so that any
    arithmetic mutation (+/-, *//, constant swap, rounding direction) within
    calculate_gtf is caught by at least one field.
    """

    @pytest.mark.parametrize(
        "h,v,r,pclk,hb,hfp,hsw,vb,vfp,vsw,htot,vtot",
        [
            (1920, 1080, 60, 172798, 656, 120, 208, 38, 1, 3, 2576, 1118),
            (1280, 1024, 60, 108883, 432, 80, 136, 36, 1, 3, 1712, 1060),
            (1600, 1200, 60, 160963, 560, 104, 176, 42, 1, 3, 2160, 1242),
            (800, 600, 60, 38216, 224, 32, 80, 22, 1, 3, 1024, 622),
            (1280, 720, 75, 95654, 416, 72, 136, 32, 1, 3, 1696, 752),
            (1920, 1200, 60, 193156, 672, 128, 208, 42, 1, 3, 2592, 1242),
        ],
    )
    def test_exact_fields(
        self, h, v, r, pclk, hb, hfp, hsw, vb, vfp, vsw, htot, vtot,
    ):
        tp = calculate_gtf(h, v, r)
        assert tp.pixel_clock_khz == pclk
        assert tp.h_active == h
        assert tp.v_active == v
        assert tp.h_blanking == hb
        assert tp.h_front_porch == hfp
        assert tp.h_sync_width == hsw
        assert tp.v_blanking == vb
        assert tp.v_front_porch == vfp
        assert tp.v_sync_width == vsw
        assert tp.h_total == htot
        assert tp.v_total == vtot
        # Polarity (GTF: H negative, V positive)
        assert tp.h_sync_positive is False
        assert tp.v_sync_positive is True
        assert tp.interlaced is False

    def test_gtf_pclk_uses_round_not_floor(self):
        """GTF pixel clock uses round(), unlike CVT-family which floors to
        250 kHz. Pin the exact rounded value for 800x600@60 to kill mutations
        that swap round() for int()/floor()/ceil()."""
        tp = calculate_gtf(800, 600, 60.0)
        # raw clock for 800x600@60: 1024 * 622 * 60 / 1000 = 38215.68 -> 38216
        assert tp.pixel_clock_khz == 38216

    def test_gtf_v_back_porch_no_min6_clamp(self):
        """Default GTF computes the vertical back porch from the estimated line period.
        v_back_porch for 1920x1080@60 GTF = v_blanking - vfp - vsw = 38-1-3 = 34."""
        tp = calculate_gtf(1920, 1080, 60.0)
        assert tp.v_blanking - tp.v_front_porch - tp.v_sync_width == 34


class TestCalculateCvtAdditionalCoverage:
    """M3.D: Additional CVT exact pins (resolutions not yet covered).

    Targets remaining survivors in h_period estimate, v_back_porch formula,
    h_total, ideal_duty_cycle, and pixel-clock quantization arithmetic.
    """

    @pytest.mark.parametrize(
        "h,v,r,pclk,hb,hfp,hsw,vb,vfp,vsw,htot,vtot",
        [
            (1366, 768, 60, 84750, 416, 72, 136, 30, 3, 5, 1776, 798),
            (1680, 1050, 60, 146250, 560, 104, 176, 39, 3, 6, 2240, 1089),
            (2560, 1600, 60, 348500, 944, 192, 280, 58, 3, 6, 3504, 1658),
            (1024, 600, 60, 49000, 288, 40, 104, 24, 3, 10, 1312, 624),
            (1280, 800, 60, 83500, 400, 72, 128, 31, 3, 6, 1680, 831),
        ],
    )
    def test_exact_fields(
        self, h, v, r, pclk, hb, hfp, hsw, vb, vfp, vsw, htot, vtot,
    ):
        tp = calculate_cvt(h, v, r)
        assert tp.pixel_clock_khz == pclk
        assert tp.h_blanking == hb
        assert tp.h_front_porch == hfp
        assert tp.h_sync_width == hsw
        assert tp.v_blanking == vb
        assert tp.v_front_porch == vfp
        assert tp.v_sync_width == vsw
        assert tp.h_total == htot
        assert tp.v_total == vtot
        # CVT polarity invariants
        assert tp.h_sync_positive is False
        assert tp.v_sync_positive is True

    def test_h_total_equals_h_active_plus_h_blanking(self):
        """Pin the h_total = h_active + h_blanking identity (kills mutations
        on the addition operator in the @property)."""
        tp = calculate_cvt(1366, 768, 60.0)
        assert tp.h_total == tp.h_active + tp.h_blanking
        assert tp.h_total == 1776

    def test_v_total_equals_v_active_plus_v_blanking(self):
        tp = calculate_cvt(1366, 768, 60.0)
        assert tp.v_total == tp.v_active + tp.v_blanking
        assert tp.v_total == 798

    def test_pixel_clock_floored_quarter_mhz_arbitrary(self):
        """Pin that pixel_clock is divisible by 250 AND strictly below
        the raw, by checking a non-round-resolution case (1366x768)."""
        tp = calculate_cvt(1366, 768, 60.0)
        raw_khz = tp.h_total * 1000 * (768 + 3) / (1_000_000 / 60 - 550)
        assert tp.pixel_clock_khz % 250 == 0
        assert tp.pixel_clock_khz <= raw_khz
        # Within one quantization step.
        assert raw_khz - tp.pixel_clock_khz < 250

    def test_cvt_rb_v_back_porch_clamped_to_6_when_tiny(self):
        """CVT-RB at high refresh: ensure v_back_porch clamp >= 6."""
        tp = calculate_cvt_rb(1920, 1080, 60.0)
        v_bp = tp.v_blanking - tp.v_front_porch - tp.v_sync_width
        assert v_bp >= 6

    def test_cvt_rb2_v_back_porch_clamped_to_6_when_tiny(self):
        """CVT-RB2 also clamps v_back_porch >= 6 lines."""
        tp = calculate_cvt_rb2(640, 480, 60.0)
        v_bp = tp.v_blanking - tp.v_front_porch - tp.v_sync_width
        assert v_bp >= 6


class TestRefreshRateExact:
    """M3.D: TimingParams.refresh_rate formula = pclk * 1000 / (h_total *
    v_total) * fields. Pin specific outputs to kill mutations of the *,
    /, and fields-factor branches.
    """

    @pytest.mark.parametrize(
        "pclk,h_blank,v_blank,intl,expected",
        [
            # (pixel_clock_khz, h_total_as_h_blanking, v_total_as_v_blanking,
            #  interlaced, expected_refresh)
            (148500, 2200, 1125, False, 60.0),
            (74250, 1650, 750, False, 60.0),
            (162000, 2160, 1250, False, 60.0),
            (148500, 2200, 1125, True, 120.0),
        ],
    )
    def test_exact_integer_refresh(self, pclk, h_blank, v_blank, intl, expected):
        # h_active=0 so h_total == h_blank; same for v.
        tp = TimingParams(
            pixel_clock_khz=pclk, h_active=0, h_blanking=h_blank,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=v_blank, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=intl,
        )
        assert tp.refresh_rate == expected

    def test_vga_25175(self):
        """VGA 640x480@59.94 — known historical pclk 25.175 MHz, ht=800, vt=525."""
        tp = TimingParams(
            pixel_clock_khz=25175, h_active=0, h_blanking=800,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=525, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert abs(tp.refresh_rate - 59.94047619047619) < 1e-9

    def test_svga_40mhz_60hz(self):
        """SVGA 800x600@60 — pclk 40MHz, ht=1056, vt=628."""
        tp = TimingParams(
            pixel_clock_khz=40000, h_active=0, h_blanking=1056,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=628, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        # 40000 * 1000 / (1056 * 628) ≈ 60.3165...
        assert abs(tp.refresh_rate - 60.31654120826095) < 1e-9

    def test_rb2_1920x1080_exact_refresh(self):
        tp = calculate_cvt_rb2(1920, 1080, 60)
        assert tp.refresh_rate == 60
        assert tp.h_rate_khz == 66.66

    def test_h_rate_khz_pins(self):
        """h_rate_khz = pixel_clock_khz / h_total (no fields multiplier)."""
        tp = TimingParams(
            pixel_clock_khz=148500, h_active=0, h_blanking=2200,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=1125, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        assert tp.h_rate_khz == 67.5  # 148500 / 2200
        # Independent of interlaced flag
        tp_i = TimingParams(
            pixel_clock_khz=148500, h_active=0, h_blanking=2200,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=1125, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True, interlaced=True,
        )
        assert tp_i.h_rate_khz == 67.5

    def test_interlaced_doubles_refresh_exact(self):
        """fields multiplier = 2 when interlaced, 1 otherwise."""
        kwargs = dict(
            pixel_clock_khz=148500, h_active=0, h_blanking=2200,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=1125, v_front_porch=0, v_sync_width=0,
            h_sync_positive=True, v_sync_positive=True,
        )
        prog = TimingParams(interlaced=False, **kwargs)
        intl = TimingParams(interlaced=True, **kwargs)
        assert intl.refresh_rate == 2 * prog.refresh_rate
        assert prog.refresh_rate == 60.0
        assert intl.refresh_rate == 120.0


class TestVSyncLinesExact:
    """VESA CVT 1.2 Table 3-2 and the sample formats in §4."""

    @pytest.mark.parametrize(
        "h,v,lines",
        [
            (640, 480, 4), (800, 600, 4), (1280, 720, 5), (1024, 768, 4),
            (1360, 768, 5), (1280, 768, 7), (1600, 900, 5), (1280, 1024, 7),
            (1920, 1080, 5), (1920, 1200, 6), (2560, 1440, 5), (2560, 1600, 6),
            (3840, 2160, 5), (7680, 4320, 5), (1024, 600, 10), (3440, 1440, 10),
        ],
    )
    def test_aspect_selects_pulse(self, h, v, lines):
        assert calculate_cvt(h, v, 60).v_sync_width == lines
        assert calculate_cvt_rb(h, v, 60).v_sync_width == lines
        assert calculate_cvt_rb2(h, v, 60).v_sync_width == 8
        assert calculate_gtf(h, v, 60).v_sync_width == 3


class TestStage3ATimingContracts:
    def test_cvt_rb3_method_and_groups(self):
        assert TIMING_METHODS["cvt-rb3"] == "VESA CVT-RB3"
        assert "cvt-rb3" in PRESET_METHODS
        grouped = [name for _, items in TIMING_METHOD_GROUPS for name in items]
        assert len(grouped) == len(set(grouped)) == len(TIMING_METHODS)
        assert set(grouped) == set(TIMING_METHODS)
        assert calculate_timing(2560, 1440, 144, method="cvt-rb3") == calculate_cvt_rb3(2560, 1440, 144)

    def test_zero_front_porch_allowed_for_dtd_and_rejected_for_displayid(self):
        manual = {
            "h_front_porch": 0, "h_sync_width": 44, "h_sync_positive": True, "h_blanking": 280,
            "v_front_porch": 0, "v_sync_width": 5, "v_sync_positive": True, "v_blanking": 45,
        }
        timing = calculate_timing(1920, 1080, 60, method="manual", manual=manual, dtd=True)
        wire = timing.as_dtd()
        assert (wire["h_front_porch"], wire["v_front_porch"]) == (0, 0)
        assert (timing.h_back_porch, timing.v_back_porch) == (236, 40)
        for kind in (1, 7):
            with pytest.raises(ValueError, match=r"Horizontal front porch \(h_front_porch\)=0"):
                timing.as_displayid(kind)
        with pytest.raises(ValueError, match=r"Horizontal sync width \(h_sync_width\)=0"):
            calculate_timing(1920, 1080, 60, method="manual", manual={**manual, "h_sync_width": 0})
        with pytest.raises(ValueError, match=r"Vertical front porch \(v_front_porch\)=-1"):
            calculate_timing(1920, 1080, 60, method="manual", manual={**manual, "v_front_porch": -1})

    def test_timing_errors_use_friendly_labels_values_and_fixes(self):
        with pytest.raises(ValueError, match=r"Vertical front porch \(v_front_porch\)=89.*0 and 63"):
            calculate_timing(2560, 1440, 144, method="cvt-rb2").as_dtd()
        bad_h = TimingParams(148500, 1920, 100, 80, 40, 1080, 45, 4, 5, True, True, False)
        with pytest.raises(
            ValueError,
            match=r"Horizontal front porch \(80\) \+ sync width \(40\) = 120 exceeds blanking "
            r"\(horizontal blanking is 100\)",
        ) as h_exc:
            bad_h.as_dtd()
        assert "DisplayID" not in str(h_exc.value)
        bad_i = TimingParams(74250, 1920, 280, 88, 44, 1079, 45, 4, 10, True, True, True)
        with pytest.raises(ValueError, match=r"Interlaced Vertical active lines \(v_active\).*1079") as i_exc:
            bad_i.as_dtd()
        assert "DisplayID" not in str(i_exc.value)
        bad_parity = TimingParams(74250, 1920, 280, 88, 44, 1080, 44, 3, 5, True, True, True)
        with pytest.raises(ValueError, match="Make front porch and sync even") as p_exc:
            bad_parity.as_dtd()
        assert "DisplayID" not in str(p_exc.value)
        with pytest.raises(ValueError, match=r"Pixel clock \(kHz\).*655350.*DisplayID"):
            calculate_timing(3840, 2160, 144, method="cvt-rb2").as_dtd()

        base_manual = {
            "h_front_porch": 88, "h_sync_width": 44, "h_sync_positive": True, "h_blanking": 280,
            "v_front_porch": 4, "v_sync_width": 5, "v_sync_positive": True, "v_blanking": 45,
        }
        with pytest.raises(ValueError, match=r"Horizontal blanking \(h_blanking\)=0 must be at least 1"):
            calculate_timing(1920, 1080, 60, method="manual", manual={**base_manual, "h_blanking": 0})
        with pytest.raises(ValueError, match="Unsupported manual timing field.*h_blank") as unk_exc:
            calculate_timing(1920, 1080, 60, method="manual", manual={**base_manual, "h_blank": 80})
        for key in MANUAL_FIELD_TYPES:
            assert key in str(unk_exc.value)
        with pytest.raises(ValueError, match=r"Valid methods: .*cvt-rb3"):
            calculate_timing(1920, 1080, 60, method="no-such-method")
        with pytest.raises(ValueError, match=r"441–459 µs gap.*300–440 µs or 460–705 µs"):
            calculate_cvt_rb3(1920, 1080, 60, min_vblank_us=450)

    def test_implicit_errors_include_mode_values_and_suggestions(self):
        from edid_wizard import _implicit

        with pytest.raises(ValueError, match=r"1920×1080 @ 60 Hz.*both C and J are 0"):
            _implicit._gtf(1920, 1080, 60, bytes([0, 1, 0, 0, 0, 128, 0]), drm=False)
        with pytest.raises(ValueError, match=r"1920×1080 @ 1 Hz.*duty=.*CVT-RB"):
            _implicit._gtf(1920, 1080, 1, None, drm=False)
        with pytest.raises(ValueError, match=r"1920×1080 @ 2000 Hz.*period=.*CVT-RB"):
            _implicit._cvt(1920, 1080, 2000, reduced=False)
        with pytest.raises(ValueError, match=r"16-bit Linux DRM.*70000×1000 @ 60 Hz"):
            _implicit._gtf(70000, 1000, 60, None, drm=True)
