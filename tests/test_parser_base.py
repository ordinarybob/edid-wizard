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
from edid_wizard.parser.base import _parse_chromaticity, _parse_detailed_timing, _parse_features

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
        with pytest.raises(ValueError, match="empty"):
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
        assert lg_g4.base.features.color_type == "RGB"  # EDID 1.3 Table 3.11

    def test_preferred_timing(self, lg_g4):
        assert lg_g4.base.features.preferred_timing_present is True
        assert lg_g4.base.features.preferred_timing_native is False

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
        assert parsed.features.default_gtf is True
        assert parsed.features.continuous_frequency is False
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


class TestParseStandardTimingsZeroSentinel:
    """Regression tests for R-S25-NARROW-DISC Wave C.1.

    The pre-fix _parse_standard_timings only treated 0x01 0x01 as the unused
    sentinel.  Real-world EDIDs (Samsung, AOC, etc.) leave unused slots as
    0x00 0x00, which the old code decoded as a phantom
    StandardTiming(h_active=248, aspect_ratio='16:10', refresh_rate=60) for
    every zero-padded slot.  The fix also rejects slots whose decoded
    h_active falls outside the VESA E-EDID 1.4 valid range [256, 2288].
    """

    def _build_block_with_standard_timings(self, slot_bytes):
        """Build a minimal valid base block with the given 16 bytes (8 slots) at 38..53."""
        assert len(slot_bytes) == 16
        block = bytearray(BLOCK_SIZE)
        block[:8] = EDID_HEADER
        block[18] = 1   # EDID version
        block[19] = 3   # EDID revision
        block[38:54] = bytes(slot_bytes)
        block[127] = compute_checksum(bytes(block))
        return bytes(block)

    def test_zero_padded_slots_do_not_produce_phantom_entries(self):
        """LITERAL audit minimal_repro_sketch.

        One real standard timing followed by 7 slots of 0x00 0x00.
        The pre-fix code emitted 1 real + 7 phantom (248, 16:10, 60).
        The fixed code must emit only the 1 real entry.
        """
        # Slot 0: 0x71 0xE2 encodes 1152 pixels, 16:9 at 94 Hz.
        # That's still in [256, 2288] and a valid timing — the real-vs-phantom
        # distinction is what we are testing.
        slots = bytearray(16)
        slots[0] = 0x71
        slots[1] = 0xE2
        # slots[2..15] remain 0x00 — the zero-pad pattern the audit calls out
        block = self._build_block_with_standard_timings(bytes(slots))
        parsed = parse_base_block(block)
        assert len(parsed.standard_timings) == 1, (
            f"Expected 1 real entry, got {len(parsed.standard_timings)}: "
            f"{parsed.standard_timings}"
        )
        # And explicitly assert the phantom 248x?@60 entry is NOT present.
        for st in parsed.standard_timings:
            assert not (st.h_active == 248 and st.refresh_rate == 60), (
                f"Phantom zero-padded entry surfaced: {st}"
            )

    def test_spec_unused_sentinel_still_skipped(self):
        """Backward-compat: the spec 0x01 0x01 sentinel must continue to skip slots."""
        slots = bytearray(16)
        # Slot 0: real timing (0x71 0xE2 -> 1152, 16:9, 94Hz)
        slots[0] = 0x71
        slots[1] = 0xE2
        # Slots 1-7: 0x01 0x01 spec unused
        for i in range(1, 8):
            slots[i * 2] = 0x01
            slots[i * 2 + 1] = 0x01
        block = self._build_block_with_standard_timings(bytes(slots))
        parsed = parse_base_block(block)
        assert len(parsed.standard_timings) == 1

    def test_out_of_range_h_active_rejected(self):
        """A slot whose decoded h_active falls outside [256, 2288] is rejected.

        b0 = 0xFF -> h_active = (0xFF + 31) * 8 = (255 + 31) * 8 = 2288 (boundary, valid)
        b0 = 0x00 with non-zero b1 -> h_active = 248 < 256 (out of range, reject)
        We also need a case > 2288 — but b0 is a single byte so max is
        (255 + 31) * 8 = 2288, which is the upper boundary itself.  So we
        validate the lower bound with b0=0x00 b1=0x80 (would otherwise decode
        to phantom h=248 with non-zero b1 so it bypasses the 0x00 0x00 skip).
        """
        slots = bytearray(16)
        # Slot 0: real timing (0x71 0xE2)
        slots[0] = 0x71
        slots[1] = 0xE2
        # Slot 1: b0=0x00, b1=0x80 — NOT the 0x00 0x00 sentinel, but decodes
        # to h_active=248 which is below the spec minimum of 256.  Must be
        # rejected by the range gate.
        slots[2] = 0x00
        slots[3] = 0x80
        # Slots 2-7: zero-padded
        block = self._build_block_with_standard_timings(bytes(slots))
        parsed = parse_base_block(block)
        # Only the real entry survives — the out-of-range slot 1 must NOT
        # produce a phantom timing.
        assert len(parsed.standard_timings) == 1
        assert parsed.standard_timings[0].h_active == 1152

    def test_boundary_h_active_256_accepted(self):
        """h_active == 256 (lower bound) is valid and must be accepted."""
        # b0 = 1 -> h_active = (1 + 31) * 8 = 256.  b1 must not be 0x00
        # (else 0x01 0x00 doesn't hit the 0x00 0x00 sentinel but b0=1 with
        # b1=0x00 is a degenerate input; we use b1=0x40 -> aspect=(0x40>>6)&3=1=4:3, refresh=60)
        slots = bytearray(16)
        slots[0] = 0x01
        slots[1] = 0x40
        # Slots 1-7: zero-padded
        block = self._build_block_with_standard_timings(bytes(slots))
        parsed = parse_base_block(block)
        assert len(parsed.standard_timings) == 1
        assert parsed.standard_timings[0].h_active == 256

    def test_boundary_h_active_2288_accepted(self):
        """h_active == 2288 (upper bound) is valid and must be accepted."""
        # b0 = 0xFF -> h_active = (255 + 31) * 8 = 2288
        slots = bytearray(16)
        slots[0] = 0xFF
        slots[1] = 0x40
        block = self._build_block_with_standard_timings(bytes(slots))
        parsed = parse_base_block(block)
        assert len(parsed.standard_timings) == 1
        assert parsed.standard_timings[0].h_active == 2288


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
        block[19] = 4
        block[20] = 0x80 | (2 << 4) | 5  # digital, 8-bit, DisplayPort
        block[23] = 100  # gamma = 2.0
        block[127] = compute_checksum(bytes(block))
        parsed = parse_base_block(bytes(block))

        vi = parsed.features.video_input
        assert vi.is_digital is True
        assert vi.bit_depth == 8
        assert vi.interface == "DisplayPort"


# ---------------------------------------------------------------------------
# Mutation-killing synthetic tests
# ---------------------------------------------------------------------------

def _build_dtd(
    *,
    pixel_clock_khz,
    h_active,
    h_blanking,
    v_active,
    v_blanking,
    h_front_porch,
    h_sync_width,
    v_front_porch,
    v_sync_width,
    h_image_mm,
    v_image_mm,
    h_sync_positive,
    v_sync_positive,
    interlaced,
):
    """Encode all DTD fields into an 18-byte descriptor matching EDID spec."""
    desc = bytearray(18)
    pc = pixel_clock_khz // 10
    desc[0] = pc & 0xFF
    desc[1] = (pc >> 8) & 0xFF
    desc[2] = h_active & 0xFF
    desc[3] = h_blanking & 0xFF
    desc[4] = ((h_active >> 8) << 4) | ((h_blanking >> 8) & 0x0F)
    desc[5] = v_active & 0xFF
    desc[6] = v_blanking & 0xFF
    desc[7] = ((v_active >> 8) << 4) | ((v_blanking >> 8) & 0x0F)
    desc[8] = h_front_porch & 0xFF
    desc[9] = h_sync_width & 0xFF
    desc[10] = ((v_front_porch & 0x0F) << 4) | (v_sync_width & 0x0F)
    desc[11] = (
        ((h_front_porch >> 8) << 6)
        | (((h_sync_width >> 8) & 0x03) << 4)
        | (((v_front_porch >> 4) & 0x03) << 2)
        | ((v_sync_width >> 4) & 0x03)
    )
    desc[12] = h_image_mm & 0xFF
    desc[13] = v_image_mm & 0xFF
    desc[14] = ((h_image_mm >> 8) << 4) | ((v_image_mm >> 8) & 0x0F)
    desc[15] = 0
    desc[16] = 0
    desc[17] = (
        0x18  # Digital separate sync
        | (0x80 if interlaced else 0)
        | (0x04 if v_sync_positive else 0)
        | (0x02 if h_sync_positive else 0)
    )
    return bytes(desc)


def _make_base_block(**overrides):
    """Build a minimal valid 128-byte base block, setting specific byte overrides."""
    block = bytearray(BLOCK_SIZE)
    block[:8] = EDID_HEADER
    block[18] = 1  # EDID version
    block[19] = 4  # EDID revision
    block[126] = 0  # no extensions
    for offset, value in overrides.items():
        block[int(offset)] = value
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


class TestDetailedTimingSynthetic:
    """Synthetic DTD tests that verify every parsed field to kill bit-extraction mutants."""

    def test_1080p60_all_fields(self):
        """1920x1080@60: verify all 14 DTD fields."""
        desc = _build_dtd(
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            v_active=1080,
            v_blanking=45,
            h_front_porch=88,
            h_sync_width=44,
            v_front_porch=4,
            v_sync_width=5,
            h_image_mm=530,
            v_image_mm=300,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        dtd = _parse_detailed_timing(desc)
        assert dtd.pixel_clock_khz == 148500
        assert dtd.h_active == 1920
        assert dtd.h_blanking == 280
        assert dtd.v_active == 1080
        assert dtd.v_blanking == 45
        assert dtd.h_front_porch == 88
        assert dtd.h_sync_width == 44
        assert dtd.v_front_porch == 4
        assert dtd.v_sync_width == 5
        assert dtd.h_image_size_mm == 530
        assert dtd.v_image_size_mm == 300
        assert dtd.h_sync_positive is True
        assert dtd.v_sync_positive is True
        assert dtd.interlaced is False

    def test_4k30_all_fields(self):
        """3840x2160@30: verify all 14 DTD fields with large values."""
        desc = _build_dtd(
            pixel_clock_khz=297000,
            h_active=3840,
            h_blanking=560,
            v_active=2160,
            v_blanking=90,
            h_front_porch=176,
            h_sync_width=88,
            v_front_porch=8,
            v_sync_width=10,
            h_image_mm=1600,
            v_image_mm=900,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=False,
        )
        dtd = _parse_detailed_timing(desc)
        assert dtd.pixel_clock_khz == 297000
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

    def test_interlaced_1080i(self):
        """1920x1080i: verify interlaced flag is True and non-interlaced fields unchanged."""
        desc = _build_dtd(
            pixel_clock_khz=74250,
            h_active=1920,
            h_blanking=280,
            v_active=540,
            v_blanking=22,
            h_front_porch=88,
            h_sync_width=44,
            v_front_porch=2,
            v_sync_width=5,
            h_image_mm=708,
            v_image_mm=398,
            h_sync_positive=True,
            v_sync_positive=True,
            interlaced=True,
        )
        dtd = _parse_detailed_timing(desc)
        assert dtd.interlaced is True
        assert dtd.pixel_clock_khz == 74250
        assert dtd.h_active == 1920
        assert dtd.v_active == 540

    def test_sync_polarity_combinations(self):
        """Test all four combinations of h/v sync polarity."""
        for h_pos, v_pos in [(False, False), (False, True), (True, False), (True, True)]:
            desc = _build_dtd(
                pixel_clock_khz=25180,
                h_active=640,
                h_blanking=160,
                v_active=480,
                v_blanking=45,
                h_front_porch=16,
                h_sync_width=96,
                v_front_porch=10,
                v_sync_width=2,
                h_image_mm=320,
                v_image_mm=240,
                h_sync_positive=h_pos,
                v_sync_positive=v_pos,
                interlaced=False,
            )
            dtd = _parse_detailed_timing(desc)
            assert dtd.h_sync_positive is h_pos, f"h_sync failed for ({h_pos}, {v_pos})"
            assert dtd.v_sync_positive is v_pos, f"v_sync failed for ({h_pos}, {v_pos})"
            assert dtd.interlaced is False

    def test_high_nibble_values(self):
        """Use values where high nibbles are non-zero (e.g. h_active=2560 -> high nibble 0xA)."""
        desc = _build_dtd(
            pixel_clock_khz=241500,
            h_active=2560,
            h_blanking=160,
            v_active=1440,
            v_blanking=85,
            h_front_porch=48,
            h_sync_width=32,
            v_front_porch=3,
            v_sync_width=5,
            h_image_mm=597,
            v_image_mm=336,
            h_sync_positive=True,
            v_sync_positive=False,
            interlaced=False,
        )
        dtd = _parse_detailed_timing(desc)
        assert dtd.h_active == 2560  # high nibble = 0xA
        assert dtd.v_active == 1440  # high nibble = 0x5
        assert dtd.h_blanking == 160
        assert dtd.v_blanking == 85
        assert dtd.h_image_size_mm == 597  # high nibble = 0x2
        assert dtd.v_image_size_mm == 336  # high nibble = 0x1
        assert dtd.h_sync_positive is True
        assert dtd.v_sync_positive is False

    def test_all_v_front_porch_bits(self):
        """v_front_porch uses both desc[10] upper nibble and desc[11] bits 3:2.

        Test value > 15 (needs both fields): v_front_porch=35 = 0x23.
        Low nibble (desc[10]>>4) = 3, high part ((desc[11]>>2)&0x03)<<4 = 2<<4 = 32.
        """
        desc = _build_dtd(
            pixel_clock_khz=148500,
            h_active=1920,
            h_blanking=280,
            v_active=1080,
            v_blanking=60,
            h_front_porch=88,
            h_sync_width=44,
            v_front_porch=35,
            v_sync_width=21,
            h_image_mm=530,
            v_image_mm=300,
            h_sync_positive=False,
            v_sync_positive=False,
            interlaced=False,
        )
        dtd = _parse_detailed_timing(desc)
        assert dtd.v_front_porch == 35
        assert dtd.v_sync_width == 21
        # Also check that the interlaced/sync bits are correct
        assert dtd.h_sync_positive is False
        assert dtd.v_sync_positive is False
        assert dtd.interlaced is False


class TestChromaticitySynthetic:
    """Synthetic chromaticity tests that verify bit-packed color coordinates."""

    def test_known_chromaticity_values(self):
        """Set specific byte values and verify all 8 coordinates to exact 10-bit precision."""
        block = bytearray(35)
        # low-bits byte for red/green: rx_lo=2, ry_lo=1, gx_lo=3, gy_lo=0
        # = (2<<6) | (1<<4) | (3<<2) | 0 = 128 + 16 + 12 = 0x9C
        block[25] = 0x9C
        # low-bits byte for blue/white: bx_lo=1, by_lo=2, wx_lo=0, wy_lo=3
        # = (1<<6) | (2<<4) | (0<<2) | 3 = 64 + 32 + 3 = 0x63
        block[26] = 0x63
        # High bytes (bytes 27-34): Rx, Ry, Gx, Gy, Bx, By, Wx, Wy
        block[27] = 164  # Rx high: 164<<2 | 2 = 658 -> 658/1024
        block[28] = 84   # Ry high: 84<<2 | 1 = 337 -> 337/1024
        block[29] = 77   # Gx high: 77<<2 | 3 = 311 -> 311/1024
        block[30] = 153  # Gy high: 153<<2 | 0 = 612 -> 612/1024
        block[31] = 38   # Bx high: 38<<2 | 1 = 153 -> 153/1024
        block[32] = 15   # By high: 15<<2 | 2 = 62 -> 62/1024
        block[33] = 80   # Wx high: 80<<2 | 0 = 320 -> 320/1024
        block[34] = 84   # Wy high: 84<<2 | 3 = 339 -> 339/1024

        c = _parse_chromaticity(bytes(block))
        assert c.red_x == 658 / 1024.0
        assert c.red_y == 337 / 1024.0
        assert c.green_x == 311 / 1024.0
        assert c.green_y == 612 / 1024.0
        assert c.blue_x == 153 / 1024.0
        assert c.blue_y == 62 / 1024.0
        assert c.white_x == 320 / 1024.0
        assert c.white_y == 339 / 1024.0

    def test_low_bits_matter(self):
        """Change only the low 2 bits and verify the value shifts by exactly 1/1024."""
        block_a = bytearray(35)
        block_a[25] = 0x00  # all low bits = 0
        block_a[26] = 0x00
        block_a[27] = 100  # Rx high = 100 -> value = (100<<2 | 0)/1024 = 400/1024

        block_b = bytearray(35)
        block_b[25] = 0xC0  # rx_lo = 3 (bits 7:6), rest 0
        block_b[26] = 0x00
        block_b[27] = 100  # Rx high = 100 -> value = (100<<2 | 3)/1024 = 403/1024

        c_a = _parse_chromaticity(bytes(block_a))
        c_b = _parse_chromaticity(bytes(block_b))
        assert c_a.red_x == 400 / 1024.0
        assert c_b.red_x == 403 / 1024.0
        assert c_b.red_x - c_a.red_x == pytest.approx(3 / 1024.0)

    def test_all_zeros(self):
        """All chromaticity bytes zero -> all values 0.0."""
        block = bytearray(35)
        c = _parse_chromaticity(bytes(block))
        assert c.red_x == 0.0
        assert c.red_y == 0.0
        assert c.green_x == 0.0
        assert c.green_y == 0.0
        assert c.blue_x == 0.0
        assert c.blue_y == 0.0
        assert c.white_x == 0.0
        assert c.white_y == 0.0

    def test_all_max(self):
        """High bytes = 0xFF, low bits = 0x03 -> values = 1023/1024."""
        block = bytearray(35)
        # All low bits = 3: each pair = (3<<6)|(3<<4)|(3<<2)|3 = 0xFF
        block[25] = 0xFF
        block[26] = 0xFF
        for i in range(27, 35):
            block[i] = 0xFF  # high byte = 255 -> 255<<2 | 3 = 1023
        c = _parse_chromaticity(bytes(block))
        expected = 1023 / 1024.0
        assert c.red_x == expected
        assert c.red_y == expected
        assert c.green_x == expected
        assert c.green_y == expected
        assert c.blue_x == expected
        assert c.blue_y == expected
        assert c.white_x == expected
        assert c.white_y == expected


class TestFeaturesSynthetic:
    """Synthetic feature-flag tests to kill bit-extraction mutants."""

    def test_dpms_individual_bits(self):
        """Test each DPMS flag independently."""
        # Standby only (bit 7 of byte 24 = 0x80)
        block = _make_base_block(**{"20": 0x80, "24": 0x80})
        f = _parse_features(block)
        assert f.dpms_standby is True
        assert f.dpms_suspend is False
        assert f.dpms_active_off is False

        # Suspend only (bit 6 of byte 24 = 0x40)
        block = _make_base_block(**{"20": 0x80, "24": 0x40})
        f = _parse_features(block)
        assert f.dpms_standby is False
        assert f.dpms_suspend is True
        assert f.dpms_active_off is False

        # Active-off only (bit 5 of byte 24 = 0x20)
        block = _make_base_block(**{"20": 0x80, "24": 0x20})
        f = _parse_features(block)
        assert f.dpms_standby is False
        assert f.dpms_suspend is False
        assert f.dpms_active_off is True

    def test_color_type_bits(self):
        """Test digital color type extraction (bits 4:3 of byte 24)."""
        for code, label in [
            (0, "RGB 4:4:4"),
            (1, "RGB 4:4:4 + YCrCb 4:4:4"),
            (2, "RGB 4:4:4 + YCrCb 4:2:2"),
            (3, "RGB 4:4:4 + YCrCb 4:4:4 + YCrCb 4:2:2"),
        ]:
            byte24 = code << 3
            block = _make_base_block(**{"20": 0x80, "24": byte24})
            f = _parse_features(block)
            assert f.color_type == label, f"color code {code}: expected {label}, got {f.color_type}"

    def test_srgb_preferred_continuous(self):
        """Test bits 2, 1, 0 of byte 24 individually."""
        # srgb_default = bit 2 = 0x04
        block = _make_base_block(**{"20": 0x80, "24": 0x04})
        f = _parse_features(block)
        assert f.srgb_default is True
        assert f.preferred_timing_native is False
        assert f.continuous_frequency is False

        # preferred_timing_native = bit 1 = 0x02
        block = _make_base_block(**{"20": 0x80, "24": 0x02})
        f = _parse_features(block)
        assert f.srgb_default is False
        assert f.preferred_timing_native is True
        assert f.continuous_frequency is False

        # continuous_frequency = bit 0 = 0x01
        block = _make_base_block(**{"20": 0x80, "24": 0x01})
        f = _parse_features(block)
        assert f.srgb_default is False
        assert f.preferred_timing_native is False
        assert f.continuous_frequency is True

    def test_digital_bit_depth_codes(self):
        """Test bit_depth extraction for codes 1-6."""
        expected_depths = {1: 6, 2: 8, 3: 10, 4: 12, 5: 14, 6: 16}
        for code, depth in expected_depths.items():
            byte20 = 0x80 | (code << 4)  # digital + bit_depth_code in bits 6:4
            block = _make_base_block(**{"20": byte20})
            f = _parse_features(block)
            assert f.video_input.is_digital is True
            assert f.video_input.bit_depth == depth, (
                f"bit_depth_code={code}: expected {depth}, got {f.video_input.bit_depth}"
            )

    def test_digital_interface_codes(self):
        """Test interface extraction for codes 1-5."""
        expected_interfaces = {
            1: "DVI",
            2: "HDMI-a",
            3: "HDMI-b",
            4: "MDDI",
            5: "DisplayPort",
        }
        for code, iface in expected_interfaces.items():
            byte20 = 0x80 | code  # digital + interface_code in bits 3:0
            block = _make_base_block(**{"20": byte20})
            f = _parse_features(block)
            assert f.video_input.is_digital is True
            assert f.video_input.interface == iface, (
                f"interface_code={code}: expected {iface}, got {f.video_input.interface}"
            )


class TestBaseDiagnosticsReadable:
    """D2.39: base-block warnings use human-readable names, slots, and decoded values."""

    def test_zero_standard_timing_reports_slot_number(self):
        from edid_wizard.parser.base import base_declaration_issues

        block = bytearray(_make_base_block(**{"20": 0x80, "23": 120}))
        for i in range(8):
            block[38 + i * 2:40 + i * 2] = b"\x01\x01"
        block[42:44] = b"\x00\x00"  # slot 3 (1-based)
        block[127] = compute_checksum(bytes(block))
        doc = parse_edid(bytes(block))
        issues = list(base_declaration_issues(doc))
        assert any("slot 3" in issue and "0x0000" in issue for issue in issues)

    def test_zeroed_edid14_range_field_names_field(self):
        from edid_wizard.parser.base import base_declaration_issues

        range_desc = bytes.fromhex("00 00 00 fd 00 00 3c 1e 50 11 01 0a 20 20 20 20 20 20")
        block = bytearray(_make_base_block(**{"20": 0x80, "23": 120}))
        for i in range(8):
            block[38 + i * 2:40 + i * 2] = b"\x01\x01"
        block[54:72] = range_desc
        block[127] = compute_checksum(bytes(block))
        doc = parse_edid(bytes(block))
        issues = list(base_declaration_issues(doc))
        assert any("minimum vertical rate (byte 5) cannot be zero" in issue for issue in issues)

    def test_srgb_gamma_and_white_point_and_hf_eeodb_are_readable(self):
        from edid_wizard.parser._common import SRGB_CHROMATICITY
        from edid_wizard.parser.base import base_declaration_issues

        block = bytearray(_make_base_block(**{"20": 0x80, "23": 0x8C, "24": 0x04}))
        block[25:35] = SRGB_CHROMATICITY
        for i in range(8):
            block[38 + i * 2:40 + i * 2] = b"\x01\x01"
        wp = bytes.fromhex("00 00 00 fb 00 02 01 50 54 ff 00 00 00 00 00 0a 20 00")
        block[54:72] = wp
        block[126] = 1
        block[127] = compute_checksum(bytes(block))
        cta = bytearray(BLOCK_SIZE)
        cta[0:7] = bytes.fromhex("02 03 07 00 e2 78 01")
        cta[127] = compute_checksum(bytes(cta))
        doc = parse_edid(bytes(block) + bytes(cta))
        issues = list(base_declaration_issues(doc))
        assert any("gamma 2.40 (code 0x8C)" in issue for issue in issues)
        assert any(
            "white point 2 gamma 0xFF requires transfer" in issue and "x=0." in issue and "y=0." in issue
            for issue in issues
        )
        assert any("LF (newline, 0x0A)" in issue and "White point descriptor (0xFB)" in issue for issue in issues)
        assert any("HDMI Forum EDID Extension Override Data Block" in issue for issue in issues)

    def test_range_formula_and_cvt_descriptor_labels(self):
        from edid_wizard.parser.base import base_declaration_issues, range_formula_issues

        issues = list(range_formula_issues(0, b"\x00      "))
        assert any("newline (0x0A)" in issue for issue in issues)
        cvt_desc = bytes.fromhex("00 00 00 f8 00 01 00 00 01 00 00 00 00 00 00 00 00 00")
        block = bytearray(_make_base_block(**{"20": 0x80, "23": 120}))
        for i in range(8):
            block[38 + i * 2:40 + i * 2] = b"\x01\x01"
        block[54:72] = cvt_desc
        block[127] = compute_checksum(bytes(block))
        doc = parse_edid(bytes(block))
        issues = list(base_declaration_issues(doc))
        assert any("slot 1" in issue and "CVT 3-byte timing codes descriptor (0xF8)" in issue for issue in issues)
