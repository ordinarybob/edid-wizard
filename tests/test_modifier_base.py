"""Tests for edid_wizard.modifier.base — base block modifier functions."""

import pytest

from edid_wizard.layout import checksum_block
from edid_wizard.modifier import (
    set_base_features,
    set_chromaticity,
    set_display_range_limits,
    set_established_timings,
    set_manufacturer_id,
    set_monitor_name,
    set_standard_timings,
)
from edid_wizard.parser import BLOCK_SIZE, parse_edid, validate_checksum


@pytest.fixture
def edid14(lg_g4):
    raw = bytearray(lg_g4.raw)
    raw[19] = 4
    raw[:128] = checksum_block(bytes(raw[:128]))
    return parse_edid(bytes(raw))


class TestSetDisplayRangeLimits:
    def test_modify_min_v_rate(self, lg_g4):
        result = set_display_range_limits(lg_g4, min_v_rate_hz=48)
        assert result.base.display_range_limits.min_v_rate_hz == 48

    def test_modify_max_v_rate(self, lg_g4):
        result = set_display_range_limits(lg_g4, max_v_rate_hz=144)
        assert result.base.display_range_limits.max_v_rate_hz == 144

    def test_modify_min_h_rate(self, lg_g4):
        result = set_display_range_limits(lg_g4, min_h_rate_khz=30)
        assert result.base.display_range_limits.min_h_rate_khz == 30

    def test_modify_max_h_rate(self, lg_g4):
        result = set_display_range_limits(lg_g4, max_h_rate_khz=200)
        assert result.base.display_range_limits.max_h_rate_khz == 200

    def test_modify_max_pixel_clock(self, lg_g4):
        result = set_display_range_limits(lg_g4, max_pixel_clock_mhz=600)
        assert result.base.display_range_limits.max_pixel_clock_mhz == 600

    def test_modify_multiple_fields(self, lg_g4):
        result = set_display_range_limits(
            lg_g4, min_v_rate_hz=40, max_v_rate_hz=240, max_pixel_clock_mhz=1200,
        )
        limits = result.base.display_range_limits
        assert limits.min_v_rate_hz == 40
        assert limits.max_v_rate_hz == 240
        assert limits.max_pixel_clock_mhz == 1200

    def test_none_preserves_values(self, lg_g4):
        original = lg_g4.base.display_range_limits
        result = set_display_range_limits(lg_g4)
        limits = result.base.display_range_limits
        assert limits.min_v_rate_hz == original.min_v_rate_hz
        assert limits.max_v_rate_hz == original.max_v_rate_hz
        assert limits.min_h_rate_khz == original.min_h_rate_khz
        assert limits.max_h_rate_khz == original.max_h_rate_khz
        assert limits.max_pixel_clock_mhz == original.max_pixel_clock_mhz

    def test_invalid_min_v_rate(self, lg_g4):
        with pytest.raises(ValueError, match="min_v_rate_hz"):
            set_display_range_limits(lg_g4, min_v_rate_hz=0)

    def test_invalid_max_pixel_clock_not_multiple_of_10(self, lg_g4):
        with pytest.raises(ValueError, match="multiple of 10"):
            set_display_range_limits(lg_g4, max_pixel_clock_mhz=555)

    def test_invalid_max_pixel_clock_too_low(self, lg_g4):
        with pytest.raises(ValueError, match="max_pixel_clock_mhz"):
            set_display_range_limits(lg_g4, max_pixel_clock_mhz=0)

    def test_checksum_valid(self, lg_g4):
        result = set_display_range_limits(lg_g4, min_v_rate_hz=50)
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestSetEstablishedTimings:
    def test_set_single_timing(self, lg_g4):
        result = set_established_timings(lg_g4, ["640x480@60"])
        assert result.base.established_timings == ["640x480@60"]

    def test_set_multiple_timings(self, lg_g4):
        timings = ["720x400@70", "640x480@60", "1024x768@60"]
        result = set_established_timings(lg_g4, timings)
        assert set(result.base.established_timings) == set(timings)

    def test_clear_all_timings(self, lg_g4):
        result = set_established_timings(lg_g4, [])
        assert result.base.established_timings == []

    def test_unknown_timing_raises(self, lg_g4):
        with pytest.raises(ValueError, match="Unknown established timing"):
            set_established_timings(lg_g4, ["9999x9999@999"])

    def test_bitmap_round_trip(self, lg_g4):
        all_timings = [
            "720x400@70", "720x400@88", "640x480@60", "640x480@67",
            "640x480@72", "640x480@75", "800x600@56", "800x600@60",
            "800x600@72", "800x600@75", "832x624@75", "1024x768@87i",
            "1024x768@60", "1024x768@70", "1024x768@75", "1280x1024@75",
            "1152x870@75",
        ]
        result = set_established_timings(lg_g4, all_timings)
        assert set(result.base.established_timings) == set(all_timings)

    def test_checksum_valid(self, lg_g4):
        result = set_established_timings(lg_g4, ["640x480@60"])
        assert validate_checksum(result.raw[:BLOCK_SIZE])

    # L5 regression: set_established_timings used to reject user-friendly
    # label variants (whitespace, 'Hz' suffix, uppercase 'X'). Pin the literal
    # historical-bug shapes — each variant must produce identical bytes to
    # the canonical '720x400@70' form.
    def test_l5_accepts_label_variants(self, lg_g4):
        canonical = set_established_timings(lg_g4, ["720x400@70"]).raw[:BLOCK_SIZE]
        variants = [
            "720x400 @ 70 Hz",
            "720X400@70HZ",
            "720 x 400 @ 70 Hz",
            "720x400@70Hz",
            " 720x400@70 ",
            "720x400@70hz",
        ]
        for v in variants:
            result = set_established_timings(lg_g4, [v]).raw[:BLOCK_SIZE]
            assert result == canonical, f"variant {v!r} did not canonicalize"

    def test_l5_accepts_interlace_label_variants(self, lg_g4):
        canonical = set_established_timings(lg_g4, ["1024x768@87i"]).raw[:BLOCK_SIZE]
        for v in ["1024X768@87I", "1024 x 768 @ 87i", "1024x768@87i "]:
            result = set_established_timings(lg_g4, [v]).raw[:BLOCK_SIZE]
            assert result == canonical, f"interlace variant {v!r} did not canonicalize"


class TestSetStandardTimings:
    def test_set_single_timing(self, lg_g4):
        result = set_standard_timings(lg_g4, [(1920, "16:9", 60)])
        assert len(result.base.standard_timings) == 1
        st = result.base.standard_timings[0]
        assert st.h_active == 1920
        assert st.aspect_ratio == "16:9"
        assert st.refresh_rate == 60

    def test_set_multiple_timings(self, lg_g4):
        entries = [
            (1280, "16:9", 60),
            (1920, "16:9", 60),
            (1024, "4:3", 75),
        ]
        result = set_standard_timings(lg_g4, entries)
        assert len(result.base.standard_timings) == 3

    def test_unused_slots_filled(self, lg_g4):
        result = set_standard_timings(lg_g4, [(1920, "16:9", 60)])
        # Only 1 timing parsed, remaining 7 are unused (0x01 0x01)
        raw = result.raw
        for i in range(1, 8):
            offset = 38 + i * 2
            assert raw[offset] == 0x01 and raw[offset + 1] == 0x01

    def test_empty_list_clears_all(self, lg_g4):
        result = set_standard_timings(lg_g4, [])
        assert result.base.standard_timings == []

    def test_too_many_timings_raises(self, lg_g4):
        timings = [(1920, "16:9", 60)] * 9
        with pytest.raises(ValueError, match="At most 8"):
            set_standard_timings(lg_g4, timings)

    def test_invalid_aspect_ratio(self, lg_g4):
        with pytest.raises(ValueError, match="aspect_ratio"):
            set_standard_timings(lg_g4, [(1920, "21:9", 60)])

    def test_invalid_h_active(self, lg_g4):
        with pytest.raises(ValueError, match="h_active"):
            set_standard_timings(lg_g4, [(100, "16:9", 60)])

    def test_invalid_refresh_rate(self, lg_g4):
        with pytest.raises(ValueError, match="refresh_rate"):
            set_standard_timings(lg_g4, [(1920, "16:9", 30)])

    def test_unused_slot_sentinel_collision_rejected(self, lg_g4):
        """The only valid field tuple that encodes to 0x0101 is rejected."""
        with pytest.raises(ValueError, match="unused-slot sentinel"):
            set_standard_timings(lg_g4, [(256, "16:10", 61)])

    def test_round_trip_all_aspects(self, lg_g4):
        entries = [
            (1920, "16:10", 60),
            (1024, "4:3", 75),
            (1280, "5:4", 60),
            (1920, "16:9", 120),
        ]
        result = set_standard_timings(lg_g4, entries)
        for i, (h, ar, rr) in enumerate(entries):
            st = result.base.standard_timings[i]
            assert st.h_active == h
            assert st.aspect_ratio == ar
            assert st.refresh_rate == rr

    def test_checksum_valid(self, lg_g4):
        result = set_standard_timings(lg_g4, [(1920, "16:9", 60)])
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestSetChromaticity:
    def test_set_red_x(self, lg_g4):
        result = set_chromaticity(lg_g4, red_x=0.640)
        assert abs(result.base.chromaticity.red_x - 0.640) < 0.002

    def test_set_all_coordinates(self, lg_g4):
        result = set_chromaticity(
            lg_g4,
            red_x=0.640, red_y=0.330,
            green_x=0.300, green_y=0.600,
            blue_x=0.150, blue_y=0.060,
            white_x=0.312, white_y=0.329,
        )
        chrom = result.base.chromaticity
        assert abs(chrom.red_x - 0.640) < 0.002
        assert abs(chrom.red_y - 0.330) < 0.002
        assert abs(chrom.green_x - 0.300) < 0.002
        assert abs(chrom.green_y - 0.600) < 0.002
        assert abs(chrom.blue_x - 0.150) < 0.002
        assert abs(chrom.blue_y - 0.060) < 0.002
        assert abs(chrom.white_x - 0.312) < 0.002
        assert abs(chrom.white_y - 0.329) < 0.002

    def test_none_preserves_values(self, lg_g4):
        original = lg_g4.base.chromaticity
        result = set_chromaticity(lg_g4)
        chrom = result.base.chromaticity
        assert chrom.red_x == original.red_x
        assert chrom.red_y == original.red_y

    def test_invalid_value_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0.0-1.0"):
            set_chromaticity(lg_g4, red_x=1.5)

    def test_invalid_value_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0.0-1.0"):
            set_chromaticity(lg_g4, blue_y=-0.1)

    def test_checksum_valid(self, lg_g4):
        result = set_chromaticity(lg_g4, red_x=0.5, green_y=0.5)
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestSetBaseFeatures:
    def test_set_screen_width(self, lg_g4):
        result = set_base_features(lg_g4, screen_width_cm=80)
        assert result.base.features.screen_width_cm == 80

    def test_set_screen_height(self, lg_g4):
        result = set_base_features(lg_g4, screen_height_cm=45)
        assert result.base.features.screen_height_cm == 45

    def test_set_gamma(self, lg_g4):
        result = set_base_features(lg_g4, gamma=2.2)
        assert abs(result.base.features.gamma - 2.2) < 0.02

    def test_set_dpms_standby(self, lg_g4):
        result = set_base_features(lg_g4, dpms_standby=True)
        assert result.base.features.dpms_standby is True
        result2 = set_base_features(result, dpms_standby=False)
        assert result2.base.features.dpms_standby is False

    def test_set_dpms_suspend(self, lg_g4):
        result = set_base_features(lg_g4, dpms_suspend=True)
        assert result.base.features.dpms_suspend is True

    def test_set_dpms_active_off(self, lg_g4):
        result = set_base_features(lg_g4, dpms_active_off=True)
        assert result.base.features.dpms_active_off is True

    def test_none_preserves_values(self, lg_g4):
        original = lg_g4.base.features
        result = set_base_features(lg_g4)
        assert result.base.features.screen_width_cm == original.screen_width_cm
        assert result.base.features.screen_height_cm == original.screen_height_cm
        assert result.base.features.gamma == original.gamma

    def test_invalid_screen_width(self, lg_g4):
        with pytest.raises(ValueError, match="screen_width_cm"):
            set_base_features(lg_g4, screen_width_cm=256)

    def test_invalid_gamma_too_low(self, lg_g4):
        with pytest.raises(ValueError, match="gamma"):
            set_base_features(lg_g4, gamma=0.5)

    def test_checksum_valid(self, lg_g4):
        result = set_base_features(lg_g4, screen_width_cm=100, gamma=2.4)
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestSetBaseFeaturesDigitalBitDepth:
    """W7.A — digital_bit_depth kwarg (byte 20 bits 4-6, EDID 1.4 §3.6.1)."""

    def test_set_digital_bit_depth_writes_byte20_bits_4_to_6(self, edid14):
        for value in range(7):
            # Pre-mark unrelated bits in byte 20 to confirm preservation.
            original_byte20 = edid14.raw[20]
            result = set_base_features(edid14, digital_bit_depth=value)
            new_byte20 = result.raw[20]
            # Bits 4-6 equal value
            assert (new_byte20 >> 4) & 0x07 == value, (
                f"bits 4-6 of byte 20 should be {value}, got "
                f"{(new_byte20 >> 4) & 0x07}"
            )
            # Bit 7 preserved
            assert new_byte20 & 0x80 == original_byte20 & 0x80
            # Bits 0-3 preserved
            assert new_byte20 & 0x0F == original_byte20 & 0x0F

    def test_set_digital_bit_depth_rejects_above_7(self, edid14):
        with pytest.raises(ValueError, match="digital_bit_depth"):
            set_base_features(edid14, digital_bit_depth=8)

    def test_set_digital_bit_depth_rejects_negative(self, edid14):
        with pytest.raises(ValueError, match="digital_bit_depth"):
            set_base_features(edid14, digital_bit_depth=-1)

    def test_set_digital_bit_depth_rejects_non_int(self, edid14):
        with pytest.raises((TypeError, ValueError)):
            set_base_features(edid14, digital_bit_depth="8")  # type: ignore[arg-type]

    def test_set_digital_bit_depth_rejects_bool(self, edid14):
        # bool is a subclass of int; reject explicitly to avoid surprises.
        with pytest.raises((TypeError, ValueError)):
            set_base_features(edid14, digital_bit_depth=True)  # type: ignore[arg-type]

    def test_set_digital_bit_depth_rejects_analog_input(self, edid14):
        # Force the underlying byte 20 to analog (bit 7 = 0) by direct
        # construction of an EdidData with a modified base block.
        raw = bytearray(edid14.raw)
        raw[20] = raw[20] & 0x7F  # clear bit 7
        # Recompute base checksum so we can re-parse.
        from edid_wizard.modifier._common import (
            rebuild_base_edid,
            recalculate_checksum,
        )
        new_base = recalculate_checksum(bytes(raw[:BLOCK_SIZE]))
        analog_edid = rebuild_base_edid(edid14, new_base)
        with pytest.raises(ValueError, match="analog"):
            set_base_features(analog_edid, digital_bit_depth=2)

    def test_set_digital_bit_depth_preserves_other_fields(self, edid14):
        original = edid14.base.features
        result = set_base_features(
            edid14,
            screen_width_cm=80,
            screen_height_cm=45,
            gamma=2.2,
            dpms_standby=True,
            dpms_suspend=True,
            dpms_active_off=True,
            digital_bit_depth=3,
        )
        # Bit depth written
        assert (result.raw[20] >> 4) & 0x07 == 3
        # Round-trip via parser: bit_depth code 3 -> 10 bpc
        assert result.base.features.video_input.bit_depth == 10
        # Other fields unchanged from what we set / preserved
        assert result.base.features.screen_width_cm == 80
        assert result.base.features.screen_height_cm == 45
        assert abs(result.base.features.gamma - 2.2) < 0.02
        assert result.base.features.dpms_standby is True
        assert result.base.features.dpms_suspend is True
        assert result.base.features.dpms_active_off is True
        # Digital interface bits (0-3) preserved
        assert result.raw[20] & 0x0F == edid14.raw[20] & 0x0F
        # original used to satisfy linter
        _ = original

    def test_set_digital_bit_depth_none_preserves_bits(self, edid14):
        result = set_base_features(edid14)
        assert result.raw[20] == edid14.raw[20]

    def test_set_digital_bit_depth_checksum_valid(self, edid14):
        result = set_base_features(edid14, digital_bit_depth=2)
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestExistingModifiersPreserved:
    """Verify new modifiers don't break existing base modifiers."""

    def test_manufacturer_id_after_range_limits(self, lg_g4):
        result = set_display_range_limits(lg_g4, min_v_rate_hz=48)
        result2 = set_manufacturer_id(result, "TST")
        assert result2.base.manufacturer_id == "TST"
        assert result2.base.display_range_limits.min_v_rate_hz == 48

    def test_monitor_name_after_established(self, lg_g4):
        result = set_established_timings(lg_g4, ["640x480@60"])
        result2 = set_monitor_name(result, "TestMonitor")
        assert result2.base.monitor_name == "TestMonitor"
        assert "640x480@60" in result2.base.established_timings

    def test_chain_all_new_modifiers(self, lg_g4):
        result = lg_g4
        result = set_display_range_limits(result, min_v_rate_hz=48)
        result = set_established_timings(result, ["640x480@60", "1024x768@60"])
        result = set_standard_timings(result, [(1920, "16:9", 60)])
        result = set_chromaticity(result, red_x=0.640)
        result = set_base_features(result, screen_width_cm=80, gamma=2.2)
        # Verify all changes persisted
        assert result.base.display_range_limits.min_v_rate_hz == 48
        assert set(result.base.established_timings) == {"640x480@60", "1024x768@60"}
        assert result.base.standard_timings[0].h_active == 1920
        assert abs(result.base.chromaticity.red_x - 0.640) < 0.002
        assert result.base.features.screen_width_cm == 80
        assert validate_checksum(result.raw[:BLOCK_SIZE])


class TestDisplayRangeOffsets:
    """VESA E-EDID A2 Table 3.26. Offset bits represent rates in 256–510."""

    @staticmethod
    def _force_offsets_byte(edid, flags):
        raw = bytearray(edid.raw)
        assert raw[90:94] == b"\0\0\0\xfd"
        raw[94] = flags
        raw[:128] = checksum_block(bytes(raw[:128]))
        return parse_edid(bytes(raw))

    @pytest.mark.parametrize("flags", [0x00, 0x02, 0x03, 0x08, 0x0A, 0x0B, 0x0C, 0x0E, 0x0F])
    def test_absolute_rates_and_literal_conversion(self, edid14, flags):
        edid = self._force_offsets_byte(edid14, flags)
        values = [n + (255 if flags & (1 << i) else 0) for i, n in enumerate([24, 144, 30, 255])]
        limits = edid.base.display_range_limits
        assert [limits.min_v_rate_hz, limits.max_v_rate_hz, limits.min_h_rate_khz, limits.max_h_rate_khz] == values
        clock = set_display_range_limits(edid, max_pixel_clock_mhz=600)
        assert clock.raw[94:99] == edid.raw[94:99]
        assert clock.base.display_range_limits.max_pixel_clock_mhz == 600
        horizontal = set_display_range_limits(edid, min_h_rate_khz=30, max_h_rate_khz=200)
        assert horizontal.raw[94:99] == bytes([flags & 3, 24, 144, 30, 200])
        vertical = set_display_range_limits(edid, min_v_rate_hz=40, max_v_rate_hz=240)
        assert vertical.raw[94:99] == bytes([flags & 12, 40, 240, 30, 255])
        assert validate_checksum(vertical.base.raw)

    def test_two_axes_above_255(self, edid14):
        high = set_display_range_limits(edid14, max_v_rate_hz=360, max_h_rate_khz=400)
        assert high.raw[94:99] == bytes([10, 24, 105, 30, 145])
        assert high.base.display_range_limits.max_v_rate_hz == 360
        assert high.base.display_range_limits.max_h_rate_khz == 400
        both = set_display_range_limits(high, min_v_rate_hz=256, min_h_rate_khz=300)
        assert both.raw[94:99] == bytes([15, 1, 105, 45, 145])
        with pytest.raises(ValueError, match="min_v_rate_hz"):
            set_display_range_limits(both, max_v_rate_hz=100)
        with pytest.raises(ValueError, match="min_h_rate_khz"):
            set_display_range_limits(both, max_h_rate_khz=200)
        low = set_display_range_limits(both, min_v_rate_hz=40, min_h_rate_khz=30)
        assert low.raw[94:99] == bytes([10, 40, 105, 30, 145])

    @pytest.mark.parametrize("flags", [1, 4, 5, 6, 7, 9, 13, 16, 255])
    def test_reserved_offsets_are_never_edited(self, edid14, flags):
        edid = self._force_offsets_byte(edid14, flags)
        assert edid.base.display_range_limits is None
        with pytest.raises(ValueError, match="rate offsets"):
            set_display_range_limits(edid, max_v_rate_hz=100)

    @pytest.mark.parametrize("flags", [2, 3, 8, 12, 15])
    def test_pre_14_does_not_allow_offsets(self, lg_g4, flags):
        edid = self._force_offsets_byte(lg_g4, flags)
        with pytest.raises(ValueError, match="rate offsets"):
            set_display_range_limits(edid, min_v_rate_hz=40)
