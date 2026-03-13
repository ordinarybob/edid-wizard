"""Tests for edid_wizard.timing — CVT, CVT-RB, CVT-RB2, GTF timing calculations."""

import pytest

from edid_wizard.timing import (
    TimingParams,
    calculate_cvt,
    calculate_cvt_rb,
    calculate_cvt_rb2,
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


class TestCVTRB2:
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


class TestDispatcher:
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

    def test_interlaced(self):
        tp = calculate_timing(1920, 1080, 60.0, interlaced=True)
        assert tp.interlaced
