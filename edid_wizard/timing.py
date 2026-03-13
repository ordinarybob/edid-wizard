"""
Timing calculation engines for generating EDID Detailed Timing Descriptors.

Pure functions: (width, height, refresh) -> timing parameters.

Implements:
- CVT (Coordinated Video Timings) standard blanking
- CVT-RB (CVT Reduced Blanking v1)
- CVT-RB2 (CVT Reduced Blanking v2)
- GTF (Generalized Timing Formula)

Constants derived from VESA CVT 1.2 and GTF 1.1 specifications.
CRU reference: DetailedResolutionClass.cpp (AutomaticPC/HDTV presets,
CVT/GTF formula constants).
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class TimingParams:
    """Complete timing parameters for a Detailed Timing Descriptor."""
    pixel_clock_khz: int
    h_active: int
    h_blanking: int
    h_front_porch: int
    h_sync_width: int
    v_active: int
    v_blanking: int
    v_front_porch: int
    v_sync_width: int
    h_sync_positive: bool
    v_sync_positive: bool
    interlaced: bool

    @property
    def h_total(self) -> int:
        return self.h_active + self.h_blanking

    @property
    def v_total(self) -> int:
        return self.v_active + self.v_blanking

    @property
    def refresh_rate(self) -> float:
        """Calculate the actual refresh rate from timing parameters."""
        if self.h_total == 0 or self.v_total == 0:
            return 0.0
        fields = 2 if self.interlaced else 1
        return (self.pixel_clock_khz * 1000.0) / (self.h_total * self.v_total) * fields

    @property
    def h_rate_khz(self) -> float:
        """Calculate the horizontal scan rate."""
        if self.h_total == 0:
            return 0.0
        return self.pixel_clock_khz / self.h_total


# ---------------------------------------------------------------------------
# CVT constants (VESA CVT 1.2)
# ---------------------------------------------------------------------------
_CVT_M = 600       # blanking duty cycle gradient (%/kHz)
_CVT_C = 40        # blanking duty cycle offset (%)
_CVT_K = 128       # blanking time scaling factor
_CVT_J = 20        # scaling factor weighting

# Derived
_CVT_C_PRIME = ((_CVT_C - _CVT_J) * _CVT_K / 256) + _CVT_J  # 30.0
_CVT_M_PRIME = _CVT_K * _CVT_M / 256  # 300.0

_CVT_MIN_VSYNC_BP = 550  # minimum vsync + back porch (us)
_CVT_MIN_V_PORCH = 3     # minimum vertical front porch (lines)

# CVT-RB (Reduced Blanking v1)
_RB_H_BLANK = 160        # fixed horizontal blanking (pixels)
_RB_H_SYNC = 32          # fixed horizontal sync (pixels)
_RB_H_FRONT = 48         # fixed horizontal front porch (pixels)
_RB_MIN_V_BLANK = 460    # minimum vertical blank (us)

# CVT-RB2 (Reduced Blanking v2)
_RB2_H_BLANK = 80        # fixed horizontal blanking (pixels)
_RB2_H_SYNC = 32         # fixed horizontal sync (pixels)
_RB2_H_FRONT = 8         # fixed horizontal front porch (pixels)
_RB2_MIN_V_BLANK = 460   # minimum vertical blank (us)

# GTF constants (VESA GTF 1.1)
_GTF_M = 600
_GTF_C = 40
_GTF_K = 128
_GTF_J = 20
_GTF_MIN_VSYNC_BP = 550  # us
_GTF_MIN_V_PORCH = 1     # lines

_GTF_C_PRIME = ((_GTF_C - _GTF_J) * _GTF_K / 256) + _GTF_J
_GTF_M_PRIME = _GTF_K * _GTF_M / 256


def _v_sync_lines(v_active: int) -> int:
    """Determine vertical sync width based on resolution (CVT convention)."""
    if v_active <= 0:
        return 4
    # Use simple heuristic based on vertical resolution
    if v_active <= 600:
        return 4
    if v_active <= 900:
        return 5
    if v_active <= 1200:
        return 6
    return 7


def calculate_cvt(
    h_active: int, v_active: int, refresh_hz: float,
    *, interlaced: bool = False,
) -> TimingParams:
    """
    Calculate CVT standard blanking timing parameters.

    VESA Coordinated Video Timings 1.2, standard blanking formula.
    """
    v_field_rate = refresh_hz * (2 if interlaced else 1)
    v_lines = v_active // (2 if interlaced else 1)

    # Step 1: Estimate horizontal period
    h_period_us = (1_000_000.0 / v_field_rate - _CVT_MIN_VSYNC_BP) / (v_lines + _CVT_MIN_V_PORCH)

    # Step 2: V sync lines
    v_sync = _v_sync_lines(v_active)

    # Step 3: V back porch
    v_sync_bp = max(math.ceil(_CVT_MIN_VSYNC_BP / h_period_us), v_sync + 1)
    v_back_porch = v_sync_bp - v_sync

    # Step 4: V blanking
    v_front_porch = _CVT_MIN_V_PORCH
    v_blanking = v_front_porch + v_sync + v_back_porch

    # Step 5: V total
    v_total = v_lines + v_blanking

    # Step 6: Ideal duty cycle
    ideal_duty_cycle = _CVT_C_PRIME - (_CVT_M_PRIME * h_period_us / 1000.0)

    # Step 7: H blanking
    if ideal_duty_cycle < 20:
        h_blanking = math.floor(h_active * 20.0 / (100.0 - 20.0) / (2 * 8)) * (2 * 8)
    else:
        h_blanking = math.floor(
            h_active * ideal_duty_cycle / (100.0 - ideal_duty_cycle) / (2 * 8)
        ) * (2 * 8)

    # Step 8: H total
    h_total = h_active + h_blanking

    # Step 9: Pixel clock
    pixel_clock_khz = math.ceil(h_total * 1000.0 / h_period_us / 1000) * 1000
    # Adjust to nearest 250 kHz
    pixel_clock_khz = round(h_total * v_total * v_field_rate / 1000.0)

    # H sync width: 8% of h_total, rounded to nearest 8 pixels
    h_sync = round(0.08 * h_total / 8) * 8
    h_sync = max(h_sync, 8)

    # H front porch: (h_blanking / 2) - h_sync
    h_front_porch = (h_blanking - h_sync) // 2
    h_front_porch = max(h_front_porch, 8)

    return TimingParams(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync,
        h_sync_positive=False,  # CVT standard: H negative
        v_sync_positive=True,   # CVT standard: V positive
        interlaced=interlaced,
    )


def calculate_cvt_rb(
    h_active: int, v_active: int, refresh_hz: float,
    *, interlaced: bool = False,
) -> TimingParams:
    """
    Calculate CVT Reduced Blanking v1 timing parameters.

    Uses fixed horizontal blanking of 160 pixels.
    """
    v_field_rate = refresh_hz * (2 if interlaced else 1)
    v_lines = v_active // (2 if interlaced else 1)

    # H blanking is fixed
    h_blanking = _RB_H_BLANK
    h_total = h_active + h_blanking

    # Estimate horizontal period
    h_period_us = 1_000_000.0 / (v_field_rate * (v_lines + _CVT_MIN_V_PORCH))

    # V sync
    v_sync = _v_sync_lines(v_active)

    # V blanking: must satisfy minimum time
    v_blank_lines = max(
        math.ceil(_RB_MIN_V_BLANK / h_period_us),
        v_sync + _CVT_MIN_V_PORCH + 1,
    )

    v_front_porch = _CVT_MIN_V_PORCH
    v_back_porch = v_blank_lines - v_sync - v_front_porch
    v_blanking = v_front_porch + v_sync + v_back_porch

    v_total = v_lines + v_blanking

    # Pixel clock
    pixel_clock_khz = round(h_total * v_total * v_field_rate / 1000.0)

    return TimingParams(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=_RB_H_FRONT,
        h_sync_width=_RB_H_SYNC,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync,
        h_sync_positive=True,   # RB: H positive
        v_sync_positive=False,  # RB: V negative
        interlaced=interlaced,
    )


def calculate_cvt_rb2(
    h_active: int, v_active: int, refresh_hz: float,
    *, interlaced: bool = False,
) -> TimingParams:
    """
    Calculate CVT Reduced Blanking v2 timing parameters.

    Uses fixed horizontal blanking of 80 pixels. Most modern displays.
    """
    v_field_rate = refresh_hz * (2 if interlaced else 1)
    v_lines = v_active // (2 if interlaced else 1)

    h_blanking = _RB2_H_BLANK
    h_total = h_active + h_blanking

    h_period_us = 1_000_000.0 / (v_field_rate * (v_lines + _CVT_MIN_V_PORCH))

    v_sync = _v_sync_lines(v_active)

    v_blank_lines = max(
        math.ceil(_RB2_MIN_V_BLANK / h_period_us),
        v_sync + _CVT_MIN_V_PORCH + 1,
    )

    v_front_porch = _CVT_MIN_V_PORCH
    v_back_porch = v_blank_lines - v_sync - v_front_porch
    v_blanking = v_front_porch + v_sync + v_back_porch

    v_total = v_lines + v_blanking

    pixel_clock_khz = round(h_total * v_total * v_field_rate / 1000.0)

    return TimingParams(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=_RB2_H_FRONT,
        h_sync_width=_RB2_H_SYNC,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync,
        h_sync_positive=True,   # RB2: H positive
        v_sync_positive=False,  # RB2: V negative
        interlaced=interlaced,
    )


def calculate_gtf(
    h_active: int, v_active: int, refresh_hz: float,
    *, interlaced: bool = False,
) -> TimingParams:
    """
    Calculate GTF (Generalized Timing Formula) timing parameters.

    VESA GTF 1.1 standard. Used for CRT and legacy displays.
    """
    v_field_rate = refresh_hz * (2 if interlaced else 1)
    v_lines = v_active // (2 if interlaced else 1)

    # Step 1: Estimate horizontal period
    h_period_us = (1_000_000.0 / v_field_rate - _GTF_MIN_VSYNC_BP) / (v_lines + _GTF_MIN_V_PORCH)

    # Step 2: V sync
    v_sync = 3  # GTF uses fixed 3 lines

    # Step 3: V back porch
    v_sync_bp = max(math.ceil(_GTF_MIN_VSYNC_BP / h_period_us), v_sync + 1)
    v_back_porch = v_sync_bp - v_sync

    # Step 4: V blanking
    v_front_porch = _GTF_MIN_V_PORCH
    v_blanking = v_front_porch + v_sync + v_back_porch

    # Step 5: V total
    v_total = v_lines + v_blanking

    # Step 6: Ideal duty cycle
    ideal_duty_cycle = _GTF_C_PRIME - (_GTF_M_PRIME * h_period_us / 1000.0)

    # Step 7: H blanking
    if ideal_duty_cycle < 20:
        h_blanking = math.floor(h_active * 20.0 / (100.0 - 20.0) / (2 * 8)) * (2 * 8)
    else:
        h_blanking = math.floor(
            h_active * ideal_duty_cycle / (100.0 - ideal_duty_cycle) / (2 * 8)
        ) * (2 * 8)

    h_total = h_active + h_blanking

    # Pixel clock
    pixel_clock_khz = round(h_total * v_total * v_field_rate / 1000.0)

    # H sync: 8% of h_total, rounded to 8 pixels
    h_sync = round(0.08 * h_total / 8) * 8
    h_sync = max(h_sync, 8)

    h_front_porch = (h_blanking - h_sync) // 2
    h_front_porch = max(h_front_porch, 8)

    return TimingParams(
        pixel_clock_khz=pixel_clock_khz,
        h_active=h_active,
        h_blanking=h_blanking,
        h_front_porch=h_front_porch,
        h_sync_width=h_sync,
        v_active=v_active,
        v_blanking=v_blanking,
        v_front_porch=v_front_porch,
        v_sync_width=v_sync,
        h_sync_positive=False,  # GTF: H negative
        v_sync_positive=True,   # GTF: V positive
        interlaced=interlaced,
    )


# ---------------------------------------------------------------------------
# Convenience dispatcher
# ---------------------------------------------------------------------------

_METHODS = {
    "cvt": calculate_cvt,
    "cvt-rb": calculate_cvt_rb,
    "cvt-rb2": calculate_cvt_rb2,
    "gtf": calculate_gtf,
}


def calculate_timing(
    h_active: int, v_active: int, refresh_hz: float,
    *, method: str = "cvt-rb2", interlaced: bool = False,
) -> TimingParams:
    """
    Calculate timing parameters using the specified method.

    Methods: "cvt", "cvt-rb", "cvt-rb2" (default), "gtf".
    """
    func = _METHODS.get(method)
    if func is None:
        raise ValueError(
            f"Unknown timing method {method!r}. "
            f"Valid: {', '.join(sorted(_METHODS))}"
        )
    return func(h_active, v_active, refresh_hz, interlaced=interlaced)
