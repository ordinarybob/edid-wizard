"""Tests for EDID base block parsing, checksum helpers, and top-level validation."""

import os

import pytest

from edid_wizard.modifier import recalculate_checksum
from edid_wizard.parser import (
    BLOCK_SIZE,
    EDID_HEADER,
    compute_checksum,
    load_edid_file,
    parse_base_block,
    parse_edid,
    validate_checksum,
)

LG_G4_BIN = os.path.join(os.path.dirname(__file__), "..", "fixtures", "lg-g4-oled.bin")


class TestBaseBlockParsing:
    def test_manufacturer_id(self, lg_g4):
        assert lg_g4.base.manufacturer_id == "GSM"

    def test_model_code(self, lg_g4):
        assert lg_g4.base.model_code == 33485

    def test_edid_version(self, lg_g4):
        assert lg_g4.base.edid_version == 1
        assert lg_g4.base.edid_revision == 3

    def test_extension_count(self, lg_g4):
        assert lg_g4.base.extension_count == 3

    def test_checksum(self, lg_g4):
        assert lg_g4.base.checksum == 0x72

    def test_serial_number(self, lg_g4):
        assert lg_g4.base.serial_number == 0x01010101

    def test_raw_preserved(self, lg_g4, lg_g4_raw):
        assert lg_g4.base.raw == lg_g4_raw[:BLOCK_SIZE]

    def test_invalid_header_raises(self):
        bad = bytearray(BLOCK_SIZE)
        bad[127] = compute_checksum(bytes(bad))
        with pytest.raises(ValueError, match="Invalid EDID header"):
            parse_base_block(bytes(bad))

    def test_bad_checksum_raises(self, lg_g4_raw):
        bad = bytearray(lg_g4_raw[:BLOCK_SIZE])
        bad[127] ^= 0xFF  # corrupt checksum
        with pytest.raises(ValueError, match="checksum invalid"):
            parse_base_block(bytes(bad))

    def test_wrong_length_raises(self):
        with pytest.raises(ValueError, match="must be 128 bytes"):
            parse_base_block(b"\x00" * 64)


class TestChecksum:
    def test_compute_checksum_base(self, lg_g4_raw):
        block = lg_g4_raw[:BLOCK_SIZE]
        assert compute_checksum(block) == block[127]

    def test_validate_checksum_all_blocks(self, lg_g4_raw):
        for i in range(len(lg_g4_raw) // BLOCK_SIZE):
            block = lg_g4_raw[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
            assert validate_checksum(block)

    def test_recalculate_checksum(self, lg_g4_raw):
        block = bytearray(lg_g4_raw[:BLOCK_SIZE])
        block[127] = 0x00  # corrupt
        fixed = recalculate_checksum(bytes(block))
        assert validate_checksum(fixed)
        assert fixed[127] == lg_g4_raw[127]

    def test_validate_wrong_length(self):
        with pytest.raises(ValueError):
            validate_checksum(b"\x00" * 64)


class TestEdidValidation:
    def test_not_multiple_of_128(self):
        with pytest.raises(ValueError, match="not a multiple"):
            parse_edid(b"\x00" * 100)

    def test_empty_data(self):
        with pytest.raises(ValueError, match="not a multiple"):
            parse_edid(b"")

    def test_load_file(self):
        edid = load_edid_file(LG_G4_BIN)
        assert edid.base.manufacturer_id == "GSM"

    def test_load_file_not_found(self):
        with pytest.raises(OSError):
            load_edid_file("/nonexistent/path.bin")


def _make_base_block_with_descriptors(*descriptors):
    """Build a minimal valid 128-byte base block with up to 4 descriptors.

    Each descriptor must be exactly 18 bytes.  Unused slots are zero-filled.
    """
    block = bytearray(BLOCK_SIZE)
    block[:8] = EDID_HEADER
    block[18] = 1   # EDID version
    block[19] = 3   # EDID revision
    block[126] = 0  # no extensions

    for i, desc in enumerate(descriptors):
        assert len(desc) == 18
        block[54 + i * 18:54 + (i + 1) * 18] = desc

    block[127] = compute_checksum(bytes(block))
    return bytes(block)


class TestBaseBlockDescriptors:
    """Tests for DTD and display descriptor parsing in the base block."""

    def test_fixture_dtd_count(self, lg_g4):
        assert len(lg_g4.base.detailed_timings) == 2

    def test_fixture_dtd1(self, lg_g4):
        dtd = lg_g4.base.detailed_timings[0]
        assert dtd.pixel_clock_khz == 594000
        assert dtd.h_active == 3840
        assert dtd.h_blanking == 560
        assert dtd.v_active == 2160
        assert dtd.v_blanking == 90
        assert dtd.h_front_porch == 176
        assert dtd.h_sync_width == 88
        assert dtd.v_front_porch == 8
        assert dtd.v_sync_width == 10
        assert dtd.h_image_size_mm == 1600
        assert dtd.v_image_size_mm == 900
        assert dtd.h_sync_positive is True
        assert dtd.v_sync_positive is True
        assert dtd.interlaced is False

    def test_fixture_dtd2(self, lg_g4):
        dtd = lg_g4.base.detailed_timings[1]
        assert dtd.pixel_clock_khz == 497750
        assert dtd.h_active == 2560
        assert dtd.h_blanking == 160
        assert dtd.v_active == 1440
        assert dtd.v_blanking == 85
        assert dtd.h_front_porch == 48
        assert dtd.h_sync_width == 32
        assert dtd.v_front_porch == 3
        assert dtd.v_sync_width == 5
        assert dtd.h_image_size_mm == 1600
        assert dtd.v_image_size_mm == 900
        assert dtd.h_sync_positive is True
        assert dtd.v_sync_positive is True
        assert dtd.interlaced is False

    def test_fixture_monitor_name(self, lg_g4):
        assert lg_g4.base.monitor_name == "LG TV SSCR2"

    def test_fixture_range_limits(self, lg_g4):
        rl = lg_g4.base.display_range_limits
        assert rl is not None
        assert rl.min_v_rate_hz == 24
        assert rl.max_v_rate_hz == 144
        assert rl.min_h_rate_khz == 30
        assert rl.max_h_rate_khz == 255
        assert rl.max_pixel_clock_mhz == 1340

    def test_fixture_no_serial(self, lg_g4):
        assert lg_g4.base.monitor_serial is None

    def test_synthetic_monitor_serial(self):
        desc = bytearray(18)
        desc[0] = 0x00
        desc[1] = 0x00
        desc[2] = 0x00
        desc[3] = 0xFF  # serial tag
        desc[4] = 0x00
        serial_text = b"SN12345678\n  "
        desc[5:18] = serial_text
        block = _make_base_block_with_descriptors(bytes(desc))
        parsed = parse_base_block(block)
        assert parsed.monitor_serial == "SN12345678"

    def test_synthetic_interlaced_timing(self):
        # Build a minimal DTD with interlaced flag set
        desc = bytearray(18)
        # pixel clock = 1 (non-zero to mark as DTD)
        desc[0] = 0x01
        desc[1] = 0x00
        # Set interlaced flag (bit 7 of byte 17)
        desc[17] = 0x80
        block = _make_base_block_with_descriptors(bytes(desc))
        parsed = parse_base_block(block)
        assert len(parsed.detailed_timings) == 1
        assert parsed.detailed_timings[0].interlaced is True
        assert parsed.detailed_timings[0].pixel_clock_khz == 10

    def test_descriptor_text_strip(self):
        desc = bytearray(18)
        desc[3] = 0xFC  # monitor name tag
        desc[5:18] = b"Hello World  "
        block = _make_base_block_with_descriptors(bytes(desc))
        parsed = parse_base_block(block)
        assert parsed.monitor_name == "Hello World"


class TestBaseBlockFeatures:
    """Tests for base block feature flag parsing (bytes 16-17, 20-24)."""

    def test_features_present(self, lg_g4):
        assert lg_g4.base.features is not None

    def test_is_digital(self, lg_g4):
        assert lg_g4.base.features.video_input.is_digital is True

    def test_gamma(self, lg_g4):
        assert lg_g4.base.features.gamma == pytest.approx(2.2)

    def test_screen_dimensions(self, lg_g4):
        assert lg_g4.base.features.screen_width_cm == 160
        assert lg_g4.base.features.screen_height_cm == 90

    def test_manufacture_date(self, lg_g4):
        assert lg_g4.base.features.manufacture_week == 1
        assert lg_g4.base.features.manufacture_year == 2024

    def test_dpms_flags(self, lg_g4):
        assert lg_g4.base.features.dpms_standby is False
        assert lg_g4.base.features.dpms_suspend is False
        assert lg_g4.base.features.dpms_active_off is False

    def test_color_type_digital(self, lg_g4):
        assert lg_g4.base.features.color_type == "RGB 4:4:4 + YCrCb 4:4:4"

    def test_preferred_timing(self, lg_g4):
        assert lg_g4.base.features.preferred_timing_native is True

    def test_srgb_default(self, lg_g4):
        assert lg_g4.base.features.srgb_default is False

    def test_continuous_frequency(self, lg_g4):
        assert lg_g4.base.features.continuous_frequency is False

    def test_analog_input(self):
        """Synthetic analog EDID: byte 20 bit 7 cleared."""
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1   # EDID version
        block[19] = 3   # EDID revision
        block[16] = 25  # week 25
        block[17] = 30  # year = 2020
        block[20] = 0x00  # analog (bit 7 = 0)
        block[21] = 50   # width cm
        block[22] = 30   # height cm
        block[23] = 120  # gamma = 2.2
        block[24] = 0xE9  # DPMS all on, color_type=01 (RGB), srgb=False, pref=False, cont=True
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))

        assert parsed.features is not None
        assert parsed.features.video_input.is_digital is False
        assert parsed.features.video_input.bit_depth is None
        assert parsed.features.video_input.interface is None
        assert parsed.features.screen_width_cm == 50
        assert parsed.features.screen_height_cm == 30
        assert parsed.features.gamma == pytest.approx(2.2)
        assert parsed.features.dpms_standby is True
        assert parsed.features.dpms_suspend is True
        assert parsed.features.dpms_active_off is True
        assert parsed.features.color_type == "RGB"
        assert parsed.features.continuous_frequency is True
        assert parsed.features.manufacture_week == 25
        assert parsed.features.manufacture_year == 2020

    def test_gamma_ff_is_none(self):
        """Gamma byte 0xFF means 'defined in extension' -> None."""
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        block[20] = 0x80  # digital
        block[23] = 0xFF  # gamma in extension
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))
        assert parsed.features.gamma is None

class TestEstablishedTimings:
    """Tests for established timings bitmap parsing (bytes 35-37)."""

    def test_established_timings_populated(self, lg_g4):
        assert len(lg_g4.base.established_timings) > 0

    def test_known_modes_present(self, lg_g4):
        et = lg_g4.base.established_timings
        # LG G4 bytes 35-37 = 0xa1 0x08 0x00
        # byte 35 = 10100001: 720x400@70, 640x480@60, 800x600@60
        # byte 36 = 00001000: 1024x768@60
        assert "720x400@70" in et
        assert "640x480@60" in et
        assert "800x600@60" in et
        assert "1024x768@60" in et

    def test_absent_modes(self, lg_g4):
        et = lg_g4.base.established_timings
        assert "640x480@72" not in et
        assert "1280x1024@75" not in et
        assert "1152x870@75" not in et

    def test_synthetic_all_zeros(self):
        """No established timings when bytes 35-37 are all zero."""
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))
        assert parsed.established_timings == []


class TestStandardTimings:
    """Tests for standard timing entry parsing (bytes 38-53)."""

    def test_standard_timings_populated(self, lg_g4):
        assert len(lg_g4.base.standard_timings) > 0

    def test_unused_entries_skipped(self, lg_g4):
        # LG G4 has 6 valid entries and 2 unused (0x0101)
        assert len(lg_g4.base.standard_timings) == 6

    def test_first_entry(self, lg_g4):
        st = lg_g4.base.standard_timings[0]
        # Entry 0: 0x31 0x40 -> h=640, 4:3, 60Hz
        assert st.h_active == 640
        assert st.aspect_ratio == "4:3"
        assert st.refresh_rate == 60

    def test_1920_entry(self, lg_g4):
        st = lg_g4.base.standard_timings[5]
        # Entry 5: 0xd1 0xc0 -> h=1920, 16:9, 60Hz
        assert st.h_active == 1920
        assert st.aspect_ratio == "16:9"
        assert st.refresh_rate == 60

    def test_aspect_ratio_5_4(self, lg_g4):
        st = lg_g4.base.standard_timings[4]
        # Entry 4: 0x81 0x80 -> h=1280, 5:4, 60Hz
        assert st.h_active == 1280
        assert st.aspect_ratio == "5:4"
        assert st.refresh_rate == 60

    def test_synthetic_all_unused(self):
        """All 0x0101 entries result in empty list."""
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        for i in range(8):
            block[38 + i * 2] = 0x01
            block[38 + i * 2 + 1] = 0x01
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))
        assert parsed.standard_timings == []


class TestChromaticity:
    """Tests for chromaticity coordinate parsing (bytes 25-34)."""

    def test_chromaticity_present(self, lg_g4):
        assert lg_g4.base.chromaticity is not None

    def test_coordinates_in_range(self, lg_g4):
        c = lg_g4.base.chromaticity
        for val in [c.red_x, c.red_y, c.green_x, c.green_y,
                    c.blue_x, c.blue_y, c.white_x, c.white_y]:
            assert 0.0 <= val <= 1.0

    def test_red_coordinates(self, lg_g4):
        c = lg_g4.base.chromaticity
        assert c.red_x == pytest.approx(0.6396, abs=0.002)
        assert c.red_y == pytest.approx(0.3301, abs=0.002)

    def test_green_coordinates(self, lg_g4):
        c = lg_g4.base.chromaticity
        assert c.green_x == pytest.approx(0.2998, abs=0.002)
        assert c.green_y == pytest.approx(0.5996, abs=0.002)

    def test_blue_coordinates(self, lg_g4):
        c = lg_g4.base.chromaticity
        assert c.blue_x == pytest.approx(0.1504, abs=0.002)
        assert c.blue_y == pytest.approx(0.0596, abs=0.002)

    def test_white_point(self, lg_g4):
        c = lg_g4.base.chromaticity
        assert c.white_x == pytest.approx(0.3125, abs=0.002)
        assert c.white_y == pytest.approx(0.3291, abs=0.002)


class TestBaseBlockFeaturesExtended:
    """Extended tests for base block feature flag parsing."""

    def test_digital_interface_displayport(self):
        """Synthetic digital EDID with DisplayPort interface."""
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        block[20] = 0x80 | (2 << 4) | 5  # digital, 8-bit, DisplayPort
        block[23] = 100  # gamma = 2.0
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))

        vi = parsed.features.video_input
        assert vi.is_digital is True
        assert vi.bit_depth == 8
        assert vi.interface == "DisplayPort"
