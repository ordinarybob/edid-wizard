"""Property-based tests for edid-wizard using Hypothesis.

Tests structural invariants that must hold regardless of input:
  - Round-trip (serialize -> parse -> serialize)
  - Checksum validity after every modifier
  - Block size preservation
  - Timing formula consistency
  - Modifier idempotency, commutativity, and immutability
  - Extension count consistency
  - Standard timing encoding round-trip
"""

from __future__ import annotations

from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from edid_wizard.modifier import (
    serialize,
    set_allm,
    set_base_features,
    set_chromaticity,
    set_colorimetry,
    set_detailed_timing,
    set_display_range_limits,
    set_displayid_product_identity,
    set_displayid_timing,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_established_timings,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_speaker_allocation,
    set_standard_timings,
    set_video_capability,
    set_vrr_range,
)
from edid_wizard.parser import BLOCK_SIZE, EdidData, parse_edid, validate_checksum
from edid_wizard.timing import (
    TimingParams,
    calculate_cvt,
    calculate_cvt_rb,
    calculate_cvt_rb2,
    calculate_gtf,
    calculate_timing,
)
from tests.conftest import LG_G4_BIN
from tests.hdmi_lab import room_for_latency
from tests.test_modifier_displayid import _make_edid_with_product_identity


@pytest.fixture(scope="module")
def timing_source() -> bytes:
    """Parse a fresh copy per example, sharing only the immutable fixture bytes."""
    return Path(LG_G4_BIN).read_bytes()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _all_checksums_valid(data: bytes) -> bool:
    """Return True if every 128-byte block has a valid checksum."""
    return bool(data) and len(data) % BLOCK_SIZE == 0 and all(
        validate_checksum(data[i:i + BLOCK_SIZE]) for i in range(0, len(data), BLOCK_SIZE)
    )


# Each entry must change the source. The LG fixture lacks a DisplayID product
# identity, so its invariants use a separate synthetic source below.
_MODIFIERS: dict[str, Callable[[EdidData], EdidData]] = {
    # HDMI modifiers
    "set_max_frl_rate": lambda e: set_max_frl_rate(e, 6),
    "set_vrr_range": lambda e: set_vrr_range(e, 48, 120),
    "set_allm": lambda e: set_allm(e, False),
    "set_fapa": lambda e: set_fapa(e, False),
    "set_dsc_1p2": lambda e: set_dsc_1p2(e, False),
    "set_dsc_frl_rate": lambda e: set_dsc_frl_rate(e, 3),
    "set_dsc_max_slices": lambda e: set_dsc_max_slices(e, 7),
    "set_dsc_max_chunk_bytes": lambda e: set_dsc_max_chunk_bytes(e, 16),
    "set_max_tmds_character_rate": lambda e: set_max_tmds_character_rate(e, 500),
    "set_hdmi_physical_address": lambda e: set_hdmi_physical_address(e, "1.0.0.0"),
    "set_hdmi_deep_color": lambda e: set_hdmi_deep_color(e, dc_30bit=False),
    "set_hdmi_tmds_clock": lambda e: set_hdmi_tmds_clock(e, 300),
    "set_hdmi_content_types": lambda e: set_hdmi_content_types(e, game=False),
    "set_hdmi_latency": lambda e: set_hdmi_latency(e, video_ms=50, audio_ms=50),
    # Base modifiers
    "set_manufacturer_id": lambda e: set_manufacturer_id(e, "TST"),
    "set_model_code": lambda e: set_model_code(e, 0x1234),
    "set_serial_number": lambda e: set_serial_number(e, 12345678),
    "set_monitor_name": lambda e: set_monitor_name(e, "Test Monitor"),
    "set_display_range_limits": lambda e: set_display_range_limits(
        e, min_v_rate_hz=48, max_v_rate_hz=120
    ),
    "set_established_timings": lambda e: set_established_timings(
        e, ["720x400@70", "640x480@60"]
    ),
    "set_standard_timings": lambda e: set_standard_timings(
        e, [(1920, "16:9", 60)]
    ),
    "set_chromaticity": lambda e: set_chromaticity(e, red_x=0.63, red_y=0.34),
    "set_base_features": lambda e: set_base_features(
        e, screen_width_cm=96, screen_height_cm=54
    ),
    # CTA modifiers
    "set_hdr_static": lambda e: set_hdr_static(e, eotf_pq=False),
    "set_colorimetry": lambda e: set_colorimetry(e, bt2020_rgb=False),
    "set_speaker_allocation": lambda e: set_speaker_allocation(e, bc=True),
    "set_video_capability": lambda e: set_video_capability(
        e, ce_overunderscan=1
    ),
    # DisplayID modifiers
    "set_displayid_timing": lambda e: set_displayid_timing(
        e, 0, pixel_clock_khz=148500
    ),
    # DTD modifiers
    "set_detailed_timing": lambda e: set_detailed_timing(
        e,
        0,
        pixel_clock_khz=148500,
        h_active=1920,
        h_blanking=280,
        h_front_porch=88,
        h_sync_width=44,
        v_active=1080,
        v_blanking=45,
        v_front_porch=4,
        v_sync_width=5,
        h_sync_positive=True,
        v_sync_positive=True,
        interlaced=False,
    ),
}


def _apply_modifier(edid: EdidData, name: str) -> EdidData:
    """Use the prepared input as the baseline, including for the full HDMI block."""
    source = room_for_latency(edid) if name == "set_hdmi_latency" else edid
    original = source.raw
    modified = _MODIFIERS[name](source)
    assert source.raw == original
    assert modified.raw != original, f"{name} did not change any bytes"
    return modified


# ===================================================================
# 1. Round-trip invariant
# ===================================================================

class TestRoundTrip:
    """serialize(parse_edid(raw)) == raw."""

    def test_serialize_parse_round_trip(self, lg_g4):
        """serialize(edid) parsed back should equal the original."""
        raw = serialize(lg_g4)
        reparsed = parse_edid(raw)
        assert serialize(reparsed) == raw

    def test_double_round_trip(self, lg_g4):
        """Two round trips must be identical."""
        raw1 = serialize(lg_g4)
        raw2 = serialize(parse_edid(raw1))
        raw3 = serialize(parse_edid(raw2))
        assert raw1 == raw2 == raw3

    def test_round_trip_after_modification(self, lg_g4):
        """Round-trip after a modification still holds."""
        modified = set_max_frl_rate(lg_g4, 4)
        raw = serialize(modified)
        reparsed = parse_edid(raw)
        assert serialize(reparsed) == raw


# ===================================================================
# 2. Checksum invariant after ALL modifier functions
# ===================================================================

class TestChecksumInvariant:
    """Every block checksum must be valid after any modifier."""

    @pytest.mark.parametrize("modifier_name", sorted(_MODIFIERS))
    def test_checksum_valid_after_modifier(self, lg_g4, modifier_name):
        """Applying modifier must leave all block checksums valid."""
        modified = _apply_modifier(lg_g4, modifier_name)
        raw = serialize(modified)
        assert _all_checksums_valid(raw), (
            f"Checksum invalid after {modifier_name}"
        )

    def test_original_checksums_valid(self, lg_g4):
        """The unmodified fixture must have valid checksums."""
        assert _all_checksums_valid(serialize(lg_g4))


# ===================================================================
# 3. Block size preservation
# ===================================================================

class TestBlockSizePreservation:
    """After any modification, len(raw) % 128 == 0 and len(raw) >= 128."""

    @pytest.mark.parametrize("modifier_name", sorted(_MODIFIERS))
    def test_block_size_preserved(self, lg_g4, modifier_name):
        modified = _apply_modifier(lg_g4, modifier_name)
        raw = serialize(modified)
        assert len(raw) >= 128, "EDID must be at least 128 bytes"
        assert len(raw) % 128 == 0, f"EDID length {len(raw)} not a multiple of 128"


# ===================================================================
# 4. Timing formula invariants (property-based)
# ===================================================================

def _assert_timing_invariants(t: TimingParams) -> None:
    """All progressive formulas report the rate delivered by the encoded clock."""
    assert t.pixel_clock_khz > 0, "Pixel clock must be positive"
    assert t.h_blanking > 0, "H blanking must be positive"
    assert t.v_blanking > 0, "V blanking must be positive"
    assert t.h_front_porch >= 0, "H front porch must be non-negative"
    assert t.h_sync_width > 0, "H sync width must be positive"
    assert t.v_front_porch >= 0, "V front porch must be non-negative"
    assert t.v_sync_width > 0, "V sync width must be positive"
    assert t.h_front_porch + t.h_sync_width <= t.h_blanking, (
        f"H sync ({t.h_front_porch} + {t.h_sync_width}) must fit in blanking ({t.h_blanking})"
    )
    assert t.v_front_porch + t.v_sync_width <= t.v_blanking, (
        f"V sync ({t.v_front_porch} + {t.v_sync_width}) must fit in blanking ({t.v_blanking})"
    )
    assert not t.interlaced
    assert t.refresh_rate == t.pixel_clock_khz * 1000 / (t.h_total * t.v_total)


def _cvt_totals_and_clock(width: int, height: int, refresh: float) -> tuple[int, int, int]:
    """CVT 1.2 §§3.4.1, 5.2–5.3. The clock uses the line estimate before blanking is rounded."""
    hz = Fraction(str(refresh))
    line_khz = 1000 * (height + 3) * hz / (1_000_000 - 550 * hz)
    duty = max(20, 30 - 300 / line_khz)
    active_cells = width // 8
    half_blank_cells = active_cells * duty // (200 - 2 * duty)
    pixels = 8 * (active_cells + 2 * half_blank_cells)
    # Aspect ratios are compared in whole character cells. On short rasters
    # the sync pulse plus seven back-porch lines can exceed the 550 µs estimate.
    aspects = ((4, 3, 4), (16, 9, 5), (16, 10, 6), (5, 4, 7), (15, 9, 7))
    sync = next((lines for n, d, lines in aspects if height * n // (8 * d) == active_cells), 10)
    lines = height + 3 + max(sync + 7, 550 * line_khz // 1000 + 1)
    return pixels, lines, pixels * line_khz // 250 * 250


def _check_displayid_clock(
    method: str, width: int, height: int, refresh: float, clock_khz: int,
) -> TimingParams:
    """DisplayID stores ticks minus one. Keep checking geometry on Type I for large modes."""
    calculate = {"gtf": calculate_gtf, "cvt": calculate_cvt}[method]
    if clock_khz <= 1 << 24:
        t = calculate(width, height, refresh)
        assert t.pixel_clock_khz == clock_khz
        return t
    with pytest.raises(ValueError, match=r"^pixel_clock_khz .*16777216$"):
        calculate(width, height, refresh)
    t = calculate_timing(width, height, refresh, method=method, clock_step_khz=10)
    assert t.pixel_clock_khz == (clock_khz + 5) // 10 * 10
    assert t.as_displayid(1)["pixel_clock_khz"] == t.pixel_clock_khz
    return t


class TestTimingCVT:
    """CVT standard blanking timing invariants."""

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @example(width=3336, height=240, refresh=26.0)  # 4168 × 260, 26,500 kHz.
    @example(width=7680, height=240, refresh=24.0)  # 9600 × 260, 56,500 kHz, 22.6362 Hz.
    @example(width=7644, height=4292, refresh=300.0)
    @example(width=7644, height=4293, refresh=300.0)
    @example(width=7680, height=4320, refresh=300.0)
    @settings(max_examples=200)
    def test_cvt_timing_invariants(self, width, height, refresh):
        pixels, lines, clock = _cvt_totals_and_clock(width, height, refresh)
        t = _check_displayid_clock("cvt", width, height, refresh, clock)
        assert t.h_active == width // 8 * 8  # CVT 1.2 §5.2
        assert t.v_active == height
        assert (t.h_total, t.v_total) == (pixels, lines)
        assert t.v_back_porch >= 7
        _assert_timing_invariants(t)

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @settings(max_examples=200)
    def test_cvt_h_sync_multiple_of_8(self, width, height, refresh):
        """CVT h_sync_width should be a multiple of 8."""
        _, _, clock = _cvt_totals_and_clock(width, height, refresh)
        t = _check_displayid_clock("cvt", width, height, refresh, clock)
        assert t.h_sync_width % 8 == 0, (
            f"CVT h_sync {t.h_sync_width} not a multiple of 8"
        )


class TestTimingCVTRB:
    """CVT Reduced Blanking v1 timing invariants."""

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @settings(max_examples=200)
    def test_cvt_rb_timing_invariants(self, width, height, refresh):
        t = calculate_cvt_rb(width, height, refresh)
        assert t.h_active == width // 8 * 8
        assert t.v_active == height
        assert t.h_blanking == 160, "CVT-RB h_blanking must be 160"
        assert t.pixel_clock_khz == t.h_total * t.v_total * Fraction(str(refresh)) // 250_000 * 250
        _assert_timing_invariants(t)

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @settings(max_examples=200)
    def test_cvt_rb_fixed_h_front_porch(self, width, height, refresh):
        """CVT-RB should use a fixed h_front_porch of 48."""
        t = calculate_cvt_rb(width, height, refresh)
        assert t.h_front_porch == 48


class TestTimingCVTRB2:
    """CVT Reduced Blanking v2 timing invariants."""

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @settings(max_examples=200)
    def test_cvt_rb2_timing_invariants(self, width, height, refresh):
        t = calculate_cvt_rb2(width, height, refresh)
        assert t.v_back_porch == 6
        assert t.pixel_clock_khz == t.h_total * t.v_total * Fraction(str(refresh)) // 1000
        assert t.h_active == width
        assert t.v_active == height
        assert t.h_blanking == 80, "CVT-RB2 h_blanking must be 80"
        _assert_timing_invariants(t)

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @settings(max_examples=200)
    def test_cvt_rb2_fixed_h_front_porch(self, width, height, refresh):
        """CVT-RB2 should use a fixed h_front_porch of 8."""
        t = calculate_cvt_rb2(width, height, refresh)
        assert t.h_front_porch == 8


def _gtf_front_and_clock(width: int, height: int, refresh: float) -> tuple[int, int]:
    """Independent exact form of GTF 1.1 §§7.2–7.3 and 7.6, in pixels and kHz."""

    def nearest(x: Fraction) -> int:
        whole, remainder = divmod(abs(x.numerator), x.denominator)
        rounded = whole + int(2 * remainder >= x.denominator)
        return -rounded if x < 0 else rounded

    hz = Fraction(str(refresh))
    active_cells = (width + 4) // 8
    field_lines = height + 1 + nearest(550 * hz * (height + 1) / (1_000_000 - 550 * hz))
    duty = 30 - 300_000 / (field_lines * hz)
    half_blank_cells = nearest(active_cells * duty / (200 - 2 * duty))
    total_cells = active_cells + 2 * half_blank_cells
    sync_cells = nearest(Fraction(2 * total_cells, 25))
    return 8 * (half_blank_cells - sync_cells), nearest(total_cells * 8 * field_lines * hz / 1000)


class TestTimingGTF:
    """GTF timing invariants."""

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @example(width=1920, height=1256, refresh=60.0)  # 42.5 blanking pairs round to 43, giving 203,424 kHz.
    @example(width=7644, height=4285, refresh=299.97257)  # Last Type VII tick (16,777,216 kHz).
    @example(width=7644, height=4285, refresh=299.97258)  # One kHz over, Type I rounds to 16,777,220.
    @example(width=7680, height=4320, refresh=300.0)
    @settings(max_examples=200)
    def test_gtf_timing_invariants(self, width, height, refresh):
        front, clock = _gtf_front_and_clock(width, height, refresh)
        if front <= 0:
            with pytest.raises(ValueError, match="h_front_porch|blanking"):
                calculate_gtf(width, height, refresh)
            return
        t = _check_displayid_clock("gtf", width, height, refresh, clock)
        assert t.h_front_porch == front
        assert t.h_active == (width + 4) // 8 * 8
        assert t.v_active == height
        # GTF rounds to the nearest kHz before Type I rounds to a 10 kHz tick.
        target_khz = t.h_total * t.v_total * Fraction(str(refresh)) / 1000
        assert abs(target_khz - t.pixel_clock_khz) <= (5.5 if clock > 1 << 24 else 0.5)
        _assert_timing_invariants(t)

    @given(
        width=st.integers(min_value=320, max_value=7680),
        height=st.integers(min_value=240, max_value=4320),
        refresh=st.floats(min_value=24.0, max_value=300.0),
    )
    @example(width=7644, height=4285, refresh=300.0)
    @settings(max_examples=200)
    def test_gtf_v_sync_fixed_3(self, width, height, refresh):
        """GTF uses a fixed 3-line v_sync."""
        front, clock = _gtf_front_and_clock(width, height, refresh)
        if front <= 0:
            with pytest.raises(ValueError, match="h_front_porch|blanking"):
                calculate_gtf(width, height, refresh)
            return
        t = _check_displayid_clock("gtf", width, height, refresh, clock)
        assert t.v_sync_width == 3


# ===================================================================
# 5. Timing blanking hierarchy
# ===================================================================

class TestBlankingHierarchy:
    """For the same resolution, CVT blanking >= CVT-RB blanking >= CVT-RB2 blanking."""

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0, 144.0]),
    )
    @settings(max_examples=200)
    def test_h_blanking_hierarchy(self, width, height, refresh):
        cvt = calculate_cvt(width, height, refresh)
        rb = calculate_cvt_rb(width, height, refresh)
        rb2 = calculate_cvt_rb2(width, height, refresh)
        assert cvt.h_blanking >= rb.h_blanking >= rb2.h_blanking, (
            f"H blanking hierarchy violated: CVT={cvt.h_blanking}, "
            f"RB={rb.h_blanking}, RB2={rb2.h_blanking}"
        )

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0, 144.0]),
    )
    @settings(max_examples=200)
    def test_pixel_clock_hierarchy(self, width, height, refresh):
        """CVT pixel clock >= CVT-RB pixel clock >= CVT-RB2 pixel clock."""
        cvt = calculate_cvt(width, height, refresh)
        rb = calculate_cvt_rb(width, height, refresh)
        rb2 = calculate_cvt_rb2(width, height, refresh)
        assert cvt.pixel_clock_khz >= rb.pixel_clock_khz >= rb2.pixel_clock_khz, (
            f"Pixel clock hierarchy violated: CVT={cvt.pixel_clock_khz}, "
            f"RB={rb.pixel_clock_khz}, RB2={rb2.pixel_clock_khz}"
        )

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0, 144.0]),
    )
    @settings(max_examples=200)
    def test_total_pixels_hierarchy(self, width, height, refresh):
        """CVT total >= CVT-RB total >= CVT-RB2 total (h_total * v_total)."""
        cvt = calculate_cvt(width, height, refresh)
        rb = calculate_cvt_rb(width, height, refresh)
        rb2 = calculate_cvt_rb2(width, height, refresh)
        assert (cvt.h_total * cvt.v_total) >= (rb.h_total * rb.v_total) >= (
            rb2.h_total * rb2.v_total
        )


# ===================================================================
# 6. Modifier idempotency for boolean flags
# ===================================================================

class TestModifierIdempotency:
    """Setting a boolean flag twice produces the same result as once."""

    def test_allm_idempotency(self, lg_g4):
        once = set_allm(lg_g4, True)
        twice = set_allm(once, True)
        assert serialize(once) == serialize(twice)

    def test_fapa_idempotency(self, lg_g4):
        once = set_fapa(lg_g4, True)
        twice = set_fapa(once, True)
        assert serialize(once) == serialize(twice)

    def test_dsc_1p2_idempotency(self, lg_g4):
        once = set_dsc_1p2(lg_g4, True)
        twice = set_dsc_1p2(once, True)
        assert serialize(once) == serialize(twice)

    def test_allm_false_idempotency(self, lg_g4):
        once = set_allm(lg_g4, False)
        twice = set_allm(once, False)
        assert serialize(once) == serialize(twice)

    def test_frl_rate_idempotency(self, lg_g4):
        once = set_max_frl_rate(lg_g4, 4)
        twice = set_max_frl_rate(once, 4)
        assert serialize(once) == serialize(twice)

    def test_vrr_range_idempotency(self, lg_g4):
        once = set_vrr_range(lg_g4, 48, 120)
        twice = set_vrr_range(once, 48, 120)
        assert serialize(once) == serialize(twice)

    def test_hdr_static_idempotency(self, lg_g4):
        once = set_hdr_static(lg_g4, eotf_pq=True)
        twice = set_hdr_static(once, eotf_pq=True)
        assert serialize(once) == serialize(twice)

    def test_colorimetry_idempotency(self, lg_g4):
        once = set_colorimetry(lg_g4, bt2020_rgb=True)
        twice = set_colorimetry(once, bt2020_rgb=True)
        assert serialize(once) == serialize(twice)

    def test_monitor_name_idempotency(self, lg_g4):
        once = set_monitor_name(lg_g4, "Test Name")
        twice = set_monitor_name(once, "Test Name")
        assert serialize(once) == serialize(twice)

    def test_manufacturer_id_idempotency(self, lg_g4):
        once = set_manufacturer_id(lg_g4, "TST")
        twice = set_manufacturer_id(once, "TST")
        assert serialize(once) == serialize(twice)


# ===================================================================
# 7. Modifier commutativity for independent fields
# ===================================================================

class TestModifierCommutativity:
    """Independent modifiers should produce the same result regardless of order."""

    def test_allm_fapa_commutativity(self, lg_g4):
        ab = set_allm(set_fapa(lg_g4, True), True)
        ba = set_fapa(set_allm(lg_g4, True), True)
        assert serialize(ab) == serialize(ba)

    def test_allm_dsc_commutativity(self, lg_g4):
        ab = set_allm(set_dsc_1p2(lg_g4, True), True)
        ba = set_dsc_1p2(set_allm(lg_g4, True), True)
        assert serialize(ab) == serialize(ba)

    def test_manufacturer_model_commutativity(self, lg_g4):
        ab = set_manufacturer_id(set_model_code(lg_g4, 0x1234), "TST")
        ba = set_model_code(set_manufacturer_id(lg_g4, "TST"), 0x1234)
        assert serialize(ab) == serialize(ba)

    def test_hdr_colorimetry_commutativity(self, lg_g4):
        ab = set_hdr_static(set_colorimetry(lg_g4, bt2020_rgb=True), eotf_pq=True)
        ba = set_colorimetry(set_hdr_static(lg_g4, eotf_pq=True), bt2020_rgb=True)
        assert serialize(ab) == serialize(ba)

    def test_base_and_hdmi_commutativity(self, lg_g4):
        """Base block modifier and HDMI modifier should commute."""
        ab = set_manufacturer_id(set_allm(lg_g4, True), "TST")
        ba = set_allm(set_manufacturer_id(lg_g4, "TST"), True)
        assert serialize(ab) == serialize(ba)


# ===================================================================
# 8. Extension count consistency
# ===================================================================

class TestExtensionCountConsistency:
    """Base block byte 126 must match the actual number of extension blocks."""

    def test_extension_count_original(self, lg_g4):
        raw = serialize(lg_g4)
        declared = raw[126]
        actual = len(raw) // 128 - 1
        assert declared == actual, (
            f"Extension count mismatch: declared={declared}, actual={actual}"
        )

    @pytest.mark.parametrize("modifier_name", sorted(_MODIFIERS))
    def test_extension_count_after_modifier(self, lg_g4, modifier_name):
        modified = _apply_modifier(lg_g4, modifier_name)
        raw = serialize(modified)
        declared = raw[126]
        actual = len(raw) // 128 - 1
        assert declared == actual, (
            f"Extension count mismatch after {modifier_name}: "
            f"declared={declared}, actual={actual}"
        )


# ===================================================================
# 9. Raw data immutability
# ===================================================================

class TestImmutability:
    """No modifier should mutate the original EdidData."""

    def test_modifier_does_not_mutate_original(self, lg_g4):
        original_raw = lg_g4.raw
        _ = set_max_frl_rate(lg_g4, 3)
        assert lg_g4.raw == original_raw

    def test_allm_does_not_mutate_original(self, lg_g4):
        original_raw = lg_g4.raw
        _ = set_allm(lg_g4, True)
        assert lg_g4.raw == original_raw

    def test_monitor_name_does_not_mutate_original(self, lg_g4):
        original_raw = lg_g4.raw
        _ = set_monitor_name(lg_g4, "Changed")
        assert lg_g4.raw == original_raw

    def test_vrr_does_not_mutate_original(self, lg_g4):
        original_raw = lg_g4.raw
        _ = set_vrr_range(lg_g4, 40, 144)
        assert lg_g4.raw == original_raw

    def test_standard_timings_does_not_mutate_original(self, lg_g4):
        original_raw = lg_g4.raw
        _ = set_standard_timings(lg_g4, [(1920, "16:9", 60)])
        assert lg_g4.raw == original_raw

    @pytest.mark.parametrize("modifier_name", sorted(_MODIFIERS))
    def test_no_mutation_any_modifier(self, lg_g4, modifier_name):
        original_raw = lg_g4.raw
        _ = _apply_modifier(lg_g4, modifier_name)
        assert lg_g4.raw == original_raw, (
            f"Modifier {modifier_name} mutated the original EdidData"
        )


# ===================================================================
# 10. Standard timing encoding/decoding round-trip
# ===================================================================

class TestStandardTimingRoundTrip:
    """Standard timing encoding must round-trip through serialize/parse."""

    @given(
        h_active=st.sampled_from(list(range(256, 2289, 8))),
        aspect=st.sampled_from(["16:10", "4:3", "5:4", "16:9"]),
        refresh=st.integers(min_value=60, max_value=123),
    )
    @settings(max_examples=200)
    @example(h_active=256, aspect="16:10", refresh=60)
    @example(h_active=256, aspect="16:10", refresh=61)
    @example(h_active=256, aspect="16:10", refresh=62)
    @example(h_active=1920, aspect="16:9", refresh=60)
    @example(h_active=2288, aspect="16:9", refresh=123)
    def test_standard_timing_round_trip(self, timing_source, h_active, aspect, refresh):
        lg_g4 = parse_edid(timing_source)
        timing = (h_active, aspect, refresh)
        if timing == (256, "16:10", 61):
            with pytest.raises(ValueError, match="0x0101"):
                set_standard_timings(lg_g4, [timing])
            return
        modified = set_standard_timings(lg_g4, [timing])
        reparsed = parse_edid(serialize(modified))
        (st0,) = reparsed.base.standard_timings
        assert st0.h_active == h_active, (
            f"h_active mismatch: expected {h_active}, got {st0.h_active}"
        )
        assert st0.aspect_ratio == aspect, (
            f"aspect_ratio mismatch: expected {aspect}, got {st0.aspect_ratio}"
        )
        assert st0.refresh_rate == refresh, (
            f"refresh_rate mismatch: expected {refresh}, got {st0.refresh_rate}"
        )

    @given(
        n=st.integers(min_value=1, max_value=8),
        refresh=st.integers(min_value=60, max_value=123),
    )
    @settings(max_examples=200)
    def test_standard_timing_count_preserved(self, timing_source, n, refresh):
        """Setting N standard timings should result in exactly N parsed back."""
        timings = [(256 + i * 8, "16:9", refresh) for i in range(n)]
        modified = set_standard_timings(parse_edid(timing_source), timings)
        reparsed = parse_edid(serialize(modified))
        parsed = [(t.h_active, t.aspect_ratio, t.refresh_rate) for t in reparsed.base.standard_timings]
        assert parsed == timings


# ===================================================================
# 11. Timing polarity invariants
# ===================================================================

class TestTimingPolarity:
    """Each timing method has specific sync polarity conventions."""

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0]),
    )
    @settings(max_examples=200)
    def test_cvt_polarity(self, width, height, refresh):
        t = calculate_cvt(width, height, refresh)
        assert t.h_sync_positive is False, "CVT: H sync should be negative"
        assert t.v_sync_positive is True, "CVT: V sync should be positive"

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0]),
    )
    @settings(max_examples=200)
    def test_cvt_rb_polarity(self, width, height, refresh):
        t = calculate_cvt_rb(width, height, refresh)
        assert t.h_sync_positive is True, "CVT-RB: H sync should be positive"
        assert t.v_sync_positive is False, "CVT-RB: V sync should be negative"

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0]),
    )
    @settings(max_examples=200)
    def test_cvt_rb2_polarity(self, width, height, refresh):
        t = calculate_cvt_rb2(width, height, refresh)
        assert t.h_sync_positive is True, "CVT-RB2: H sync should be positive"
        assert t.v_sync_positive is False, "CVT-RB2: V sync should be negative"

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
        refresh=st.sampled_from([60.0, 120.0]),
    )
    @settings(max_examples=200)
    def test_gtf_polarity(self, width, height, refresh):
        t = calculate_gtf(width, height, refresh)
        assert t.h_sync_positive is False, "GTF: H sync should be negative"
        assert t.v_sync_positive is True, "GTF: V sync should be positive"


# ===================================================================
# 12. Timing monotonicity: higher refresh -> higher pixel clock
# ===================================================================

class TestTimingMonotonicity:
    """For the same resolution, higher refresh rate means higher pixel clock."""

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
    )
    @settings(max_examples=200)
    def test_cvt_monotonic_pixel_clock(self, width, height):
        t60 = calculate_cvt(width, height, 60.0)
        t120 = calculate_cvt(width, height, 120.0)
        assert t120.pixel_clock_khz > t60.pixel_clock_khz

    @given(
        width=st.sampled_from([1920, 2560, 3840]),
        height=st.sampled_from([1080, 1440, 2160]),
    )
    @settings(max_examples=200)
    def test_cvt_rb2_monotonic_pixel_clock(self, width, height):
        t60 = calculate_cvt_rb2(width, height, 60.0)
        t120 = calculate_cvt_rb2(width, height, 120.0)
        assert t120.pixel_clock_khz > t60.pixel_clock_khz


# ===================================================================
# 13. Timing: interlaced flag preserved
# ===================================================================

class TestTimingInterlaced:
    """CVT 1.2 §5.2 halves active lines per field, adding two half-lines per frame."""

    @given(
        width=st.sampled_from([1920, 2560]),
        height=st.sampled_from([1080, 2160]),
        refresh=st.sampled_from([50.0, 60.0]),
    )
    @settings(max_examples=200)
    def test_cvt_interlaced_preserved(self, width, height, refresh):
        t = calculate_cvt(width, height, refresh, interlaced=True)
        assert t.interlaced and t.v_active == height
        assert t.v_total % 2 == 1
        assert t.as_dtd()["v_active"] == height // 2
        assert t.v_total == 2 * t.as_dtd()["v_blanking"] + height + 1
        assert t.refresh_rate == 2 * t.frame_rate
        assert abs(t.refresh_rate - refresh) < 0.5

    @given(
        width=st.sampled_from([1920, 2560]),
        height=st.sampled_from([1080, 2160]),
        refresh=st.sampled_from([50.0, 60.0]),
    )
    @settings(max_examples=200)
    def test_cvt_progressive_preserved(self, width, height, refresh):
        t = calculate_cvt(width, height, refresh, interlaced=False)
        assert t.interlaced is False


# ===================================================================
# 14. DisplayID Product Identity invariants (synthetic fixture)
# ===================================================================
#
# The LG G4 OLED fixture has a DisplayID extension but no Product
# Identification (tag 0x00) data block, so ``set_displayid_product_identity``
# raises ValueError against it.  We exercise the same invariants
# (checksum, block-size, ext-count, immutability) against a synthetic EDID
# that DOES contain a Product Identification block.  This replaces what
# used to be 4 skipped tests under the parametrized harness above.


class TestDisplayIdProductIdentityInvariants:
    """Invariants for ``set_displayid_product_identity`` against a synthetic
    DisplayID-with-product-identity EDID (LG G4 lacks tag 0x00)."""

    def _apply(self, edid):
        modified = set_displayid_product_identity(edid, manufacturer="TST")
        assert modified.raw != edid.raw
        assert modified.displayid.product_identity.manufacturer == "TST"
        return modified

    def test_checksum_valid_after_modifier(self):
        edid = _make_edid_with_product_identity()
        modified = self._apply(edid)
        raw = serialize(modified)
        assert _all_checksums_valid(raw)

    def test_block_size_preserved(self):
        edid = _make_edid_with_product_identity()
        modified = self._apply(edid)
        raw = serialize(modified)
        assert len(raw) >= 128
        assert len(raw) % 128 == 0

    def test_extension_count_after_modifier(self):
        edid = _make_edid_with_product_identity()
        modified = self._apply(edid)
        raw = serialize(modified)
        declared = raw[126]
        actual = len(raw) // 128 - 1
        assert declared == actual

    def test_no_mutation(self):
        edid = _make_edid_with_product_identity()
        original_raw = edid.raw
        _ = self._apply(edid)
        assert edid.raw == original_raw
