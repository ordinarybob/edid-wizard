"""Mutation-killing tests for edid_wizard/parser/displayid.py.

These tests target specific byte-level parsing logic to kill mutants
that survive by altering constants, operators, or bit-shift amounts.
"""

import struct

import pytest

from edid_wizard.layout import Record
from edid_wizard.parser import (
    BLOCK_SIZE,
    EDID_HEADER,
    EdidData,
    compute_checksum,
    parse_base_block,
    parse_edid,
)
from edid_wizard.parser import OUI_HDMI as _K5A_OUI_HDMI
from edid_wizard.parser import OUI_HF_VSDB as _K5A_OUI_HF_VSDB
from edid_wizard.parser import TAG_VSDB as _K5A_TAG_VSDB
from edid_wizard.parser import parse_cta_block as _k5a_parse_cta_block
from edid_wizard.parser import parse_displayid_block as _parse_did_block
from edid_wizard.parser._common import AUDIO_FORMAT_NAMES as _K5E_AUDIO_FORMAT_NAMES
from edid_wizard.parser._common import ESTABLISHED_TIMINGS as _K5E_ESTABLISHED_TIMINGS
from edid_wizard.parser._common import OUI_HDMI, OUI_HF_VSDB
from edid_wizard.parser._common import validate_complete_edid as _k5e_validate_complete_edid
from edid_wizard.parser.base import (
    _parse_chromaticity,
    _parse_descriptors,
    _parse_detailed_timing,
    _parse_features,
)
from edid_wizard.parser.cta import _parse_3d_from_hdmi_vsdb as _k5a_parse_3d
from edid_wizard.parser.cta import _parse_audio_data_block as _k5a_parse_audio
from edid_wizard.parser.cta import (
    _parse_dolby_vision_vsvdb,
    _parse_hdmi_vsdb,
    _parse_hdr_static_metadata,
    _parse_hf_vsdb,
    _parse_speaker_allocation,
)
from edid_wizard.parser.cta import _parse_video_data_block as _k5a_parse_vdb
from edid_wizard.parser.cta import _parse_y420_capability_map as _k5a_parse_y420
from edid_wizard.parser.displayid import decode_displayid_records, decode_displayid_timing
from edid_wizard.parser.models import (
    HdmiVsdb,
    HfVsdb,
    VideoCapability,
)


def _parse_displayid_timing_type7(payload):
    return decode_displayid_records((Record(5, 0x22, payload, 0),))[0]


# ===================================================================
# Helpers
# ===================================================================

def _type7_bytes(
    *,
    pixel_clock_khz=148500,
    h_active=1920,
    h_blank=280,
    h_front_porch=88,
    h_sync_width=44,
    h_sync_positive=True,
    v_active=1080,
    v_blank=45,
    v_front_porch=4,
    v_sync_width=5,
    v_sync_positive=True,
    interlaced=False,
    preferred=True,
):
    """Build a 20-byte Type VII timing descriptor from field values.

    Encoding: pixel_clock = stored + 1 (1 kHz resolution).
    All dimension fields: stored = value - 1.
    """
    t = bytearray(20)
    pclk = pixel_clock_khz - 1
    t[0] = pclk & 0xFF
    t[1] = (pclk >> 8) & 0xFF
    t[2] = (pclk >> 16) & 0xFF

    flags = 0
    if interlaced:
        flags |= 0x10
    if preferred:
        flags |= 0x80
    t[3] = flags

    ha = h_active - 1
    t[4] = ha & 0xFF
    t[5] = (ha >> 8) & 0xFF
    hb = h_blank - 1
    t[6] = hb & 0xFF
    t[7] = (hb >> 8) & 0xFF
    hfp = h_front_porch - 1
    if h_sync_positive:
        hfp |= 0x8000
    t[8] = hfp & 0xFF
    t[9] = (hfp >> 8) & 0xFF
    hsw = h_sync_width - 1
    t[10] = hsw & 0xFF
    t[11] = (hsw >> 8) & 0xFF

    va = v_active - 1
    t[12] = va & 0xFF
    t[13] = (va >> 8) & 0xFF
    vb = v_blank - 1
    t[14] = vb & 0xFF
    t[15] = (vb >> 8) & 0xFF
    vfp = v_front_porch - 1
    if v_sync_positive:
        vfp |= 0x8000
    t[16] = vfp & 0xFF
    t[17] = (vfp >> 8) & 0xFF
    vsw = v_sync_width - 1
    t[18] = vsw & 0xFF
    t[19] = (vsw >> 8) & 0xFF

    return bytes(t)


# ===================================================================
# _parse_displayid_timing_type7 — 77 survived mutants
# ===================================================================

class TestType7TimingPixelClock:
    """Pixel clock: (t[0] | (t[1] << 8) | (t[2] << 16)) + 1."""

    def test_pixel_clock_byte0_only(self):
        """Pixel clock where only byte 0 contributes (value 100 -> stored 99)."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=100))
        assert result[0].pixel_clock_khz == 100

    def test_pixel_clock_byte1_contributes(self):
        """Pixel clock requiring byte 1: 0x0100 + 1 = 257."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=257))
        assert result[0].pixel_clock_khz == 257

    def test_pixel_clock_byte2_contributes(self):
        """Pixel clock requiring byte 2: 0x010000 + 1 = 65537."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=65537))
        assert result[0].pixel_clock_khz == 65537

    def test_pixel_clock_minimum(self):
        """Minimum pixel clock: stored 0x000000 -> 0 + 1 = 1 kHz."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=1))
        assert result[0].pixel_clock_khz == 1

    def test_pixel_clock_4k_594mhz(self):
        """4K@60 pixel clock: 594000 kHz."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=594000))
        assert result[0].pixel_clock_khz == 594000

    def test_pixel_clock_1080p_148500(self):
        """1080p pixel clock: 148500 kHz."""
        result = _parse_displayid_timing_type7(_type7_bytes(pixel_clock_khz=148500))
        assert result[0].pixel_clock_khz == 148500

    def test_pixel_clock_specific_byte_boundaries(self):
        """Verify each byte contributes independently via bit patterns.

        stored = 0x03_02_01  ->  pixel_clock = 0x030201 + 1 = 197122
        t[0]=0x01, t[1]=0x02, t[2]=0x03
        If << 8 mutated on t[1], or << 16 mutated on t[2], wrong value.
        """
        t = _probe_timing_bytes()
        t[0] = 0x01
        t[1] = 0x02
        t[2] = 0x03
        result = _parse_displayid_timing_type7(bytes(t))
        # 0x030201 + 1 = 197122
        assert result[0].pixel_clock_khz == 0x030201 + 1

    def test_pixel_clock_all_ff(self):
        """All pixel clock bytes 0xFF: 0xFFFFFF + 1 = 16777216."""
        t = _probe_timing_bytes()
        t[0] = 0xFF
        t[1] = 0xFF
        t[2] = 0xFF
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].pixel_clock_khz == 0xFFFFFF + 1


class TestType7TimingFlags:
    """Flags byte: interlaced = bit 4, preferred = bit 7."""

    def test_preferred_only(self):
        result = _parse_displayid_timing_type7(_type7_bytes(preferred=True, interlaced=False))
        assert result[0].preferred is True
        assert result[0].interlaced is False

    def test_interlaced_only(self):
        result = _parse_displayid_timing_type7(_type7_bytes(preferred=False, interlaced=True))
        assert result[0].preferred is False
        assert result[0].interlaced is True

    def test_both_set(self):
        result = _parse_displayid_timing_type7(_type7_bytes(preferred=True, interlaced=True))
        assert result[0].preferred is True
        assert result[0].interlaced is True

    def test_neither_set(self):
        result = _parse_displayid_timing_type7(_type7_bytes(preferred=False, interlaced=False))
        assert result[0].preferred is False
        assert result[0].interlaced is False

    def test_flags_other_bits_ignored(self):
        """Set bits other than 4 and 7 to verify correct masking."""
        t = bytearray(_type7_bytes(preferred=False, interlaced=False))
        # Set bits 0-3, 5-6 (0x6F) but NOT bit 4 or 7
        t[3] = 0x6F
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].preferred is False
        assert result[0].interlaced is False

    def test_flags_bit4_exactly(self):
        """Exactly bit 4 set -> interlaced=True, preferred=False."""
        t = _probe_timing_bytes()
        t[3] = 0x10
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].interlaced is True
        assert result[0].preferred is False

    def test_flags_bit7_exactly(self):
        """Exactly bit 7 set -> preferred=True, interlaced=False."""
        t = _probe_timing_bytes()
        t[3] = 0x80
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].preferred is True
        assert result[0].interlaced is False


class TestType7HorizontalFields:
    """h_active, h_blank, h_front_porch, h_sync_width, h_sync_positive."""

    def test_h_active_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_active=1920))
        assert result[0].h_active == 1920

    def test_h_active_requires_high_byte(self):
        """h_active > 256 requires byte 5."""
        result = _parse_displayid_timing_type7(_type7_bytes(h_active=3840))
        assert result[0].h_active == 3840

    def test_h_active_minimum(self):
        """h_active = 1 -> stored 0."""
        result = _parse_displayid_timing_type7(_type7_bytes(h_active=1))
        assert result[0].h_active == 1

    def test_h_active_byte_split(self):
        """Verify t[4] and t[5] contribute correctly via specific bit pattern."""
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        # Store h_active - 1 = 0x0301 -> t[4]=0x01, t[5]=0x03 -> h_active=0x0302
        t[4] = 0x01
        t[5] = 0x03
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].h_active == 0x0301 + 1

    def test_h_blank_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_blank=280))
        assert result[0].h_blank == 280

    def test_h_blank_requires_high_byte(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_blank=560))
        assert result[0].h_blank == 560

    def test_h_blank_minimum(self):
        with pytest.raises(ValueError, match="Invalid timing geometry"):
            _parse_displayid_timing_type7(_type7_bytes(h_blank=1))

    def test_h_blank_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[6] = 0x34
        t[7] = 0x02
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].h_blank == 0x0234 + 1

    def test_h_front_porch_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_front_porch=88, h_sync_positive=False))
        assert result[0].h_front_porch == 88

    def test_h_front_porch_with_sync_positive(self):
        """h_sync_positive sets bit 15; front porch is in bits 14:0."""
        result = _parse_displayid_timing_type7(_type7_bytes(h_front_porch=88, h_sync_positive=True))
        assert result[0].h_front_porch == 88
        assert result[0].h_sync_positive is True

    def test_h_sync_positive_false(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_sync_positive=False))
        assert result[0].h_sync_positive is False

    def test_h_sync_positive_true(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_sync_positive=True))
        assert result[0].h_sync_positive is True

    def test_h_front_porch_byte_split(self):
        """Front porch stored across t[8] and t[9] low 7 bits."""
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        # stored = h_front_porch - 1; bit 15 = sync polarity
        # Set t[8]=0x56, t[9]=0x01 (no sync positive) -> stored=0x0156 -> fp=0x0157
        t[8] = 0x56
        t[9] = 0x01
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].h_front_porch == 0x0156 + 1
        assert result[0].h_sync_positive is False

    def test_h_front_porch_max_no_sync(self):
        """Maximum front porch value with sync negative."""
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[8] = 0xFE  # 0x7FFE -> fp = 0x7FFF
        t[9] = 0x7F
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].h_front_porch == 0x7FFE + 1
        assert result[0].h_sync_positive is False

    def test_h_sync_width_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_sync_width=44))
        assert result[0].h_sync_width == 44

    def test_h_sync_width_requires_high_byte(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_sync_width=300, h_blank=400))
        assert result[0].h_sync_width == 300

    def test_h_sync_width_minimum(self):
        result = _parse_displayid_timing_type7(_type7_bytes(h_sync_width=1))
        assert result[0].h_sync_width == 1

    def test_h_sync_width_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[10] = 0xAB
        t[11] = 0x01
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].h_sync_width == 0x01AB + 1


class TestType7VerticalFields:
    """v_active, v_blank, v_front_porch, v_sync_width, v_sync_positive."""

    def test_v_active_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_active=1080))
        assert result[0].v_active == 1080

    def test_v_active_4k(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_active=2160))
        assert result[0].v_active == 2160

    def test_v_active_minimum(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_active=1))
        assert result[0].v_active == 1

    def test_v_active_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[12] = 0x6F
        t[13] = 0x04
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].v_active == 0x046F + 1

    def test_v_blank_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_blank=45))
        assert result[0].v_blank == 45

    def test_v_blank_minimum(self):
        with pytest.raises(ValueError, match="Invalid timing geometry"):
            _parse_displayid_timing_type7(_type7_bytes(v_blank=1))

    def test_v_blank_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[14] = 0x12
        t[15] = 0x03
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].v_blank == 0x0312 + 1

    def test_v_front_porch_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_front_porch=4, v_sync_positive=False))
        assert result[0].v_front_porch == 4

    def test_v_front_porch_with_sync_positive(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_front_porch=4, v_sync_positive=True))
        assert result[0].v_front_porch == 4
        assert result[0].v_sync_positive is True

    def test_v_sync_positive_false(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_sync_positive=False))
        assert result[0].v_sync_positive is False

    def test_v_sync_positive_true(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_sync_positive=True))
        assert result[0].v_sync_positive is True

    def test_v_front_porch_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[16] = 0x34
        t[17] = 0x02
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].v_front_porch == 0x0234 + 1
        assert result[0].v_sync_positive is False

    def test_v_front_porch_with_sync_bit(self):
        """Sync positive bit (bit 15 of raw) must not affect front porch value."""
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[16] = 0x34
        t[17] = 0x82  # bit 15 set for sync positive
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].v_front_porch == 0x0234 + 1
        assert result[0].v_sync_positive is True

    def test_v_sync_width_basic(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_sync_width=5))
        assert result[0].v_sync_width == 5

    def test_v_sync_width_minimum(self):
        result = _parse_displayid_timing_type7(_type7_bytes(v_sync_width=1))
        assert result[0].v_sync_width == 1

    def test_v_sync_width_byte_split(self):
        t = bytearray(_type7_bytes(h_blank=65536, v_blank=65536))
        t[18] = 0xCD
        t[19] = 0x02
        result = _parse_displayid_timing_type7(bytes(t))
        assert result[0].v_sync_width == 0x02CD + 1


class TestType7MultipleTimings:
    """Multiple 20-byte entries, loop boundary, partial trailing data."""

    def test_two_timings(self):
        t1 = _type7_bytes(pixel_clock_khz=148500, h_active=1920, v_active=1080)
        t2 = _type7_bytes(pixel_clock_khz=594000, h_active=3840, v_active=2160)
        result = _parse_displayid_timing_type7(t1 + t2)
        assert len(result) == 2
        assert result[0].pixel_clock_khz == 148500
        assert result[0].h_active == 1920
        assert result[1].pixel_clock_khz == 594000
        assert result[1].h_active == 3840

    @pytest.mark.parametrize("length", [0, 1, 19, 21, 39, 41])
    def test_incomplete_payload_rejected(self, length):
        with pytest.raises(ValueError, match="Incomplete DisplayID timing"):
            _parse_displayid_timing_type7((_type7_bytes() * 3)[:length])

    def test_exactly_20_bytes(self):
        result = _parse_displayid_timing_type7(_type7_bytes())
        assert len(result) == 1

    def test_exactly_40_bytes(self):
        t = _type7_bytes() + _type7_bytes()
        result = _parse_displayid_timing_type7(t)
        assert len(result) == 2


class TestType7FullRoundTrip:
    """Full round-trip with all fields checked for specific values."""

    def test_1080p_all_fields(self):
        """1920x1080p60 — assert every single field."""
        payload = _type7_bytes(
            pixel_clock_khz=148500,
            h_active=1920,
            h_blank=280,
            h_front_porch=88,
            h_sync_width=44,
            h_sync_positive=True,
            v_active=1080,
            v_blank=45,
            v_front_porch=4,
            v_sync_width=5,
            v_sync_positive=True,
            interlaced=False,
            preferred=True,
        )
        result = _parse_displayid_timing_type7(payload)
        assert len(result) == 1
        t = result[0]
        assert t.pixel_clock_khz == 148500
        assert t.h_active == 1920
        assert t.h_blank == 280
        assert t.h_front_porch == 88
        assert t.h_sync_width == 44
        assert t.h_sync_positive is True
        assert t.v_active == 1080
        assert t.v_blank == 45
        assert t.v_front_porch == 4
        assert t.v_sync_width == 5
        assert t.v_sync_positive is True
        assert t.interlaced is False
        assert t.preferred is True

    def test_4k_interlaced_negative_sync(self):
        """3840x2160i — negative sync, interlaced, non-preferred."""
        payload = _type7_bytes(
            pixel_clock_khz=594000,
            h_active=3840,
            h_blank=560,
            h_front_porch=176,
            h_sync_width=88,
            h_sync_positive=False,
            v_active=2160,
            v_blank=90,
            v_front_porch=8,
            v_sync_width=10,
            v_sync_positive=False,
            interlaced=True,
            preferred=False,
        )
        result = _parse_displayid_timing_type7(payload)
        t = result[0]
        assert t.pixel_clock_khz == 594000
        assert t.h_active == 3840
        assert t.h_blank == 560
        assert t.h_front_porch == 176
        assert t.h_sync_width == 88
        assert t.h_sync_positive is False
        assert t.v_active == 2160
        assert t.v_blank == 90
        assert t.v_front_porch == 8
        assert t.v_sync_width == 10
        assert t.v_sync_positive is False
        assert t.interlaced is True
        assert t.preferred is False

    def test_raw_byte_by_byte_construction(self):
        """Construct payload manually byte-by-byte to verify parsing.

        pixel_clock_khz = 0x020301 + 1 = 131842
        h_active = 0x0504 + 1 = 1285
        h_blank = 0x2706 + 1 = 9991
        h_front_porch (no sync) = 0x0908 + 1 = 2313 (raw=0x0908, bit15=0)
        h_sync_width = 0x0B0A + 1 = 2827
        v_active = 0x0D0C + 1 = 3341
        v_blank = 0x2F0E + 1 = 12047
        v_front_porch (sync+) = (0x9110 & 0x7FFF) + 1 = 0x1110 + 1 = 4369
        v_sync_width = 0x1312 + 1 = 4883
        """
        t = bytes([
            0x01, 0x03, 0x02,  # pixel clock stored
            0x00,               # flags: neither interlaced nor preferred
            0x04, 0x05,         # h_active stored
            0x06, 0x27,         # h_blank stored
            0x08, 0x09,         # h_front_porch stored (no sync positive)
            0x0A, 0x0B,         # h_sync_width stored
            0x0C, 0x0D,         # v_active stored
            0x0E, 0x2F,         # v_blank stored
            0x10, 0x91,         # v_front_porch stored + sync positive (bit 15)
            0x12, 0x13,         # v_sync_width stored
        ])
        result = _parse_displayid_timing_type7(t)
        assert len(result) == 1
        r = result[0]
        assert r.pixel_clock_khz == 0x020301 + 1
        assert r.h_active == 0x0504 + 1
        assert r.h_blank == 0x2706 + 1
        assert r.h_front_porch == (0x0908 & 0x7FFF) + 1
        assert r.h_sync_positive is False
        assert r.h_sync_width == 0x0B0A + 1
        assert r.v_active == 0x0D0C + 1
        assert r.v_blank == 0x2F0E + 1
        assert r.v_front_porch == (0x9110 & 0x7FFF) + 1
        assert r.v_sync_positive is True
        assert r.v_sync_width == 0x1312 + 1
        assert r.interlaced is False
        assert r.preferred is False

    def test_all_ones_payload(self):
        """A maximum porch leaves at most 32768 pixels for sync."""
        with pytest.raises(ValueError, match="Invalid timing geometry"):
            _parse_displayid_timing_type7(bytes([255] * 20))
        t = _type7_bytes(
            pixel_clock_khz=16777216, h_active=65536, h_blank=65536, h_front_porch=32768, h_sync_width=32768,
            v_active=65536, v_blank=65536, v_front_porch=32768, v_sync_width=32768, interlaced=True,
        )
        result = _parse_displayid_timing_type7(t)
        r = result[0]
        assert r.pixel_clock_khz == 0xFFFFFF + 1
        assert r.h_active == 0xFFFF + 1
        assert r.h_blank == 0xFFFF + 1
        # h_fp_raw = 0xFFFF, bit 15 set -> sync positive
        assert r.h_sync_positive is True
        assert r.h_front_porch == (0xFFFF & 0x7FFF) + 1
        assert r.h_sync_width == 0x7FFF + 1
        assert r.v_active == 0xFFFF + 1
        assert r.v_blank == 0xFFFF + 1
        assert r.v_sync_positive is True
        assert r.v_front_porch == (0xFFFF & 0x7FFF) + 1
        assert r.v_sync_width == 0x7FFF + 1
        # flags = 0x90 -> bit 4 set, bit 7 set
        assert r.interlaced is True
        assert r.preferred is True

    def test_all_zeros_payload(self):
        """Minimum blanking accommodates a one-pixel porch and one-pixel sync."""
        with pytest.raises(ValueError, match="Invalid timing geometry"):
            _parse_displayid_timing_type7(bytes(20))
        t = bytes.fromhex("00000000 0000 0100 0000 0000 0000 0100 0000 0000")
        result = _parse_displayid_timing_type7(t)
        r = result[0]
        assert r.pixel_clock_khz == 1
        assert r.h_active == 1
        assert r.h_blank == 2
        assert r.h_front_porch == 1
        assert r.h_sync_positive is False
        assert r.h_sync_width == 1
        assert r.v_active == 1
        assert r.v_blank == 2
        assert r.v_front_porch == 1
        assert r.v_sync_positive is False
        assert r.v_sync_width == 1
        assert r.interlaced is False
        assert r.preferred is False


def _inspect_did_record(tag, payload, flags=0):
    return _parse_did_block(_did_make_block(
        version=0x20 if tag >= 0x20 else 0x13,
        data_blocks=[_did_data_block(tag, flags, payload)],
    ))


class TestDisplayParams:
    @pytest.mark.parametrize("size", [0, 1, 4, 8, 10, 11, 13, 14])
    def test_bad_size_reported(self, size):
        block = _inspect_did_record(1, bytes(size))
        assert block.display_params is None and block.parse_warnings

    @pytest.mark.parametrize("value", [0, 1, 255, 256, 0x1234, 0xABCD, 0xFFFF])
    def test_fields_in_little_endian(self, value):
        raw = struct.pack("<HHHH", value, value ^ 0xFF, 0xFFFF - value, value ^ 0xFF00)
        params = _inspect_did_record(1, raw + bytes(4)).display_params
        assert params.h_image_size_um == value * 100
        assert params.v_image_size_um == (value ^ 0xFF) * 100
        assert params.h_pixel_count == 0xFFFF - value
        assert params.v_pixel_count == value ^ 0xFF00

    @pytest.mark.parametrize("value", [0, 1, 8, 15, 16, 31, 64, 120, 128, 255])
    def test_encoded_properties(self, value):
        params = _inspect_did_record(1, bytes(8) + bytes([value] * 4)).display_params
        assert params.feature_bits == value
        assert params.gamma == (None if value == 255 else (value + 100) / 100)
        assert params.aspect_ratio == (value + 100) / 100
        assert params.color_depth == (value >> 4) + 1
        assert params.native_color_depth == (value & 15) + 1


class TestProductIdentity:
    @pytest.mark.parametrize("length", range(1, 12))
    def test_truncated_pid(self, length):
        block = _inspect_did_record(0, (b"AAA" + bytes(9))[:length])
        assert block.product_identity is None and block.parse_warnings

    @pytest.mark.parametrize("vendor", [b"ABC", b"ZYX", b"OEM", b"AAX"])
    @pytest.mark.parametrize("week", [0, 1, 54, 255])
    def test_fields(self, vendor, week):
        data = vendor + bytes.fromhex("3412 01234567") + bytes([week, 24, 3]) + b" A "
        ident = _inspect_did_record(0, data).product_identity
        assert ident.manufacturer == vendor.decode("ascii")
        assert ident.product_code == 0x1234 and ident.serial_number == 0x67452301
        assert ident.week == week and ident.is_model_year is (week == 255)
        assert ident.model_year == 2024 and ident.model_string == " A "

    @pytest.mark.parametrize("data", [
        b"A0C" + bytes(9), b"\x80AA" + bytes(9), b"abc" + bytes(9),
        b"AAA" + bytes(6) + b"\x37\0\0", b"AAA" + bytes(8) + b"\x02A",
    ])
    def test_bad_data_not_fabricated(self, data):
        block = _inspect_did_record(0, data)
        assert block.product_identity is None and block.parse_warnings
        assert block.data_blocks[0].payload == data


class TestCvtTimings:
    @pytest.mark.parametrize(("aspect", "height"), [
        (0, 1920), (1, 1536), (2, 1440), (3, 1152),
        (4, 1080), (5, 1200), (6, 810), (7, 1012),
    ])
    @pytest.mark.parametrize("rb", [0, 0x10])
    def test_type_iii(self, aspect, height, rb):
        data = bytes([0x80 | rb | aspect, 239, 59])
        t, = _inspect_did_record(5, data).enumerated_timings
        assert t.timing_type == "Type III" and t.preferred
        assert t.h_active == 1920 and t.v_active == height
        assert t.nominal_hz == 60 and t.h_total > t.h_active
        assert (t.h_total == 2080) is bool(rb)

    @pytest.mark.parametrize("data", [b"", b"\xff", b"\0\0", b"\x08\xef\x3b", b"\x20\xef\x3b"])
    def test_invalid_type_iii(self, data):
        block = _inspect_did_record(5, data)
        assert block.enumerated_timings == [] and block.parse_warnings


class TestEotf:
    @pytest.mark.parametrize(("data", "curves"), [
        (b"\x00", ()), (b"\x00\x01", (b"",)),
        (b"\x00\x03\x10\x20", (b"\x10\x20",)),
        (b"\x00\x02\x01\x02\xff", (b"\x01", b"\xff")),
        (b"\x20\x05abcde", (b"abcde",)),
    ])
    def test_curve_boundaries(self, data, curves):
        e = _inspect_did_record(0x0E, data, 0x70).eotf
        assert e.raw_payload == data and e.curves == curves
        assert e.transfer_id == 7 and e.eotf_count == len(curves)

    @pytest.mark.parametrize("data", [b"", b"\0\0", b"\0\x04ab", b"\x20\x01", b"\x20\x05abcd"])
    def test_invalid_curve(self, data):
        block = _inspect_did_record(0x0E, data)
        assert block.eotf is None and block.parse_warnings


class TestInterfaceFeatures:
    @pytest.mark.parametrize(("code", "interface"), [
        (0, "VGA"), (1, "VESA NAVI-V"), (2, "VESA NAVI-D"),
        (0x11, "LVDS"), (0x20, "TMDS"), (0x31, "RSDS"),
        (0x43, "DVI-D"), (0x50, "DVI-I analog"), (0x60, "DVI-I digital"),
        (0x71, "HDMI-A"), (0x82, "HDMI-B"), (0x90, "MDDI"), (0xA4, "DisplayPort"),
        (0xB0, "Proprietary digital"), (0xF0, None),
    ])
    def test_interface_code(self, code, interface):
        data = bytes([code, 0x21, 0x25, 0x0C, 0x13]) + bytes(5)
        result = _inspect_did_record(0x0F, data).interface_features
        assert result.interface_type == interface and result.raw_payload == data
        assert result.interface_version == "2.1" and result.audio_support is None
        # The editor keeps the low nibble for analog subtypes, including VGA (0).
        assert result.interface_code == code >> 4
        assert result.links == code & 15
        assert result.rgb == (6, 10, 16) and result.color_depth_rgb == 16
        assert result.ycbcr444 == (10, 12) and result.color_depth_ycbcr444 == 12
        assert result.ycbcr422 == (8, 10, 16) and result.color_depth_ycbcr422 == 16


class TestTypeIITimings:
    @pytest.mark.parametrize("flags", [0, 4, 8, 12, 16, 32, 64, 0x80, 0xFC])
    def test_timing_fields(self, flags):
        raw = bytes.fromhex("013a00") + bytes([flags]) + bytes.fromhex("ef 44 a4 37 04 2c 34")
        t, = _inspect_did_record(4, raw).enumerated_timings
        assert t.timing_type == "Type II" and t.code is None
        assert (t.h_active, t.v_active, t.h_total, t.v_total) == (1920, 1080, 2200, 1125)
        assert t.pixel_clock_khz == 148500
        assert t.sync == (88, 40, 4, 5, int(bool(flags & 8)), int(bool(flags & 4)))
        assert t.preferred is bool(flags & 128) and t.stereo == (flags >> 5) & 3
        assert t.refresh_rate == (120 if flags & 16 else 60)

    @pytest.mark.parametrize("length", [1, 2, 3, 10, 12])
    def test_bad_length(self, length):
        block = _inspect_did_record(4, bytes(length))
        assert block.enumerated_timings == [] and block.parse_warnings


# ===================================================================
# M1.A: parser/cta.py mutation-killing tests
# Targets the top 5 hot functions: Dolby VSVDB, HDMI VSDB, HF-VSDB,
# speaker allocation, HDR static metadata. Each test pins an exact
# byte-level value so NumberReplacer / ComparisonOperator /
# BitOr-vs-X / shift-amount mutants are killed.
# ===================================================================


# -------------------------------------------------------------------
# Dolby Vision VSVDB exact-decoding tests
# -------------------------------------------------------------------

_DV_OUI = bytes([0x46, 0xD0, 0x00])


_DV_V0 = bytes.fromhex("46 d0 00 07 12 34 56 34 67 89 56 ab cd 78 10 20 9a 01 f0 42")
_DV_V1_SHORT = bytes.fromhex("46 d0 00 28 15 06 01 80 70 88")
_DV_V1_FULL = bytes.fromhex("46 d0 00 2b 15 07 01 aa bb cc dd ee ff")
_DV_V2 = bytes.fromhex("46 d0 00 4b 05 92 48 5a a8 6b")


class TestDolbyVisionVSVDBExact:
    """Pin each layout to an independent wire vector."""

    def test_too_short_or_wrong_oui_raises(self):
        with pytest.raises(ValueError):
            _parse_dolby_vision_vsvdb(_DV_OUI)
        with pytest.raises(ValueError, match="OUI"):
            _parse_dolby_vision_vsvdb(bytes(10))

    @pytest.mark.parametrize("version", range(8))
    def test_version_ignores_low_bits(self, version):
        raw = _DV_OUI + bytes([(version << 5) | 31])
        assert _parse_dolby_vision_vsvdb(raw).version == version

    @pytest.mark.parametrize("version", range(3, 8))
    def test_unknown_version_is_opaque(self, version):
        raw = _DV_OUI + bytes([version << 5]) + bytes(16)
        parsed = _parse_dolby_vision_vsvdb(raw)
        assert parsed.profile is None
        assert parsed.raw_payload == raw
        assert parsed.issues

    @pytest.mark.parametrize("raw", [_DV_V0, _DV_V1_SHORT, _DV_V1_FULL, _DV_V2])
    def test_only_complete_layout_is_decoded(self, raw):
        parsed = _parse_dolby_vision_vsvdb(raw)
        assert parsed.raw_payload == raw
        assert parsed.profile
        for length in range(4, len(raw)):
            shorter = _parse_dolby_vision_vsvdb(raw[:length])
            if raw == _DV_V1_FULL and length == 10:
                assert shorter.profile
            else:
                assert shorter.profile is None
                assert shorter.issues
            assert shorter.raw_payload == raw[:length]

    @pytest.mark.parametrize(("raw", "offset", "bit"), [
        (_DV_V0, 3, 4), (_DV_V1_SHORT, 4, 1), (_DV_V1_FULL, 4, 1), (_DV_V2, 4, 4),
    ])
    def test_global_dimming_bit_is_version_specific(self, raw, offset, bit):
        assert _parse_dolby_vision_vsvdb(raw).profile.supports_global_dimming
        changed = bytearray(raw)
        changed[offset] ^= bit
        assert not _parse_dolby_vision_vsvdb(bytes(changed)).profile.supports_global_dimming

    def test_v0_dm_version_is_final_byte(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V0).profile
        assert (profile.dm_version, profile.dm_minor_version) == (4, 2)
        assert profile.supports_yuv422_12bit and profile.supports_2160p60

    def test_v0_pq_uses_low_nibbles_followed_by_high_bytes(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V0).profile
        assert (profile.target_min_pq, profile.target_max_pq) == (0x019, 0xF0A)
        assert 0 < profile.target_min_nits < profile.target_max_nits < 10000

    def test_v0_primary_pairs_and_white_point(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V0).profile
        assert (profile.red_x, profile.red_y) == (0x341 / 4096, 0x562 / 4096)
        assert (profile.green_x, profile.green_y) == (0x673 / 4096, 0x894 / 4096)
        assert (profile.blue_x, profile.blue_y) == (0xAB5 / 4096, 0xCD6 / 4096)
        assert (profile.white_x, profile.white_y) == (0x107 / 4096, 0x208 / 4096)

    def test_v1_compact_coordinates(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V1_SHORT).profile
        assert (profile.red_x, profile.red_y) == (177 / 256, 64 / 256)
        assert (profile.green_x, profile.green_y) == (64 / 256, 184 / 256)
        assert (profile.blue_x, profile.blue_y) == (32 / 256, 8 / 256)
        assert profile.p3_d65 is False
        assert profile.low_latency is True

    def test_v1_full_coordinates(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V1_FULL).profile
        assert (profile.red_x, profile.red_y) == (0xAA / 256, 0xBB / 256)
        assert (profile.green_x, profile.green_y) == (0xCC / 256, 0xDD / 256)
        assert (profile.blue_x, profile.blue_y) == (0xEE / 256, 0xFF / 256)
        assert profile.p3_d65 and profile.supports_2160p60 and profile.supports_yuv422_12bit

    @pytest.mark.parametrize("raw", [_DV_V1_SHORT, _DV_V1_FULL])
    def test_v1_luminance_is_in_nits(self, raw):
        profile = _parse_dolby_vision_vsvdb(raw).profile
        assert profile.dm_version == 4
        assert profile.target_min_nits == pytest.approx((3 / 127) ** 2)
        assert profile.target_max_nits == 600
        assert profile.target_min_pq is None and profile.target_max_pq is None

    def test_v2_pq_backlight_interface_and_coordinates(self):
        profile = _parse_dolby_vision_vsvdb(_DV_V2).profile
        assert (profile.dm_version, profile.interface) == (4, 2)
        assert (profile.target_min_pq, profile.target_max_pq) == (0, 3225)
        assert profile.supports_backlight_control and profile.backlight_min == 50
        assert profile.supports_2160p60 is None
        assert profile.rgb_444_depth == 0
        assert (profile.red_x, profile.red_y) == (181 / 256, 77 / 256)
        assert (profile.green_x, profile.green_y) == (36 / 256, 173 / 256)
        assert (profile.blue_x, profile.blue_y) == (32 / 256, 11 / 256)


# -------------------------------------------------------------------
# HDMI VSDB exact-decoding tests
# -------------------------------------------------------------------


def _hdmi_vsdb(
    *,
    a: int = 0, b: int = 0, c: int = 0, d: int = 0,
    dc_byte: int = 0,
    max_tmds_div5: int = 0,
    flags: int = 0,
    content: int = 0,
    extra: bytes = b"",
) -> bytes:
    """Build a low-level HDMI VSDB payload with explicit bytes."""
    p = bytearray()
    p.extend(OUI_HDMI)
    p.append(((a & 0x0F) << 4) | (b & 0x0F))
    p.append(((c & 0x0F) << 4) | (d & 0x0F))
    p.append(dc_byte)
    p.append(max_tmds_div5)
    p.append(flags | content)
    p.extend(extra)
    return bytes(p)


class TestHdmiVSDBExact:
    """Pin OUI, source address nibbles, DC bits, TMDS, latency."""

    def test_too_short_for_oui_raises(self):
        """len < 3 raises ValueError."""
        with pytest.raises(ValueError):
            _parse_hdmi_vsdb(b"\x03\x0C")

    def test_oui_mismatch_raises(self):
        """Wrong OUI raises ValueError, even at correct length."""
        with pytest.raises(ValueError):
            _parse_hdmi_vsdb(bytes([0xAA, 0xBB, 0xCC, 0x00, 0x00, 0x00, 0x00]))

    def test_oui_exact_value(self):
        """OUI_HDMI must be exactly 0x03 0x0C 0x00 (LSB-first)."""
        assert bytes([0x03, 0x0C, 0x00]) == OUI_HDMI

    def test_three_byte_payload_requires_address(self):
        with pytest.raises(ValueError, match="physical address"):
            _parse_hdmi_vsdb(bytes(OUI_HDMI))

    def test_source_address_nibble_high_byte3(self):
        """payload[3] high nibble == A, low nibble == B."""
        r = _parse_hdmi_vsdb(_hdmi_vsdb(a=0xA, b=0x5, c=0, d=0))
        assert r.source_physical_address == "10.5.0.0"

    def test_source_address_nibble_high_byte4(self):
        """payload[4] high nibble == C, low nibble == D."""
        r = _parse_hdmi_vsdb(_hdmi_vsdb(a=0, b=0, c=0x7, d=0xF))
        assert r.source_physical_address == "0.0.7.15"

    def test_source_address_4byte_truncated(self):
        with pytest.raises(ValueError, match="physical address"):
            _parse_hdmi_vsdb(bytes(OUI_HDMI) + bytes([0xAB]))

    def test_dc_48bit_is_bit_6(self):
        """dc_48bit isolated to bit 6 (0x40)."""
        r = _parse_hdmi_vsdb(_hdmi_vsdb(dc_byte=0x40))
        assert r.dc_48bit is True
        assert r.dc_36bit is False
        assert r.dc_30bit is False
        assert r.dc_y444 is False

    def test_dc_36bit_is_bit_5(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(dc_byte=0x20))
        assert r.dc_48bit is False
        assert r.dc_36bit is True
        assert r.dc_30bit is False
        assert r.dc_y444 is False

    def test_dc_30bit_is_bit_4(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(dc_byte=0x10))
        assert r.dc_48bit is False
        assert r.dc_36bit is False
        assert r.dc_30bit is True
        assert r.dc_y444 is False

    def test_dc_y444_is_bit_3(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(dc_byte=0x08))
        assert r.dc_y444 is True
        assert r.dc_30bit is False
        assert r.dc_36bit is False
        assert r.dc_48bit is False

    def test_max_tmds_clock_multiplier_is_5(self):
        """max_tmds_clock_mhz = payload[6] * 5."""
        r = _parse_hdmi_vsdb(_hdmi_vsdb(max_tmds_div5=68))  # 68 * 5 = 340
        assert r.max_tmds_clock_mhz == 340

    def test_max_tmds_clock_div5_zero(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(max_tmds_div5=0))
        assert r.max_tmds_clock_mhz == 0

    def test_max_tmds_clock_div5_one(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(max_tmds_div5=1))
        # Kills `* 5` -> `* 4`/`* 6`/`+ 5` mutants.
        assert r.max_tmds_clock_mhz == 5

    def test_short_payload_no_tmds(self):
        """len==6: max_tmds_clock_mhz defaults to 0 (need >= 7)."""
        p = bytes(OUI_HDMI) + bytes([0, 0, 0])  # len=6
        r = _parse_hdmi_vsdb(p)
        assert r.max_tmds_clock_mhz == 0

    def test_content_type_graphics_bit_0(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(content=0x01))
        assert r.content_type_graphics is True
        assert r.content_type_photo is False
        assert r.content_type_cinema is False
        assert r.content_type_game is False

    def test_content_type_photo_bit_1(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(content=0x02))
        assert r.content_type_graphics is False
        assert r.content_type_photo is True
        assert r.content_type_cinema is False
        assert r.content_type_game is False

    def test_content_type_cinema_bit_2(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(content=0x04))
        assert r.content_type_cinema is True
        assert r.content_type_graphics is False
        assert r.content_type_photo is False
        assert r.content_type_game is False

    def test_content_type_game_bit_3(self):
        r = _parse_hdmi_vsdb(_hdmi_vsdb(content=0x08))
        assert r.content_type_game is True
        assert r.content_type_graphics is False
        assert r.content_type_photo is False
        assert r.content_type_cinema is False

    def test_short_payload_content_defaults(self):
        """Content types are absent until the eighth byte."""
        p = bytes(OUI_HDMI) + bytes(4)  # len=7
        r = _parse_hdmi_vsdb(p)
        assert r.content_type_graphics is False
        assert r.content_type_photo is False
        assert r.content_type_cinema is False
        assert r.content_type_game is False

    def test_latency_flag_bit_7(self):
        """Latency parse requires flags & 0x80."""
        # flags=0x00 (no latency_present) — latency stays None even when bytes present.
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(flags=0x00, extra=bytes([51, 26]))
        )
        assert r.video_latency_ms is None
        assert r.audio_latency_ms is None

    def test_latency_decode_value_minus_1_times_2(self):
        """video_latency_ms = (raw - 1) * 2 for non-sentinel raw.

        Progressive video and audio latency occupy payload bytes 8 and 9.
        """
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(flags=0x80, extra=bytes([11, 21]))
        )
        # (11-1)*2 = 20 ms; (21-1)*2 = 40 ms.
        assert r.video_latency_ms == 20
        assert r.audio_latency_ms == 40

    def test_latency_sentinel_0x00_yields_none(self):
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(flags=0x80, extra=bytes([0x00, 0x00]))
        )
        assert r.video_latency_ms is None
        assert r.audio_latency_ms is None

    def test_latency_sentinel_0xff_yields_none(self):
        """0xFF is the spec 'not supported' sentinel; must NOT decode as 508 ms."""
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(flags=0x80, extra=bytes([0xFF, 0xFF]))
        )
        assert r.video_latency_ms is None
        assert r.audio_latency_ms is None

    def test_latency_value_1_yields_zero_ms(self):
        """raw=1 decodes to (1-1)*2 = 0 ms (boundary between sentinel & data)."""
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(flags=0x80, extra=bytes([1, 1]))
        )
        assert r.video_latency_ms == 0
        assert r.audio_latency_ms == 0

    def test_i_latency_requires_bit_6_and_length(self):
        """Interlaced latency requires flags & 0x40 AND len >= 12.

        extra: [video, audio, i_video, i_audio] at bytes 8..11.
        """
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(
                flags=0xC0,  # 0x80 | 0x40
                extra=bytes([11, 11, 51, 26]),
            )
        )
        assert r.video_latency_ms == 20
        assert r.audio_latency_ms == 20
        assert r.interlaced_video_latency_ms == 100
        assert r.interlaced_audio_latency_ms == 50

    def test_i_latency_bit_6_off_yields_none(self):
        """Only 0x80 set: interlaced latency stays None."""
        r = _parse_hdmi_vsdb(
            _hdmi_vsdb(
                flags=0x80,
                extra=bytes([11, 11, 51, 26]),
            )
        )
        assert r.interlaced_video_latency_ms is None
        assert r.interlaced_audio_latency_ms is None

    def test_raw_payload_preserved(self):
        p = _hdmi_vsdb(a=1, b=2, c=3, d=4, dc_byte=0x68, max_tmds_div5=68)
        r = _parse_hdmi_vsdb(p)
        assert r.raw_payload == p


# -------------------------------------------------------------------
# HF-VSDB exact-decoding tests
# -------------------------------------------------------------------


def _hf_vsdb(
    *,
    version: int = 1,
    max_tmds_div5: int = 0,
    byte5: int = 0,
    byte6: int = 0,
    byte7: int = 0,
    byte8: int = 0,
    byte9: int = 0,
    byte10: int | None = None,
    byte11: int | None = None,
    byte12: int | None = None,
) -> bytes:
    """Build an HF-VSDB payload with explicit byte control."""
    p = bytearray()
    p.extend(OUI_HF_VSDB)
    p.append(version)
    p.append(max_tmds_div5)
    p.append(byte5)
    p.append(byte6)
    p.append(byte7)
    p.append(byte8)
    p.append(byte9)
    if byte10 is not None:
        p.append(byte10)
    if byte11 is not None:
        p.append(byte11)
    if byte12 is not None:
        p.append(byte12)
    return bytes(p)


class TestHFVSDBExact:
    """Pin TMDS, SCDC, FRL, VRR, DSC fields."""

    def test_too_short_for_oui_raises(self):
        with pytest.raises(ValueError):
            _parse_hf_vsdb(b"\xD8\x5D")

    def test_oui_mismatch_raises(self):
        bad = bytes([0xAA, 0xBB, 0xCC]) + bytes(7)  # 10 bytes, bad OUI
        with pytest.raises(ValueError):
            _parse_hf_vsdb(bad)

    def test_oui_exact_value(self):
        assert bytes([0xD8, 0x5D, 0xC4]) == OUI_HF_VSDB

    def test_payload_too_short_7byte_boundary(self):
        with pytest.raises(ValueError):
            _parse_hf_vsdb(bytes(OUI_HF_VSDB) + bytes(3))
        assert _parse_hf_vsdb(bytes(OUI_HF_VSDB) + bytes(4)).max_frl_rate == 0

    def test_version_field(self):
        """version = payload[3] (whole byte)."""
        r = _parse_hf_vsdb(_hf_vsdb(version=0x42))
        assert r.version == 0x42

    def test_max_tmds_character_rate_mult_5(self):
        """max_tmds_character_rate_mhz = payload[4] * 5."""
        r = _parse_hf_vsdb(_hf_vsdb(max_tmds_div5=119))  # 119*5 = 595
        assert r.max_tmds_character_rate_mhz == 595

    def test_max_tmds_character_rate_one_step(self):
        """payload[4]=1 -> 5 MHz; kills * 4 / + 5 mutants."""
        r = _parse_hf_vsdb(_hf_vsdb(max_tmds_div5=1))
        assert r.max_tmds_character_rate_mhz == 5

    def test_max_tmds_character_rate_zero(self):
        r = _parse_hf_vsdb(_hf_vsdb(max_tmds_div5=0))
        assert r.max_tmds_character_rate_mhz == 0

    def test_scdc_present_bit_7(self):
        """scdc_present = bool(payload[5] & 0x80)."""
        r = _parse_hf_vsdb(_hf_vsdb(byte5=0x80))
        assert r.scdc_present is True

    def test_scdc_absent_when_bit_7_clear(self):
        """Any byte5 < 0x80 yields scdc_present=False."""
        r = _parse_hf_vsdb(_hf_vsdb(byte5=0x7F))
        assert r.scdc_present is False

    def test_max_frl_rate_bits_7_4(self):
        """max_frl_rate = (payload[6] >> 4) & 0x0F."""
        r = _parse_hf_vsdb(_hf_vsdb(byte6=0x60))  # high nibble 6
        assert r.max_frl_rate == 6

    def test_max_frl_rate_low_nibble_ignored(self):
        """payload[6] low nibble must not contaminate max_frl_rate."""
        r = _parse_hf_vsdb(_hf_vsdb(byte6=0x3F))  # high nibble 3
        assert r.max_frl_rate == 3

    def test_max_frl_rate_full_nibble(self):
        r = _parse_hf_vsdb(_hf_vsdb(byte6=0xF0))
        assert r.max_frl_rate == 15

    def test_fapa_bit_0(self):
        """fapa = bool(payload[7] & 0x01)."""
        r = _parse_hf_vsdb(_hf_vsdb(byte7=0x01))
        assert r.fapa is True
        assert r.allm is False

    def test_allm_bit_1(self):
        """allm = bool(payload[7] & 0x02)."""
        r = _parse_hf_vsdb(_hf_vsdb(byte7=0x02))
        assert r.allm is True
        assert r.fapa is False

    def test_fapa_and_allm_independent(self):
        r = _parse_hf_vsdb(_hf_vsdb(byte7=0x03))
        assert r.fapa is True
        assert r.allm is True

    def test_byte7_high_bits_do_not_set_fapa_or_allm(self):
        """Bits 7:2 of payload[7] must not bleed into fapa/allm."""
        r = _parse_hf_vsdb(_hf_vsdb(byte7=0xFC))
        assert r.fapa is False
        assert r.allm is False

    def test_vrr_min_bits_5_0(self):
        """vrr_min_hz = payload[8] & 0x3F."""
        r = _parse_hf_vsdb(_hf_vsdb(byte8=0x2A))  # 0b00101010 = 42
        assert r.vrr_min_hz == 42

    def test_vrr_min_high_bits_ignored(self):
        """Bits 7:6 of payload[8] feed vrr_max, not vrr_min."""
        r = _parse_hf_vsdb(_hf_vsdb(byte8=0xFA, byte9=0x00))
        # vrr_min from low 6 bits: 0xFA & 0x3F = 0x3A = 58
        assert r.vrr_min_hz == 58

    def test_vrr_max_packing_high_bits_shift_8(self):
        """vrr_max_hz = (((byte8 >> 6) & 0x03) << 8) | byte9."""
        # byte8 bits 7:6 = 0b11 -> high=3; byte9 = 0x90 -> total = 0x390 = 912
        r = _parse_hf_vsdb(_hf_vsdb(byte8=0xC0, byte9=0x90))
        assert r.vrr_max_hz == 0x390

    def test_vrr_max_low_byte_only(self):
        """byte8 high=0 -> vrr_max = byte9."""
        r = _parse_hf_vsdb(_hf_vsdb(byte8=0x00, byte9=0x90))
        assert r.vrr_max_hz == 0x90

    @pytest.mark.parametrize(("low", "high", "enabled"), [
        (0, 0, False), (0, 120, False), (40, 0, True), (48, 100, True), (49, 100, False), (40, 99, False),
    ])
    def test_vrr_enabled_by_minimum_and_legal_maximum(self, low, high, enabled):
        result = _parse_hf_vsdb(_hf_vsdb(byte8=low, byte9=high))
        assert result.vrr_enabled is enabled

    def test_vrr_enabled_fapa_does_not_force(self):
        """FAPA bit (byte7 0x01) must NOT toggle vrr_enabled (regression)."""
        r = _parse_hf_vsdb(_hf_vsdb(byte7=0x01, byte8=0, byte9=0))
        assert r.fapa is True
        assert r.vrr_enabled is False

    def test_dsc_1p2_bit_7_with_byte10_present(self):
        """dsc_1p2 = bool(payload[10] & 0x80) when len >= 11."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0x80))
        assert r.dsc_1p2 is True

    def test_dsc_1p2_absent_when_payload_short(self):
        """len==10: dsc_1p2 defaults to False (no byte 10)."""
        r = _parse_hf_vsdb(_hf_vsdb())  # only through byte9
        assert r.dsc_1p2 is False

    def test_dsc_max_slices_bits_3_0_of_byte_11(self):
        """The lower nibble contains the DSC slice selector."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0x00, byte11=0x4A))
        # Low nibble of 0x4A is 0xA = 10
        assert r.dsc_max_slices_code == 10
        assert r.dsc_max_slices == 0
        assert any("Unsupported DSC slice selector 10" in issue for issue in r.issues)

    def test_dsc_max_slices_high_nibble_ignored(self):
        """dsc_max_slices must NOT include payload[11] bits 7:4."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0x00, byte11=0xF0))
        assert r.dsc_max_slices == 0

    def test_dsc_frl_rate_bits_7_4_of_byte_11(self):
        """dsc_frl_rate = (payload[11] >> 4) & 0x0F when len >= 12."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0x00, byte11=0x5C))
        # High nibble 0x5C = 5
        assert r.dsc_frl_rate == 5

    def test_dsc_max_chunk_uses_low_six_bits_of_byte_12(self):
        """The upper two bits are reserved."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0, byte11=0, byte12=0xA7))
        assert r.dsc_max_chunk_code == 0x27
        assert r.dsc_max_chunk_bytes == 40 * 1024

    def test_dsc_max_chunk_bytes_absent_when_payload_short(self):
        """len < 13: dsc_max_chunk_bytes defaults to 0."""
        r = _parse_hf_vsdb(_hf_vsdb(byte10=0, byte11=0xFF))  # len=12
        assert r.dsc_max_chunk_bytes == 0

    def test_raw_payload_preserved(self):
        p = _hf_vsdb(version=1, byte10=0x80, byte11=0x48, byte12=0xC0)
        r = _parse_hf_vsdb(p)
        assert r.raw_payload == p


# -------------------------------------------------------------------
# Speaker Allocation exact-decoding tests
# -------------------------------------------------------------------


class TestSpeakerAllocationExact:
    """Pin all 7 speaker bits."""

    _BITS = [
        (0x01, "fl_fr"),
        (0x02, "lfe"),
        (0x04, "fc"),
        (0x08, "bl_br"),
        (0x10, "bc"),
        (0x20, "flc_frc"),
        (0x40, "rlc_rrc"),
    ]

    def test_empty_payload_raises(self):
        with pytest.raises(ValueError):
            _parse_speaker_allocation(b"")

    def test_each_bit_isolated_on(self):
        """Each bit alone turns ONLY its field True."""
        for mask, _ in self._BITS:
            r = _parse_speaker_allocation(bytes([mask]))
            for m2, n2 in self._BITS:
                expected = m2 == mask
                actual = getattr(r, n2)
                assert actual is expected, (
                    f"byte=0x{mask:02X} field={n2} expected={expected} got={actual}"
                )

    def test_each_bit_isolated_off(self):
        """Setting all bits except the target -> that field False, others True."""
        for mask, _ in self._BITS:
            byte = 0x7F ^ mask
            r = _parse_speaker_allocation(bytes([byte]))
            for m2, n2 in self._BITS:
                expected = m2 != mask
                assert getattr(r, n2) is expected, (
                    f"byte=0x{byte:02X} field={n2} expected={expected}"
                )

    def test_byte_0x7f_all_on(self):
        r = _parse_speaker_allocation(bytes([0x7F]))
        for _, n in self._BITS:
            assert getattr(r, n) is True

    def test_byte_0x00_all_off(self):
        r = _parse_speaker_allocation(bytes([0x00]))
        for _, n in self._BITS:
            assert getattr(r, n) is False

    def test_high_bit_does_not_set_any_speaker(self):
        """Byte 0x80 (bit 7) must NOT set any of the 7 speaker fields."""
        r = _parse_speaker_allocation(bytes([0x80]))
        for _, n in self._BITS:
            assert getattr(r, n) is False, f"{n} leaked from bit 7"

    def test_raw_payload_preserved(self):
        p = bytes([0x2B, 0x00, 0x00])
        r = _parse_speaker_allocation(p)
        assert r.raw_payload == p


# -------------------------------------------------------------------
# HDR Static Metadata exact-decoding tests
# -------------------------------------------------------------------


class TestHDRStaticMetadataExact:
    """Pin EOTF bits, static metadata type, luminance fields."""

    def test_too_short_raises(self):
        with pytest.raises(ValueError):
            _parse_hdr_static_metadata(b"\x00")

    def test_eotf_sdr_bit_0(self):
        """eotf_sdr = bool(payload[0] & 0x01)."""
        r = _parse_hdr_static_metadata(bytes([0x01, 0x00]))
        assert r.eotf_sdr is True
        assert r.eotf_hdr is False
        assert r.eotf_pq is False
        assert r.eotf_hlg is False

    def test_eotf_hdr_bit_1(self):
        r = _parse_hdr_static_metadata(bytes([0x02, 0x00]))
        assert r.eotf_sdr is False
        assert r.eotf_hdr is True
        assert r.eotf_pq is False
        assert r.eotf_hlg is False

    def test_eotf_pq_bit_2(self):
        r = _parse_hdr_static_metadata(bytes([0x04, 0x00]))
        assert r.eotf_pq is True
        assert r.eotf_sdr is False
        assert r.eotf_hdr is False
        assert r.eotf_hlg is False

    def test_eotf_hlg_bit_3(self):
        r = _parse_hdr_static_metadata(bytes([0x08, 0x00]))
        assert r.eotf_hlg is True
        assert r.eotf_sdr is False
        assert r.eotf_hdr is False
        assert r.eotf_pq is False

    def test_eotf_all_four_bits_independent(self):
        """0x0F sets all four EOTF flags True simultaneously."""
        r = _parse_hdr_static_metadata(bytes([0x0F, 0x00]))
        assert r.eotf_sdr is True
        assert r.eotf_hdr is True
        assert r.eotf_pq is True
        assert r.eotf_hlg is True

    def test_eotf_high_bits_do_not_leak(self):
        """payload[0] bits 7:4 must NOT set any EOTF flag."""
        r = _parse_hdr_static_metadata(bytes([0xF0, 0x00]))
        assert r.eotf_sdr is False
        assert r.eotf_hdr is False
        assert r.eotf_pq is False
        assert r.eotf_hlg is False

    def test_static_metadata_type1_bit_0_of_byte_1(self):
        r = _parse_hdr_static_metadata(bytes([0x00, 0x01]))
        assert r.static_metadata_type1 is True

    def test_static_metadata_type1_high_bits_ignored(self):
        """payload[1] bits 7:1 must NOT set static_metadata_type1."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0xFE]))
        assert r.static_metadata_type1 is False

    def test_two_byte_payload_luminance_all_none(self):
        """len==2: max_luminance, max_frame_avg_luminance, min_luminance all None."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0x00]))
        assert r.max_luminance is None
        assert r.max_frame_avg_luminance is None
        assert r.min_luminance is None

    def test_three_byte_payload_max_luminance_only(self):
        """len==3: max_luminance = payload[2], others None."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0x00, 0xAB]))
        assert r.max_luminance == 0xAB
        assert r.max_frame_avg_luminance is None
        assert r.min_luminance is None

    def test_four_byte_payload_max_frame_avg(self):
        """len==4: max_frame_avg_luminance = payload[3]."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0x00, 0xAA, 0xBB]))
        assert r.max_luminance == 0xAA
        assert r.max_frame_avg_luminance == 0xBB
        assert r.min_luminance is None

    def test_five_byte_payload_all_luminance_fields(self):
        """len==5: all luminance fields populated from bytes 2,3,4."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0x00, 0xAA, 0xBB, 0xCC]))
        assert r.max_luminance == 0xAA
        assert r.max_frame_avg_luminance == 0xBB
        assert r.min_luminance == 0xCC

    def test_luminance_byte_assignments_distinct(self):
        """Each luminance field maps to a distinct byte index."""
        r = _parse_hdr_static_metadata(bytes([0x00, 0x00, 0x11, 0x22, 0x33]))
        # Kills swaps between max_luminance / max_frame_avg / min_luminance.
        assert r.max_luminance == 0x11
        assert r.max_frame_avg_luminance == 0x22
        assert r.min_luminance == 0x33


# ===================================================================
# parser/base.py mutation killers (M2.D)
# ===================================================================


def _build_dtd(
    *,
    pixel_clock_khz=148500,
    h_active=1920,
    h_blanking=280,
    v_active=1080,
    v_blanking=45,
    h_front_porch=88,
    h_sync_width=44,
    v_front_porch=4,
    v_sync_width=5,
    h_image_size_mm=1600,
    v_image_size_mm=900,
    h_sync_positive=True,
    v_sync_positive=True,
    interlaced=False,
):
    """Construct an 18-byte Detailed Timing Descriptor from logical field values."""
    d = bytearray(18)
    pc = pixel_clock_khz // 10
    d[0] = pc & 0xFF
    d[1] = (pc >> 8) & 0xFF

    d[2] = h_active & 0xFF
    d[3] = h_blanking & 0xFF
    d[4] = (((h_active >> 8) & 0x0F) << 4) | ((h_blanking >> 8) & 0x0F)

    d[5] = v_active & 0xFF
    d[6] = v_blanking & 0xFF
    d[7] = (((v_active >> 8) & 0x0F) << 4) | ((v_blanking >> 8) & 0x0F)

    d[8] = h_front_porch & 0xFF
    d[9] = h_sync_width & 0xFF
    d[10] = (((v_front_porch & 0x0F) << 4) | (v_sync_width & 0x0F))
    d[11] = (
        (((h_front_porch >> 8) & 0x03) << 6)
        | (((h_sync_width >> 8) & 0x03) << 4)
        | (((v_front_porch >> 4) & 0x03) << 2)
        | ((v_sync_width >> 4) & 0x03)
    )

    d[12] = h_image_size_mm & 0xFF
    d[13] = v_image_size_mm & 0xFF
    d[14] = (((h_image_size_mm >> 8) & 0x0F) << 4) | ((v_image_size_mm >> 8) & 0x0F)

    flags = 0x18  # EDID Table 3.22, digital separate sync.
    if h_sync_positive:
        flags |= 0x02
    if v_sync_positive:
        flags |= 0x04
    if interlaced:
        flags |= 0x80
    d[17] = flags

    return bytes(d)


class TestParseDetailedTimingByteLevel:
    """Byte-level decode pins for _parse_detailed_timing (18-byte DTD)."""

    def test_pixel_clock_low_byte_only(self):
        dtd = bytearray(18)
        dtd[0] = 0xCD
        dtd[1] = 0x00
        r = _parse_detailed_timing(bytes(dtd))
        # (0x00 << 8 | 0xCD) * 10 = 205 * 10 = 2050
        assert r.pixel_clock_khz == 0xCD * 10

    def test_pixel_clock_high_byte_only(self):
        dtd = bytearray(18)
        dtd[0] = 0x00
        dtd[1] = 0xAB
        r = _parse_detailed_timing(bytes(dtd))
        assert r.pixel_clock_khz == (0xAB << 8) * 10

    def test_pixel_clock_full_word(self):
        dtd = bytearray(18)
        dtd[0] = 0x34
        dtd[1] = 0x12
        r = _parse_detailed_timing(bytes(dtd))
        assert r.pixel_clock_khz == 0x1234 * 10

    def test_pixel_clock_multiplier_is_ten(self):
        dtd = _build_dtd(pixel_clock_khz=10)
        r = _parse_detailed_timing(dtd)
        # Kills any mutation of the *10 constant (e.g. *1, *100, /10).
        assert r.pixel_clock_khz == 10

    def test_h_active_low_byte(self):
        dtd = _build_dtd(h_active=200, h_blanking=0)
        r = _parse_detailed_timing(dtd)
        assert r.h_active == 200

    def test_h_active_high_nibble(self):
        # h_active = 0x300 = 768; low byte=0x00, high nibble=0x3
        dtd = bytearray(18)
        dtd[2] = 0x00
        dtd[4] = 0x30  # h_active high nibble in upper 4 bits
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_active == 0x300

    def test_h_blanking_low_byte(self):
        dtd = _build_dtd(h_active=0, h_blanking=200)
        r = _parse_detailed_timing(dtd)
        assert r.h_blanking == 200

    def test_h_blanking_low_nibble(self):
        # h_blanking high in low nibble of byte 4
        dtd = bytearray(18)
        dtd[3] = 0x00
        dtd[4] = 0x05  # low nibble = 5 -> high bits of h_blanking
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_blanking == 0x500

    def test_h_active_and_blanking_byte4_split(self):
        """byte 4 splits h_active (high nibble) vs h_blanking (low nibble)."""
        dtd = bytearray(18)
        dtd[2] = 0x10
        dtd[3] = 0x20
        dtd[4] = 0x37  # h_active hi=3, h_blanking hi=7
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_active == 0x310
        assert r.h_blanking == 0x720

    def test_v_active_low_byte(self):
        dtd = _build_dtd(v_active=150, v_blanking=0)
        r = _parse_detailed_timing(dtd)
        assert r.v_active == 150

    def test_v_blanking_low_byte(self):
        dtd = _build_dtd(v_active=0, v_blanking=77)
        r = _parse_detailed_timing(dtd)
        assert r.v_blanking == 77

    def test_v_active_and_blanking_byte7_split(self):
        dtd = bytearray(18)
        dtd[5] = 0x40
        dtd[6] = 0x50
        dtd[7] = 0x29  # v_active hi=2, v_blanking hi=9
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_active == 0x240
        assert r.v_blanking == 0x950

    def test_h_front_porch_low_byte(self):
        dtd = _build_dtd(h_front_porch=120, h_sync_width=0, v_front_porch=0, v_sync_width=0)
        r = _parse_detailed_timing(dtd)
        assert r.h_front_porch == 120

    def test_h_front_porch_high_bits_byte11(self):
        # h_front_porch hi = byte11[7:6]
        dtd = bytearray(18)
        dtd[8] = 0x00
        dtd[11] = 0xC0  # top two bits set -> hfp hi = 3 -> +0x300
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_front_porch == 0x300

    def test_h_sync_width_low_byte(self):
        dtd = _build_dtd(h_front_porch=0, h_sync_width=44, v_front_porch=0, v_sync_width=0)
        r = _parse_detailed_timing(dtd)
        assert r.h_sync_width == 44

    def test_h_sync_width_high_bits_byte11(self):
        # h_sync_width hi = byte11[5:4]
        dtd = bytearray(18)
        dtd[9] = 0x00
        dtd[11] = 0x30  # bits 5:4 = 3 -> +0x300
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_sync_width == 0x300

    def test_v_front_porch_low_nibble(self):
        # v_front_porch low 4 bits = byte10[7:4]
        dtd = bytearray(18)
        dtd[10] = 0x70  # high nibble = 7 -> vfp low = 7
        dtd[11] = 0x00
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_front_porch == 7

    def test_v_front_porch_high_bits_byte11(self):
        # v_front_porch high 2 bits = byte11[3:2] -> shift left by 4
        dtd = bytearray(18)
        dtd[10] = 0x00
        dtd[11] = 0x0C  # bits 3:2 = 3 -> +0x30
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_front_porch == 0x30

    def test_v_sync_width_low_nibble(self):
        # v_sync_width low 4 bits = byte10[3:0]
        dtd = bytearray(18)
        dtd[10] = 0x09  # low nibble = 9
        dtd[11] = 0x00
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_sync_width == 9

    def test_v_sync_width_high_bits_byte11(self):
        # v_sync_width high 2 bits = byte11[1:0] -> shift left by 4
        dtd = bytearray(18)
        dtd[10] = 0x00
        dtd[11] = 0x03  # bits 1:0 = 3 -> +0x30
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_sync_width == 0x30

    def test_byte10_split_v_porch_vs_v_sync(self):
        """Byte 10 high nibble = v_front_porch low; low nibble = v_sync_width low."""
        dtd = bytearray(18)
        dtd[10] = 0xA5
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_front_porch == 0xA
        assert r.v_sync_width == 0x5

    def test_byte11_full_quad_split(self):
        """Byte 11 = [hfp_hi(2) | hsw_hi(2) | vfp_hi(2) | vsw_hi(2)]."""
        dtd = bytearray(18)
        dtd[11] = 0b11_10_01_00
        r = _parse_detailed_timing(bytes(dtd))
        # hfp_hi = 3, hsw_hi = 2, vfp_hi = 1, vsw_hi = 0
        assert r.h_front_porch == 0x300
        assert r.h_sync_width == 0x200
        assert r.v_front_porch == 0x10
        assert r.v_sync_width == 0x00

    def test_h_image_size_low_byte(self):
        dtd = _build_dtd(h_image_size_mm=160, v_image_size_mm=0)
        r = _parse_detailed_timing(dtd)
        assert r.h_image_size_mm == 160

    def test_v_image_size_low_byte(self):
        dtd = _build_dtd(h_image_size_mm=0, v_image_size_mm=90)
        r = _parse_detailed_timing(dtd)
        assert r.v_image_size_mm == 90

    def test_image_size_byte14_split(self):
        """byte 14 high nibble = h_image hi, low nibble = v_image hi."""
        dtd = bytearray(18)
        dtd[12] = 0x40
        dtd[13] = 0x84
        dtd[14] = 0x69  # h hi=6, v hi=9
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_image_size_mm == 0x640
        assert r.v_image_size_mm == 0x984

    def test_h_sync_positive_bit(self):
        dtd = bytearray(18)
        dtd[17] = 0x18 | 0x02
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_sync_positive is True
        assert r.v_sync_positive is False
        assert r.interlaced is False

    def test_h_sync_positive_off(self):
        dtd = bytearray(18)
        dtd[17] = 0xFD  # all bits except 0x02
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_sync_positive is False

    def test_v_sync_positive_bit(self):
        dtd = bytearray(18)
        dtd[17] = 0x18 | 0x04
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_sync_positive is True
        assert r.h_sync_positive is False
        assert r.interlaced is False

    def test_v_sync_positive_off(self):
        dtd = bytearray(18)
        dtd[17] = 0xFB  # all bits except 0x04
        r = _parse_detailed_timing(bytes(dtd))
        assert r.v_sync_positive is False

    def test_interlaced_bit(self):
        dtd = bytearray(18)
        dtd[17] = 0x18 | 0x80
        r = _parse_detailed_timing(bytes(dtd))
        assert r.interlaced is True
        assert r.h_sync_positive is False
        assert r.v_sync_positive is False

    def test_interlaced_off(self):
        dtd = bytearray(18)
        dtd[17] = 0x7F  # all bits except 0x80
        r = _parse_detailed_timing(bytes(dtd))
        assert r.interlaced is False

    def test_flags_all_three_independent(self):
        dtd = bytearray(18)
        dtd[17] = 0x18 | 0x86  # 0x80 | 0x04 | 0x02
        r = _parse_detailed_timing(bytes(dtd))
        assert r.h_sync_positive is True
        assert r.v_sync_positive is True
        assert r.interlaced is True

    def test_realistic_1080p_dtd_round_trip(self):
        dtd = _build_dtd()
        r = _parse_detailed_timing(dtd)
        assert r.pixel_clock_khz == 148500
        assert r.h_active == 1920
        assert r.h_blanking == 280
        assert r.v_active == 1080
        assert r.v_blanking == 45
        assert r.h_front_porch == 88
        assert r.h_sync_width == 44
        assert r.v_front_porch == 4
        assert r.v_sync_width == 5
        assert r.h_image_size_mm == 1600
        assert r.v_image_size_mm == 900
        assert r.h_sync_positive is True
        assert r.v_sync_positive is True
        assert r.interlaced is False


class TestParseChromaticityByteLevel:
    """Pin Rx/Ry/Gx/Gy/Bx/By/Wx/Wy decode from 10-bit packed slots (bytes 25-34)."""

    def _block(self, overrides=None):
        """Build a 35-byte buffer where bytes 25-34 carry chromaticity data."""
        b = bytearray(35)
        if overrides:
            for k, v in overrides.items():
                b[k] = v
        return bytes(b)

    def test_all_zero_yields_zero_coords(self):
        c = _parse_chromaticity(self._block())
        for v in (c.red_x, c.red_y, c.green_x, c.green_y,
                  c.blue_x, c.blue_y, c.white_x, c.white_y):
            assert v == 0.0

    def test_red_x_high_byte_only(self):
        # block[27] = Rx high byte; expected = (0xFF << 2) / 1024
        c = _parse_chromaticity(self._block({27: 0xFF}))
        assert c.red_x == (0xFF << 2) / 1024.0

    def test_red_x_low_bits_from_byte25(self):
        # block[25] top 2 bits = Rx low 2 bits
        c = _parse_chromaticity(self._block({25: 0xC0}))
        assert c.red_x == (0 << 2 | 0x3) / 1024.0
        assert c.red_y == 0.0

    def test_red_y_low_bits_from_byte25(self):
        c = _parse_chromaticity(self._block({25: 0x30}))
        assert c.red_y == (0 << 2 | 0x3) / 1024.0
        assert c.red_x == 0.0

    def test_red_y_high_byte_28(self):
        c = _parse_chromaticity(self._block({28: 0xFF}))
        assert c.red_y == (0xFF << 2) / 1024.0

    def test_green_x_low_bits_byte25(self):
        c = _parse_chromaticity(self._block({25: 0x0C}))
        assert c.green_x == (0 << 2 | 0x3) / 1024.0

    def test_green_x_high_byte_29(self):
        c = _parse_chromaticity(self._block({29: 0xAA}))
        assert c.green_x == (0xAA << 2) / 1024.0

    def test_green_y_low_bits_byte25(self):
        c = _parse_chromaticity(self._block({25: 0x03}))
        assert c.green_y == 0x3 / 1024.0

    def test_green_y_high_byte_30(self):
        c = _parse_chromaticity(self._block({30: 0x55}))
        assert c.green_y == (0x55 << 2) / 1024.0

    def test_blue_x_low_bits_byte26(self):
        c = _parse_chromaticity(self._block({26: 0xC0}))
        assert c.blue_x == (0 << 2 | 0x3) / 1024.0

    def test_blue_x_high_byte_31(self):
        c = _parse_chromaticity(self._block({31: 0x80}))
        assert c.blue_x == (0x80 << 2) / 1024.0

    def test_blue_y_low_bits_byte26(self):
        c = _parse_chromaticity(self._block({26: 0x30}))
        assert c.blue_y == 0x3 / 1024.0

    def test_blue_y_high_byte_32(self):
        c = _parse_chromaticity(self._block({32: 0x40}))
        assert c.blue_y == (0x40 << 2) / 1024.0

    def test_white_x_low_bits_byte26(self):
        c = _parse_chromaticity(self._block({26: 0x0C}))
        assert c.white_x == 0x3 / 1024.0

    def test_white_x_high_byte_33(self):
        c = _parse_chromaticity(self._block({33: 0x77}))
        assert c.white_x == (0x77 << 2) / 1024.0

    def test_white_y_low_bits_byte26(self):
        c = _parse_chromaticity(self._block({26: 0x03}))
        assert c.white_y == 0x3 / 1024.0

    def test_white_y_high_byte_34(self):
        c = _parse_chromaticity(self._block({34: 0x88}))
        assert c.white_y == (0x88 << 2) / 1024.0

    def test_byte25_full_split_rx_ry_gx_gy(self):
        """byte 25 = [Rx_lo(2) | Ry_lo(2) | Gx_lo(2) | Gy_lo(2)]."""
        c = _parse_chromaticity(self._block({25: 0b11_10_01_00}))
        assert c.red_x == 3 / 1024.0
        assert c.red_y == 2 / 1024.0
        assert c.green_x == 1 / 1024.0
        assert c.green_y == 0 / 1024.0

    def test_byte26_full_split_bx_by_wx_wy(self):
        """byte 26 = [Bx_lo(2) | By_lo(2) | Wx_lo(2) | Wy_lo(2)]."""
        c = _parse_chromaticity(self._block({26: 0b11_10_01_00}))
        assert c.blue_x == 3 / 1024.0
        assert c.blue_y == 2 / 1024.0
        assert c.white_x == 1 / 1024.0
        assert c.white_y == 0 / 1024.0

    def test_combined_high_and_low_bits(self):
        """High byte and 2 low bits combine via (hi << 2) | lo, divided by 1024."""
        c = _parse_chromaticity(self._block({25: 0xC0, 27: 0xAB}))
        # Rx hi=0xAB, lo=3 -> (0xAB<<2)|3 = 0x2AF = 687
        assert c.red_x == ((0xAB << 2) | 0x3) / 1024.0

    def test_divisor_is_1024(self):
        """Mutating the 1024.0 constant would shift all coords."""
        c = _parse_chromaticity(self._block({27: 0x01}))
        # (1 << 2) / 1024.0 = 4/1024 = 0.00390625
        assert c.red_x == pytest.approx(4.0 / 1024.0)


def _make_block_with_descriptor(desc):
    """Build a valid 128-byte base block with `desc` as the first descriptor slot."""
    block = bytearray(BLOCK_SIZE)
    block[:8] = EDID_HEADER
    block[18] = 1
    block[19] = 3
    block[54:54 + 18] = desc
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


def _make_block_with_descriptors(descs):
    block = bytearray(BLOCK_SIZE)
    block[:8] = EDID_HEADER
    block[18] = 1
    block[19] = 3
    for i, d in enumerate(descs):
        assert len(d) == 18
        block[54 + i * 18:54 + (i + 1) * 18] = d
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


class TestParseDescriptorsByteLevel:
    """Pin descriptor tag dispatch and DTD-vs-display-descriptor detection."""

    def _empty_desc(self, tag, payload=b"             "):
        """Build a 18-byte display descriptor with payload right-padded with spaces."""
        d = bytearray(18)
        d[0] = 0x00
        d[1] = 0x00
        d[2] = 0x00
        d[3] = tag
        d[4] = 0x00
        d[5:18] = payload[:13].ljust(13, b" ")
        return bytes(d)

    def test_nonzero_byte0_means_dtd(self):
        """Tag dispatch: if desc[0] != 0, treat as DTD."""
        d = bytearray(18)
        d[0] = 0x01  # non-zero
        d[3] = 0xFC  # would be monitor name tag if a display descriptor
        block = _make_block_with_descriptor(bytes(d))
        b = parse_base_block(block)
        assert len(b.detailed_timings) == 1
        assert b.monitor_name is None

    def test_nonzero_byte1_means_dtd(self):
        d = bytearray(18)
        d[0] = 0x00
        d[1] = 0x01  # non-zero -> DTD
        d[3] = 0xFC
        block = _make_block_with_descriptor(bytes(d))
        b = parse_base_block(block)
        assert len(b.detailed_timings) == 1
        assert b.monitor_name is None

    def test_both_byte0_and_byte1_zero_means_display_descriptor(self):
        d = self._empty_desc(0xFC, b"Hello        ")
        block = _make_block_with_descriptor(d)
        b = parse_base_block(block)
        assert len(b.detailed_timings) == 0
        assert b.monitor_name == "Hello"

    def test_tag_fc_is_monitor_name(self):
        d = self._empty_desc(0xFC, b"MyMonitor\n   ")
        block = _make_block_with_descriptor(d)
        b = parse_base_block(block)
        assert b.monitor_name == "MyMonitor"
        assert b.monitor_serial is None

    def test_tag_ff_is_monitor_serial(self):
        d = self._empty_desc(0xFF, b"SN-42       ")
        block = _make_block_with_descriptor(d)
        b = parse_base_block(block)
        assert b.monitor_serial == "SN-42"
        assert b.monitor_name is None

    def test_tag_fd_is_display_range_limits(self):
        d = bytearray(18)
        d[3] = 0xFD
        d[5] = 24    # min_v
        d[6] = 144   # max_v
        d[7] = 30    # min_h
        d[8] = 200   # max_h
        d[9] = 60    # pixel clock raw (mhz / 10)
        block = _make_block_with_descriptor(bytes(d))
        b = parse_base_block(block)
        assert b.display_range_limits is not None
        rl = b.display_range_limits
        assert rl.min_v_rate_hz == 24
        assert rl.max_v_rate_hz == 144
        assert rl.min_h_rate_khz == 30
        assert rl.max_h_rate_khz == 200
        assert rl.max_pixel_clock_mhz == 600  # 60 * 10

    def test_range_limits_pixel_clock_multiplier_is_10(self):
        d = bytearray(18)
        d[3] = 0xFD
        d[9] = 1
        block = _make_block_with_descriptor(bytes(d))
        b = parse_base_block(block)
        assert b.display_range_limits.max_pixel_clock_mhz == 10

    def test_range_limits_byte_indices_distinct(self):
        d = bytearray(18)
        d[3] = 0xFD
        d[5] = 1
        d[6] = 2
        d[7] = 3
        d[8] = 4
        d[9] = 5
        block = _make_block_with_descriptor(bytes(d))
        rl = parse_base_block(block).display_range_limits
        assert rl.min_v_rate_hz == 1
        assert rl.max_v_rate_hz == 2
        assert rl.min_h_rate_khz == 3
        assert rl.max_h_rate_khz == 4
        assert rl.max_pixel_clock_mhz == 50

    def test_tag_fe_is_other_descriptor(self):
        d = self._empty_desc(0xFE, b"freeform text")
        block = _make_block_with_descriptor(d)
        b = parse_base_block(block)
        tags = [od.tag for od in b.other_descriptors]
        assert 0xFE in tags
        assert b.monitor_name is None
        assert b.monitor_serial is None
        assert b.display_range_limits is None

    def test_unknown_tag_is_other_descriptor(self):
        d = self._empty_desc(0xF0)
        block = _make_block_with_descriptor(d)
        b = parse_base_block(block)
        tags = [od.tag for od in b.other_descriptors]
        assert 0xF0 in tags

    def test_monitor_name_slice_starts_at_byte5(self):
        d = bytearray(18)
        d[3] = 0xFC
        d[4] = 0xFF  # must be ignored
        d[5:18] = b"NAME         "
        block = _make_block_with_descriptor(bytes(d))
        b = parse_base_block(block)
        assert b.monitor_name == "NAME"

    def test_monitor_name_rstrip_strips_spaces_and_newline(self):
        d = bytearray(18)
        d[3] = 0xFC
        d[5:18] = b"X\n           "
        block = _make_block_with_descriptor(bytes(d))
        assert parse_base_block(block).monitor_name == "X"

    def test_descriptor_loop_iterates_four_slots(self):
        """All 4 descriptor slots are parsed."""
        descs = []
        for i in range(4):
            d = bytearray(18)
            d[3] = 0xF0 + i  # unique unknown tag per slot
            descs.append(bytes(d))
        block = _make_block_with_descriptors(descs)
        b = parse_base_block(block)
        assert len(b.other_descriptors) == 4
        tags = sorted(od.tag for od in b.other_descriptors)
        assert tags == [0xF0, 0xF1, 0xF2, 0xF3]

    def test_descriptor_offset_is_54_plus_18i(self):
        """DTD detection uses each slot's own bytes 0-1, not slot 0."""
        # Slot 0 = display descriptor (monitor name)
        # Slot 1 = DTD
        d0 = self._empty_desc(0xFC, b"FIRST        ")
        d1 = _build_dtd(pixel_clock_khz=100, h_active=10)
        block = _make_block_with_descriptors([d0, d1])
        b = parse_base_block(block)
        assert b.monitor_name == "FIRST"
        assert len(b.detailed_timings) == 1
        assert b.detailed_timings[0].pixel_clock_khz == 100


class TestParseFeaturesByteLevel:
    """Pin features byte decode (DPMS bits, sRGB, preferred timing, CVT/GTF, etc.)."""

    def _block(self, overrides=None):
        b = bytearray(128)
        b[18:20] = b"\x01\x04"
        if overrides:
            for k, v in overrides.items():
                b[k] = v
        return bytes(b)

    def test_manufacture_week_is_byte16(self):
        f = _parse_features(self._block({16: 25}))
        assert f.manufacture_week == 25

    def test_manufacture_year_offset_1990(self):
        f = _parse_features(self._block({17: 30}))
        assert f.manufacture_year == 2020  # 30 + 1990

    def test_manufacture_year_zero_is_1990(self):
        f = _parse_features(self._block({17: 0}))
        assert f.manufacture_year == 1990

    def test_is_digital_bit7_set(self):
        f = _parse_features(self._block({20: 0x80}))
        assert f.video_input.is_digital is True

    def test_is_digital_bit7_clear(self):
        f = _parse_features(self._block({20: 0x7F}))
        assert f.video_input.is_digital is False

    def test_digital_bit_depth_code(self):
        # byte20 = 0x80 | (code << 4); code=2 -> 8 bpc
        f = _parse_features(self._block({20: 0x80 | (2 << 4)}))
        assert f.video_input.bit_depth == 8

    def test_digital_bit_depth_code_6(self):
        f = _parse_features(self._block({20: 0x80 | (6 << 4)}))
        assert f.video_input.bit_depth == 16

    def test_digital_bit_depth_undefined(self):
        f = _parse_features(self._block({20: 0x80}))  # code=0 -> 0
        assert f.video_input.bit_depth == 0

    def test_digital_bit_depth_reserved_code_7(self):
        """Reserved code 7 must stay distinct from undefined code 0."""
        f = _parse_features(self._block({20: 0x80 | (7 << 4)}))
        assert f.video_input.bit_depth is None

    def test_digital_interface_hdmi_a(self):
        f = _parse_features(self._block({20: 0x80 | 2}))
        assert f.video_input.interface == "HDMI-a"

    def test_digital_interface_displayport(self):
        f = _parse_features(self._block({20: 0x80 | 5}))
        assert f.video_input.interface == "DisplayPort"

    def test_digital_interface_unknown_is_none(self):
        f = _parse_features(self._block({20: 0x80 | 9}))
        assert f.video_input.interface is None

    def test_analog_bit_depth_is_none(self):
        """When not digital, bit_depth and interface are None."""
        f = _parse_features(self._block({20: 0x60}))
        assert f.video_input.bit_depth is None
        assert f.video_input.interface is None

    def test_screen_width_is_byte21(self):
        f = _parse_features(self._block({21: 160, 22: 90}))
        assert f.screen_width_cm == 160

    def test_screen_height_is_byte22(self):
        f = _parse_features(self._block({21: 160, 22: 90}))
        assert f.screen_height_cm == 90

    def test_gamma_decode_formula(self):
        # gamma_raw = 120 -> 120/100 + 1.0 = 2.2
        f = _parse_features(self._block({23: 120}))
        assert f.gamma == pytest.approx(2.2)

    def test_gamma_zero_decode(self):
        f = _parse_features(self._block({23: 0}))
        # 0/100 + 1.0 = 1.0
        assert f.gamma == pytest.approx(1.0)

    def test_gamma_ff_is_none(self):
        f = _parse_features(self._block({23: 0xFF}))
        assert f.gamma is None

    def test_dpms_standby_bit7(self):
        f = _parse_features(self._block({24: 0x80}))
        assert f.dpms_standby is True
        assert f.dpms_suspend is False
        assert f.dpms_active_off is False

    def test_dpms_suspend_bit6(self):
        f = _parse_features(self._block({24: 0x40}))
        assert f.dpms_suspend is True
        assert f.dpms_standby is False
        assert f.dpms_active_off is False

    def test_dpms_active_off_bit5(self):
        f = _parse_features(self._block({24: 0x20}))
        assert f.dpms_active_off is True
        assert f.dpms_standby is False
        assert f.dpms_suspend is False

    def test_srgb_default_bit2(self):
        f = _parse_features(self._block({24: 0x04}))
        assert f.srgb_default is True
        assert f.preferred_timing_native is False
        assert f.continuous_frequency is False

    def test_preferred_timing_bit1(self):
        f = _parse_features(self._block({24: 0x02}))
        assert f.preferred_timing_native is True
        assert f.srgb_default is False
        assert f.continuous_frequency is False

    def test_continuous_frequency_bit0(self):
        f = _parse_features(self._block({24: 0x01}))
        assert f.continuous_frequency is True
        assert f.srgb_default is False
        assert f.preferred_timing_native is False

    def test_digital_color_type_lookup(self):
        # is_digital + color_bits = 1 -> "RGB 4:4:4 + YCrCb 4:4:4"
        f = _parse_features(self._block({20: 0x80, 24: 0x08}))
        assert f.color_type == "RGB 4:4:4 + YCrCb 4:4:4"

    def test_digital_color_type_3(self):
        # code 3 -> "RGB 4:4:4 + YCrCb 4:4:4 + YCrCb 4:2:2"
        f = _parse_features(self._block({20: 0x80, 24: 0x18}))
        assert f.color_type == "RGB 4:4:4 + YCrCb 4:4:4 + YCrCb 4:2:2"

    def test_analog_color_type_rgb(self):
        # not digital, color_bits = 1 -> "RGB"
        f = _parse_features(self._block({20: 0x00, 24: 0x08}))
        assert f.color_type == "RGB"

    def test_analog_color_type_monochrome(self):
        f = _parse_features(self._block({20: 0x00, 24: 0x00}))
        assert f.color_type == "Monochrome"

    def test_analog_color_type_non_rgb(self):
        f = _parse_features(self._block({20: 0x00, 24: 0x10}))
        assert f.color_type == "Non-RGB"

    def test_analog_color_type_undefined(self):
        f = _parse_features(self._block({20: 0x00, 24: 0x18}))
        assert f.color_type == "Undefined"

    def test_all_dpms_and_low_bits_combined(self):
        # 0xE7 = 0x80|0x40|0x20|0x04|0x02|0x01
        f = _parse_features(self._block({20: 0x80, 24: 0xE7}))
        assert f.dpms_standby is True
        assert f.dpms_suspend is True
        assert f.dpms_active_off is True
        assert f.srgb_default is True
        assert f.preferred_timing_native is True
        assert f.continuous_frequency is True


class TestParseDescriptorsHelperReturnTuple:
    """Pin the 5-element tuple ordering returned by _parse_descriptors."""

    def test_return_tuple_arity(self):
        block = bytearray(128)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        block[127] = compute_checksum(bytes(block))
        result = _parse_descriptors(bytes(block))
        assert len(result) == 5

    def test_return_tuple_order(self):
        block = bytearray(128)
        block[:8] = EDID_HEADER
        block[18] = 1
        block[19] = 3
        # slot 0 = DTD
        block[54:54 + 18] = _build_dtd(pixel_clock_khz=100)
        # slot 1 = monitor name
        d = bytearray(18)
        d[3] = 0xFC
        d[5:18] = b"NAME         "
        block[54 + 18:54 + 36] = bytes(d)
        # slot 2 = serial
        d = bytearray(18)
        d[3] = 0xFF
        d[5:18] = b"SERIAL       "
        block[54 + 36:54 + 54] = bytes(d)
        # slot 3 = range limits
        d = bytearray(18)
        d[3] = 0xFD
        d[5] = 1
        d[9] = 2
        block[54 + 54:54 + 72] = bytes(d)
        block[127] = compute_checksum(bytes(block))

        dtds, name, serial, rl, others = _parse_descriptors(bytes(block))
        assert len(dtds) == 1 and dtds[0].pixel_clock_khz == 100
        assert name == "NAME"
        assert serial == "SERIAL"
        assert rl is not None and rl.min_v_rate_hz == 1
        assert others == []


# ===================================================================
# parser/displayid.py byte-level mutation kills (M3.A)
# ===================================================================


def _probe_timing_bytes():
    # Legal maximum blanking leaves space for individual porch and sync probes.
    data = bytearray(20)
    data[6:8] = data[14:16] = b"\xff\xff"
    return data


def _did_data_block(tag: int, revision: int, payload: bytes) -> bytes:
    return bytes([tag, revision, len(payload)]) + payload


def _did_make_block(
    *,
    version: int = 0x12,
    product_type: int = 0x05,
    ext_count: int = 0,
    data_blocks=None,
) -> bytes:
    """Build a synthetic 128-byte DisplayID block with valid checksums."""
    if data_blocks is None:
        data_blocks = []
    block = bytearray(128)
    block[0] = 0x70
    block[1] = version
    block[3] = product_type
    block[4] = ext_count
    pos = 5
    for db in data_blocks:
        block[pos:pos + len(db)] = db
        pos += len(db)
    length = pos - 5
    block[2] = length
    cs_pos = 5 + length
    partial = sum(block[1:cs_pos]) & 0xFF
    block[cs_pos] = (256 - partial) & 0xFF
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


class TestParseDisplayIDBlockByteLevel:
    """Pin parse_displayid_block header decode and checksum invariants."""

    def test_version_major_is_high_nibble(self):
        # 0x35 -> major=3, minor=5
        b = _did_make_block(version=0x35)
        p = _parse_did_block(b)
        assert p.version_major == 3
        assert p.version_minor == 5

    def test_version_minor_is_low_nibble(self):
        b = _did_make_block(version=0x1A)
        p = _parse_did_block(b)
        assert p.version_major == 1
        assert p.version_minor == 0xA

    def test_version_byte_read_from_offset_1(self):
        # Distinguish version (offset 1) from tag (offset 0)
        b = bytearray(_did_make_block(version=0x21))
        # tag is at 0; mutating offset 1 changes the version
        assert b[1] == 0x21
        p = _parse_did_block(bytes(b))
        assert p.version_major == 2 and p.version_minor == 1

    def test_length_read_from_offset_2(self):
        # When no data blocks, length must be 0
        b = _did_make_block(data_blocks=[])
        p = _parse_did_block(b)
        assert p.length == 0

    def test_length_reflects_payload_size(self):
        db = _did_data_block(0x0A, 0, b"\x00" * 4)  # 3 hdr + 4 payload = 7
        b = _did_make_block(data_blocks=[db])
        p = _parse_did_block(b)
        assert p.length == 7

    def test_product_type_read_from_offset_3(self):
        b = _did_make_block(product_type=0x42)
        p = _parse_did_block(b)
        assert p.product_type == 0x42

    def test_extension_count_read_from_offset_4(self):
        b = bytearray(_did_make_block())
        # Adjust ext_count byte and recompute checksums
        b[4] = 0x07
        # Reset section checksum byte
        length = b[2]
        cs_pos = 5 + length
        b[cs_pos] = 0
        partial = sum(b[1:cs_pos]) & 0xFF
        b[cs_pos] = (256 - partial) & 0xFF
        b[127] = compute_checksum(bytes(b))
        p = _parse_did_block(bytes(b))
        assert p.extension_count == 7

    def test_tag_must_be_0x70(self):
        b = bytearray(_did_make_block())
        b[0] = 0x71
        b[127] = compute_checksum(bytes(b))
        with pytest.raises(ValueError, match="Not a DisplayID block"):
            _parse_did_block(bytes(b))

    def test_block_size_must_be_128(self):
        with pytest.raises(ValueError, match="must be 128 bytes"):
            _parse_did_block(b"\x70" * 127)

    def test_section_checksum_sums_to_zero_mod_256(self):
        b = _did_make_block()
        length = b[2]
        cs_pos = 5 + length
        # Bytes 1..cs_pos inclusive must sum to 0 mod 256
        s = sum(b[1:cs_pos + 1]) & 0xFF
        assert s == 0
        # Parsing must not raise
        _parse_did_block(b)

    def test_section_checksum_invalid_raises(self):
        b = bytearray(_did_make_block())
        length = b[2]
        cs_pos = 5 + length
        b[cs_pos] = (b[cs_pos] + 1) & 0xFF  # break section sum by 1
        b[127] = compute_checksum(bytes(b))  # keep EDID ext checksum valid
        with pytest.raises(ValueError, match="checksum invalid"):
            _parse_did_block(bytes(b))

    def test_edid_extension_checksum_invalid_raises(self):
        b = bytearray(_did_make_block())
        b[127] = (b[127] + 1) & 0xFF
        with pytest.raises(ValueError, match="checksum invalid"):
            _parse_did_block(bytes(b))

    def test_length_above_121_raises(self):
        b = bytearray(_did_make_block())
        b[2] = 122
        b[127] = compute_checksum(bytes(b))
        with pytest.raises(ValueError, match="exceeds maximum 121"):
            _parse_did_block(bytes(b))

    def test_length_exactly_121_allowed(self):
        # length 121 is the boundary that must NOT raise oversize
        b = bytearray(128)
        b[0] = 0x70
        b[1] = 0x12
        b[2] = 121
        b[3] = 0x05
        b[4] = 0x00
        # checksum byte is at 5 + 121 = 126
        cs_pos = 126
        partial = sum(b[1:cs_pos]) & 0xFF
        b[cs_pos] = (256 - partial) & 0xFF
        b[127] = compute_checksum(bytes(b))
        # Must not raise "exceeds maximum"
        p = _parse_did_block(bytes(b))
        assert p.length == 121

    def test_end_sentinel_rejects_hidden_records(self):
        db_good = _did_data_block(0x0A, 0, b"AA")
        db_after = _did_data_block(0x0B, 0, b"ZZ")
        b = _did_make_block(data_blocks=[db_good, bytes(3), db_after])
        with pytest.raises(ValueError, match="Invalid DisplayID padding"):
            _parse_did_block(b)


class TestParseDisplayIDTimingType1ByteLevel:
    """Pin Type I (tag 0x03) 20-byte timing decode: 10 kHz pixel clock."""

    def _t1(self, b: bytes):
        return decode_displayid_timing(b, type7=False)

    def test_pixel_clock_multiplier_is_10khz(self):
        # stored=0 -> (0+1)*10 = 10 kHz
        t = bytes([0, 0, 0]) + bytes(_probe_timing_bytes()[3:])
        assert self._t1(t).pixel_clock_khz == 10

    def test_pixel_clock_byte0_low(self):
        # stored=99 -> (99+1)*10 = 1000 kHz
        t = bytes([99, 0, 0]) + bytes(_probe_timing_bytes()[3:])
        assert self._t1(t).pixel_clock_khz == 1000

    def test_pixel_clock_byte1_shifted_8(self):
        # stored 0x0100 = 256 -> (257)*10 = 2570
        t = bytes([0x00, 0x01, 0x00]) + bytes(_probe_timing_bytes()[3:])
        assert self._t1(t).pixel_clock_khz == 2570

    def test_pixel_clock_byte2_shifted_16(self):
        # stored 0x010000 -> (65537)*10 = 655370
        t = bytes([0x00, 0x00, 0x01]) + bytes(_probe_timing_bytes()[3:])
        assert self._t1(t).pixel_clock_khz == 655370

    def test_pixel_clock_1080p60(self):
        # 1080p60: 148500 kHz -> stored 14849
        pclk = 14849
        t = bytes([pclk & 0xFF, (pclk >> 8) & 0xFF, (pclk >> 16) & 0xFF]) + bytes(_probe_timing_bytes()[3:])
        assert self._t1(t).pixel_clock_khz == 148500

    def test_interlaced_bit_is_0x10(self):
        t = _probe_timing_bytes()
        t[3] = 0x10
        assert self._t1(bytes(t)).interlaced is True

    def test_preferred_bit_is_0x80(self):
        t = _probe_timing_bytes()
        t[3] = 0x80
        assert self._t1(bytes(t)).preferred is True

    def test_interlaced_off_when_bit_clear(self):
        t = _probe_timing_bytes()
        t[3] = 0x80  # only preferred
        decoded = self._t1(bytes(t))
        assert decoded.interlaced is False
        assert decoded.preferred is True

    def test_h_active_le16_plus1_bytes_4_5(self):
        t = _probe_timing_bytes()
        t[4] = 0x7F  # 1919 -> 1920
        t[5] = 0x07
        assert self._t1(bytes(t)).h_active == 1920

    def test_h_blank_le16_plus1_bytes_6_7(self):
        t = _probe_timing_bytes()
        t[6] = 0x17  # 279 -> 280
        t[7] = 0x01
        assert self._t1(bytes(t)).h_blank == 280

    def test_h_front_porch_low15_bits_bytes_8_9(self):
        t = _probe_timing_bytes()
        t[8] = 0x57  # 87 -> 88
        t[9] = 0x00
        assert self._t1(bytes(t)).h_front_porch == 88

    def test_h_sync_positive_bit_is_byte9_top(self):
        t = _probe_timing_bytes()
        t[8] = 0x57
        t[9] = 0x80  # high bit set
        decoded = self._t1(bytes(t))
        assert decoded.h_sync_positive is True
        # h_front_porch should NOT include the top bit
        assert decoded.h_front_porch == 88

    def test_h_sync_negative_bit_clear(self):
        t = _probe_timing_bytes()
        t[8] = 0x57
        t[9] = 0x00
        assert self._t1(bytes(t)).h_sync_positive is False

    def test_h_sync_width_le16_plus1_bytes_10_11(self):
        t = _probe_timing_bytes()
        t[10] = 0x2B  # 43 -> 44
        t[11] = 0x00
        assert self._t1(bytes(t)).h_sync_width == 44

    def test_v_active_le16_plus1_bytes_12_13(self):
        t = _probe_timing_bytes()
        t[12] = 0x37  # 1079 -> 1080
        t[13] = 0x04
        assert self._t1(bytes(t)).v_active == 1080

    def test_v_blank_le16_plus1_bytes_14_15(self):
        t = _probe_timing_bytes()
        t[14] = 0x2C  # 44 -> 45
        t[15] = 0x00
        assert self._t1(bytes(t)).v_blank == 45

    def test_v_front_porch_low15_bytes_16_17(self):
        t = _probe_timing_bytes()
        t[16] = 0x03  # 3 -> 4
        t[17] = 0x00
        assert self._t1(bytes(t)).v_front_porch == 4

    def test_v_sync_positive_bit_is_byte17_top(self):
        t = _probe_timing_bytes()
        t[16] = 0x03
        t[17] = 0x80  # high bit set
        decoded = self._t1(bytes(t))
        assert decoded.v_sync_positive is True
        assert decoded.v_front_porch == 4

    def test_v_sync_width_le16_plus1_bytes_18_19(self):
        t = _probe_timing_bytes()
        t[18] = 0x04  # 4 -> 5
        t[19] = 0x00
        assert self._t1(bytes(t)).v_sync_width == 5

    def test_t1_via_payload_function_parses_one(self):
        t = bytes([0x63, 0x39, 0x00,  # pixel = (14691+1)*10 = 146920
                   0x00,
                   0x7F, 0x07, 0x17, 0x01,  # h_active=1920, h_blank=280
                   0x57, 0x80, 0x2B, 0x00,  # h_fp=88 +pos, h_sw=44
                   0x37, 0x04, 0x2C, 0x00,  # v_active=1080, v_blank=45
                   0x03, 0x80, 0x04, 0x00]) # v_fp=4 +pos, v_sw=5
        out = decode_displayid_records((Record(5, 3, t, 0),))[0]
        assert len(out) == 1
        assert out[0].h_active == 1920
        assert out[0].pixel_clock_khz == 146920


class TestParseDisplayIDTimingType7ByteLevel:
    """Pin Type VII (tag 0x22) — same layout as Type I but 1 kHz multiplier."""

    def _t7(self, b: bytes):
        return decode_displayid_timing(b, type7=True)

    def test_pixel_clock_multiplier_is_1khz(self):
        t = bytes([0, 0, 0]) + bytes(_probe_timing_bytes()[3:])
        # stored=0 -> (0+1)*1 = 1 kHz
        assert self._t7(t).pixel_clock_khz == 1

    def test_pixel_clock_byte1_shift(self):
        t = bytes([0x00, 0x01, 0x00]) + bytes(_probe_timing_bytes()[3:])
        # (0x0100+1)*1 = 257
        assert self._t7(t).pixel_clock_khz == 257

    def test_pixel_clock_byte2_shift(self):
        t = bytes([0x00, 0x00, 0x01]) + bytes(_probe_timing_bytes()[3:])
        # (0x010000+1)*1 = 65537
        assert self._t7(t).pixel_clock_khz == 65537

    def test_pixel_clock_594mhz_4k60(self):
        # 594000 kHz -> stored 593999 = 0x0910CF
        pclk = 593999
        t = bytes([pclk & 0xFF, (pclk >> 8) & 0xFF, (pclk >> 16) & 0xFF]) + bytes(_probe_timing_bytes()[3:])
        assert self._t7(t).pixel_clock_khz == 594000

    def test_type1_and_type7_differ_by_10x(self):
        # Same raw bytes parsed under each layout: T1 should be 10x T7.
        raw = bytes([0x63, 0x00, 0x00]) + bytes(_probe_timing_bytes()[3:])  # stored 99
        t1 = decode_displayid_timing(raw, type7=False).pixel_clock_khz
        t7 = decode_displayid_timing(raw, type7=True).pixel_clock_khz
        assert t1 == 1000  # (99+1)*10
        assert t7 == 100   # (99+1)*1
        assert t1 == 10 * t7

    def test_t7_payload_helper(self):
        # One 20-byte Type VII descriptor
        pclk = 148499  # -> 148500 kHz
        t = _probe_timing_bytes()
        t[0] = pclk & 0xFF
        t[1] = (pclk >> 8) & 0xFF
        t[2] = (pclk >> 16) & 0xFF
        t[4] = 0x7F  # h_active 1920
        t[5] = 0x07
        out = _parse_displayid_timing_type7(bytes(t))
        assert len(out) == 1
        assert out[0].pixel_clock_khz == 148500
        assert out[0].h_active == 1920

class TestParseProductIdentityByteLevel:
    @pytest.mark.parametrize("vendor", [b"\0\0\0", b"\x01\x23\x45", b"\xff\xff\xff"])
    @pytest.mark.parametrize("year", [0, 15, 25, 99, 255])
    def test_oui_and_year_byte(self, vendor, year):
        raw = vendor + bytes(7) + bytes([year, 3]) + b"XYZ"
        pid = _inspect_did_record(0x20, raw).product_identity
        assert pid.manufacturer == vendor.hex("-").upper()
        assert pid.model_year == (year + 2000 if year else None)
        assert pid.model_string == "XYZ"

    @pytest.mark.parametrize("fields", ["350f00", "010100", "010e00", "ff0000", "011902c3a9"])
    def test_bad_v2_identification_keeps_raw_record(self, fields):
        raw = bytes(9) + bytes.fromhex(fields)
        block = _inspect_did_record(0x20, raw)
        assert block.product_identity is None and block.parse_warnings
        assert block.data_blocks[0].payload == raw

    @pytest.mark.parametrize("index", range(6))
    def test_product_and_serial_byte_significance(self, index):
        data = bytearray(b"AAA" + bytes(9))
        data[index + 3] = 0xAB
        pid = _inspect_did_record(0, bytes(data)).product_identity
        assert pid.product_code == (0xAB << (8 * index) if index < 2 else 0)
        assert pid.serial_number == (0xAB << (8 * (index - 2)) if index >= 2 else 0)


class TestParseEotfByteLevel:
    @pytest.mark.parametrize("transfer_id", range(16))
    def test_transfer_id_comes_from_header(self, transfer_id):
        data = b"\x00\x02\xaa"
        result = _inspect_did_record(0x0E, data, transfer_id << 4).eotf
        assert result.transfer_id == transfer_id
        assert result.curves == (b"\xaa",)


# ===================================================================
# M4.B: parse_edid entry-point pins (parser/__init__.py: 10 survivors)
# ===================================================================


def _m4b_base_only_edid(extension_count: int = 0) -> bytes:
    """Construct a base-only EDID with configurable extension_count byte."""
    ba = bytearray(BLOCK_SIZE)
    ba[0:8] = EDID_HEADER
    mfr = (20 << 10) | (19 << 5) | 20  # "TST"
    ba[8] = (mfr >> 8) & 0xFF
    ba[9] = mfr & 0xFF
    ba[10] = 0x01
    ba[11] = 0x00
    ba[12:16] = b"\x01\x00\x00\x00"
    ba[16] = 1
    ba[17] = 30
    ba[18] = 1
    ba[19] = 4
    ba[20] = 0xA5
    ba[21] = 60
    ba[22] = 34
    ba[23] = 120
    ba[24] = 0x06
    ba[126] = extension_count
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


def _m4b_zero_ext_block(first_byte: int = 0x00) -> bytes:
    """Build a 128-byte extension block with given tag and valid checksum."""
    ba = bytearray(BLOCK_SIZE)
    ba[0] = first_byte
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


class TestParseEdidEntryPointExact:
    """Pin parse_edid entry point — covers parser/__init__.py 10 survivors."""

    def test_empty_input_raises_value_error(self):
        with pytest.raises(ValueError, match="empty"):
            parse_edid(b"")

    def test_partial_input_raises_value_error(self):
        with pytest.raises(ValueError, match="not a multiple of 128"):
            parse_edid(b"\x00" * 127)

    def test_partial_input_129_bytes_raises(self):
        with pytest.raises(ValueError, match="not a multiple of 128"):
            parse_edid(b"\x00" * 129)

    def test_valid_base_only_returns_edid_data(self):
        raw = _m4b_base_only_edid()
        result = parse_edid(raw)
        assert isinstance(result, EdidData)
        assert result.raw == raw
        assert result.base is not None
        assert result.cta is None
        assert result.displayid is None
        assert result.extra_blocks == []

    def test_base_only_raw_field_matches_input_exactly(self):
        raw = _m4b_base_only_edid()
        result = parse_edid(raw)
        # Pin: result.raw is the entire input (identity)
        assert result.raw is raw or result.raw == raw

    def test_extension_count_mismatch_appends_warning(self):
        # Declare 0 extensions but provide 1
        raw = _m4b_base_only_edid(extension_count=0) + _m4b_zero_ext_block(
            first_byte=0x00
        )
        result = parse_edid(raw)
        assert any("extension count mismatch" in w.lower() for w in result.parse_warnings)
        # Pin: warning mentions both declared (0) and actual (1)
        msg = next(w for w in result.parse_warnings if "extension count mismatch" in w.lower())
        assert "byte[126]=0" in msg and "payload contains 1" in msg

    def test_extension_count_match_no_mismatch_warning(self):
        raw = _m4b_base_only_edid(extension_count=1) + _m4b_zero_ext_block(
            first_byte=0x00
        )
        result = parse_edid(raw)
        assert not any(
            "extension count mismatch" in w.lower() for w in result.parse_warnings
        )

    def test_unknown_extension_tag_goes_to_extra_blocks(self):
        ext = _m4b_zero_ext_block(first_byte=0x99)
        raw = _m4b_base_only_edid(extension_count=1) + ext
        result = parse_edid(raw)
        assert result.cta is None
        assert result.displayid is None
        assert len(result.extra_blocks) == 1
        assert result.extra_blocks[0] == ext

    def test_cta_tag_0x02_parses_as_cta(self):
        # Minimal CTA block: tag=0x02, rev=0x03, dtd_offset=0x04, flags=0
        cta_ba = bytearray(BLOCK_SIZE)
        cta_ba[0] = 0x02
        cta_ba[1] = 0x03
        cta_ba[2] = 0x04
        cta_ba[3] = 0x00
        cta_ba[127] = compute_checksum(bytes(cta_ba))
        raw = _m4b_base_only_edid(extension_count=1) + bytes(cta_ba)
        result = parse_edid(raw)
        assert result.cta is not None
        assert result.extra_blocks == []

    def test_multi_block_extra_unknown_blocks_preserved(self):
        ext_a = _m4b_zero_ext_block(first_byte=0x55)
        ext_b = _m4b_zero_ext_block(first_byte=0xAA)
        raw = _m4b_base_only_edid(extension_count=2) + ext_a + ext_b
        result = parse_edid(raw)
        assert len(result.extra_blocks) == 2
        # Pin: extra_blocks preserved in encounter order
        assert result.extra_blocks[0] == ext_a
        assert result.extra_blocks[1] == ext_b

    def test_num_blocks_calculation_uses_floor_div_128(self):
        # 384 bytes = 3 blocks (1 base + 2 extensions)
        ext_a = _m4b_zero_ext_block(first_byte=0x00)
        ext_b = _m4b_zero_ext_block(first_byte=0x00)
        raw = _m4b_base_only_edid(extension_count=2) + ext_a + ext_b
        result = parse_edid(raw)
        # If num_blocks used wrong divisor, parse would fail or warning mismatch
        assert not any(
            "extension count mismatch" in w.lower() for w in result.parse_warnings
        )
        assert len(result.raw) == 3 * BLOCK_SIZE

    def test_parse_warnings_is_list(self):
        raw = _m4b_base_only_edid()
        result = parse_edid(raw)
        assert isinstance(result.parse_warnings, list)


# ===================================================================
# M4.B: parser/models.py dataclass field pins (13 survivors)
# ===================================================================


class TestParserModelsDataclassExact:
    """Pin dataclass field defaults and equality for HfVsdb (6), VideoCapability (4),
    HdmiVsdb (3) — total 13 survivors in parser/models.py."""

    # ----- HfVsdb (6 survivors) -----

    def test_hfvsdb_required_fields_construct(self):
        h = HfVsdb(
            raw_payload=b"\x00",
            version=1,
            max_tmds_character_rate_mhz=600,
            max_frl_rate=3,
            vrr_min_hz=24,
            vrr_max_hz=120,
            vrr_enabled=True,
            dsc_1p2=False,
            scdc_present=True,
        )
        assert h.raw_payload == b"\x00"
        assert h.version == 1
        assert h.max_tmds_character_rate_mhz == 600
        assert h.max_frl_rate == 3
        assert h.vrr_min_hz == 24
        assert h.vrr_max_hz == 120
        assert h.vrr_enabled is True
        assert h.dsc_1p2 is False
        assert h.scdc_present is True

    def test_hfvsdb_default_allm_is_false(self):
        h = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        assert h.allm is False

    def test_hfvsdb_default_fapa_is_false(self):
        h = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        assert h.fapa is False

    def test_hfvsdb_default_dsc_max_slices_is_zero(self):
        h = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        assert h.dsc_max_slices == 0
        assert h.dsc_max_chunk_bytes == 0
        assert h.dsc_frl_rate == 0

    def test_hfvsdb_equality_with_same_fields(self):
        a = HfVsdb(
            raw_payload=b"\x01\x02",
            version=1,
            max_tmds_character_rate_mhz=340,
            max_frl_rate=3,
            vrr_min_hz=24,
            vrr_max_hz=120,
            vrr_enabled=True,
            dsc_1p2=True,
            scdc_present=True,
            allm=True,
            fapa=True,
            dsc_max_slices=8,
            dsc_max_chunk_bytes=1024,
            dsc_frl_rate=4,
        )
        b = HfVsdb(
            raw_payload=b"\x01\x02",
            version=1,
            max_tmds_character_rate_mhz=340,
            max_frl_rate=3,
            vrr_min_hz=24,
            vrr_max_hz=120,
            vrr_enabled=True,
            dsc_1p2=True,
            scdc_present=True,
            allm=True,
            fapa=True,
            dsc_max_slices=8,
            dsc_max_chunk_bytes=1024,
            dsc_frl_rate=4,
        )
        assert a == b

    def test_hfvsdb_inequality_on_field_change(self):
        base = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        diff = HfVsdb(
            raw_payload=b"",
            version=2,  # only version differs
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        assert base != diff

    # ----- VideoCapability (4 survivors) -----

    def test_videocapability_required_fields(self):
        v = VideoCapability(
            selectable_ycc_quantization=True,
            selectable_rgb_quantization=False,
            raw_byte=0xC0,
        )
        assert v.selectable_ycc_quantization is True
        assert v.selectable_rgb_quantization is False
        assert v.raw_byte == 0xC0

    def test_videocapability_default_overunderscan_fields_zero(self):
        v = VideoCapability(
            selectable_ycc_quantization=False,
            selectable_rgb_quantization=False,
            raw_byte=0,
        )
        assert v.ce_overunderscan == 0
        assert v.it_overunderscan == 0
        assert v.pt_overunderscan == 0

    def test_videocapability_equality(self):
        a = VideoCapability(
            selectable_ycc_quantization=True,
            selectable_rgb_quantization=True,
            raw_byte=0xFF,
            ce_overunderscan=3,
            it_overunderscan=2,
            pt_overunderscan=1,
        )
        b = VideoCapability(
            selectable_ycc_quantization=True,
            selectable_rgb_quantization=True,
            raw_byte=0xFF,
            ce_overunderscan=3,
            it_overunderscan=2,
            pt_overunderscan=1,
        )
        assert a == b

    def test_videocapability_inequality_on_qs(self):
        base = VideoCapability(
            selectable_ycc_quantization=False,
            selectable_rgb_quantization=False,
            raw_byte=0,
        )
        diff = VideoCapability(
            selectable_ycc_quantization=False,
            selectable_rgb_quantization=True,
            raw_byte=0,
        )
        assert base != diff

    # ----- HdmiVsdb (3 survivors) -----

    def test_hdmivsdb_required_fields(self):
        h = HdmiVsdb(
            raw_payload=b"\x03\x0C\x00",
            max_tmds_clock_mhz=340,
            source_physical_address="4.0.0.0",
            dc_30bit=True,
            dc_36bit=False,
            dc_48bit=False,
            dc_y444=True,
        )
        assert h.raw_payload == b"\x03\x0C\x00"
        assert h.max_tmds_clock_mhz == 340
        assert h.source_physical_address == "4.0.0.0"
        assert h.dc_30bit is True
        assert h.dc_36bit is False
        assert h.dc_48bit is False
        assert h.dc_y444 is True

    def test_hdmivsdb_default_content_types_all_false(self):
        h = HdmiVsdb(
            raw_payload=b"",
            max_tmds_clock_mhz=0,
            source_physical_address="0.0.0.0",
            dc_30bit=False,
            dc_36bit=False,
            dc_48bit=False,
            dc_y444=False,
        )
        assert h.content_type_graphics is False
        assert h.content_type_photo is False
        assert h.content_type_cinema is False
        assert h.content_type_game is False

    def test_hdmivsdb_default_latency_fields_none(self):
        h = HdmiVsdb(
            raw_payload=b"",
            max_tmds_clock_mhz=0,
            source_physical_address="0.0.0.0",
            dc_30bit=False,
            dc_36bit=False,
            dc_48bit=False,
            dc_y444=False,
        )
        assert h.video_latency_ms is None
        assert h.audio_latency_ms is None
        assert h.interlaced_video_latency_ms is None
        assert h.interlaced_audio_latency_ms is None

    def test_hdmivsdb_equality_inequality(self):
        a = HdmiVsdb(
            raw_payload=b"\x00",
            max_tmds_clock_mhz=300,
            source_physical_address="1.0.0.0",
            dc_30bit=True,
            dc_36bit=True,
            dc_48bit=False,
            dc_y444=True,
        )
        b = HdmiVsdb(
            raw_payload=b"\x00",
            max_tmds_clock_mhz=300,
            source_physical_address="1.0.0.0",
            dc_30bit=True,
            dc_36bit=True,
            dc_48bit=False,
            dc_y444=True,
        )
        assert a == b
        c = HdmiVsdb(
            raw_payload=b"\x00",
            max_tmds_clock_mhz=301,  # differs by one
            source_physical_address="1.0.0.0",
            dc_30bit=True,
            dc_36bit=True,
            dc_48bit=False,
            dc_y444=True,
        )
        assert a != c


# ===================================================================
# KILL5.E: targeted post-S20 survivor kills for
# parser/displayid.py + parser/_common.py + parser/base.py +
# parser/models.py
# ===================================================================


class TestKill5EParserCommonAudioFormatNames:
    """parser/_common.py L46 ``5: "MPEG2"`` NumberReplacer.

    Pin the AUDIO_FORMAT_NAMES dict literal: code 5 must map to "MPEG2".
    Any NumberReplacer mutation on the key 5 would either lose the
    "MPEG2" mapping or shift it to a different code.
    """

    def test_audio_format_code_5_is_mpeg2(self):
        assert _K5E_AUDIO_FORMAT_NAMES[5] == "MPEG2"

    def test_audio_format_no_other_key_maps_to_mpeg2(self):
        # Ensures that if NumberReplacer changes 5 -> some other int N,
        # the test fails because key 5 is now missing and N now holds
        # "MPEG2".
        for k, v in _K5E_AUDIO_FORMAT_NAMES.items():
            if v == "MPEG2":
                assert k == 5

    def test_audio_format_key_5_present(self):
        assert 5 in _K5E_AUDIO_FORMAT_NAMES


class TestKill5EParserCommonEstablishedTimings:
    """parser/_common.py L73 ``(36, 5, "832x624@75")`` NumberReplacer.

    Pin the bit-position 5 inside the (byte_offset, bit, label) tuple
    for the 832x624@75 established timing. NumberReplacer on the literal
    5 would change the bit field where the timing flag is read from.
    """

    def test_832x624_75_entry_is_byte_36_bit_5(self):
        matches = [t for t in _K5E_ESTABLISHED_TIMINGS if t[2] == "832x624@75"]
        assert matches == [(36, 5, "832x624@75")]

    def test_established_timings_full_layout_pinned(self):
        # Pin the entire list to guard against any single NumberReplacer
        # shifting bit positions silently elsewhere too.
        expected = [
            (35, 7, "720x400@70"),
            (35, 6, "720x400@88"),
            (35, 5, "640x480@60"),
            (35, 4, "640x480@67"),
            (35, 3, "640x480@72"),
            (35, 2, "640x480@75"),
            (35, 1, "800x600@56"),
            (35, 0, "800x600@60"),
            (36, 7, "800x600@72"),
            (36, 6, "800x600@75"),
            (36, 5, "832x624@75"),
            (36, 4, "1024x768@87i"),
            (36, 3, "1024x768@60"),
            (36, 2, "1024x768@70"),
            (36, 1, "1024x768@75"),
            (36, 0, "1280x1024@75"),
            (37, 7, "1152x870@75"),
        ]
        assert list(_K5E_ESTABLISHED_TIMINGS) == expected


class TestKill5EValidateCompleteEdidHeaderCheck:
    """parser/_common.py L137 ``if header != EDID_HEADER`` NotEq->Lt.

    Construct a base block whose 8-byte header is lexicographically
    GREATER than the real EDID_HEADER (which is 00 FF FF FF FF FF FF 00).
    For such a header:
        header != EDID_HEADER -> True  (correct, must raise)
        header <  EDID_HEADER -> False (mutant, would silently continue)
    """

    def test_header_greater_than_magic_still_raises(self):
        # Replace first byte with 0x01 so header > EDID_HEADER lex.
        data = bytearray(BLOCK_SIZE)
        data[0] = 0x01
        data[1:8] = b"\xFF\xFF\xFF\xFF\xFF\xFF\x00"
        data[126] = 0
        data[127] = compute_checksum(bytes(data))
        with pytest.raises(ValueError, match="header magic invalid"):
            _k5e_validate_complete_edid(bytes(data))

    def test_header_with_high_byte_in_middle_raises(self):
        # Header where mid-bytes are higher than the real magic.
        # EDID_HEADER[2] = 0xFF; pick something else than 0xFF for byte 2
        # but ensure header is still != magic and not < magic on every
        # element-wise compare.
        data = bytearray(BLOCK_SIZE)
        data[0:8] = b"\x00\xFF\xFF\xFF\xFF\xFF\xFF\x01"  # last byte 0x01 > 0x00
        data[126] = 0
        data[127] = compute_checksum(bytes(data))
        with pytest.raises(ValueError, match="header magic invalid"):
            _k5e_validate_complete_edid(bytes(data))

    def test_valid_header_does_not_raise_header_error(self):
        # Sanity: the real magic must pass the header check.
        data = bytearray(BLOCK_SIZE)
        data[0:8] = EDID_HEADER
        data[126] = 0
        data[127] = compute_checksum(bytes(data))
        # Should not raise (no header / checksum / ext-count issues).
        _k5e_validate_complete_edid(bytes(data))


class TestKill5EValidateCompleteEdidOffsetMul:
    """parser/_common.py L150 ``i * BLOCK_SIZE`` Mul->Pow.

    For i in {0,1}: i*128 == i**128 (0 and 1). For i >= 2 they differ:
        2 * 128 = 256
        2 ** 128 = 340282366920938463463374607431768211456
    Build a 3-block EDID with a checksum failure on block index 2 and
    assert that the error message cites ``offset 256``.
    """

    def test_checksum_error_message_cites_correct_offset_for_block_2(self):
        # Block 0: valid base
        b0 = bytearray(BLOCK_SIZE)
        b0[0:8] = EDID_HEADER
        b0[126] = 2  # 2 extension blocks
        b0[127] = compute_checksum(bytes(b0))
        # Block 1: trivially valid (all zeros + checksum)
        b1 = bytearray(BLOCK_SIZE)
        b1[127] = compute_checksum(bytes(b1))
        # Block 2: zero everything then set checksum, then corrupt it
        b2 = bytearray(BLOCK_SIZE)
        b2[127] = compute_checksum(bytes(b2))
        b2[127] = (b2[127] + 1) & 0xFF  # break checksum
        data = bytes(b0) + bytes(b1) + bytes(b2)
        with pytest.raises(ValueError) as excinfo:
            _k5e_validate_complete_edid(data)
        msg = str(excinfo.value)
        # Real: 2 * 128 = 256; mutant Pow: 2 ** 128 != 256.
        assert "offset 256" in msg
        # And it must not be the giant pow value.
        assert "340282366920938463463374607431768211456" not in msg


class TestKill5EDisplayIdRevisionMask:
    """Retain all flags and expose the revision number in the low three bits."""

    @pytest.mark.parametrize("raw", range(256))
    def test_version_and_flags(self, raw):
        block = _inspect_did_record(0x0A, b"\0", raw)
        record, = block.data_blocks
        assert record.version == raw & 7 and record.revision == raw


class TestKill5EHfVsdbAllmDefault:
    """parser/models.py L233 ``allm: bool = False`` ReplaceFalseWithTrue.

    Pin that HfVsdb constructed without ``allm`` defaults to False.
    """

    def test_allm_default_is_false_strict(self):
        h = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
        )
        assert h.allm is False
        assert h.allm == False  # noqa: E712 -- intentional, == not is
        assert not h.allm
        # Equality with a peer where allm=False explicitly:
        h2 = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
            allm=False,
        )
        assert h == h2
        # And inequality vs allm=True:
        h3 = HfVsdb(
            raw_payload=b"",
            version=1,
            max_tmds_character_rate_mhz=0,
            max_frl_rate=0,
            vrr_min_hz=0,
            vrr_max_hz=0,
            vrr_enabled=False,
            dsc_1p2=False,
            scdc_present=False,
            allm=True,
        )
        assert h != h3


# ===================================================================
# KILL5.E EQUIVALENT MUTATION DOCUMENTATION
#
# The following survivors are EQUIVALENT mutations — they cannot be
# distinguished by any test because the program semantics are identical
# under all reachable inputs. They are documented here rather than pinned.
#
# parser/displayid.py L94  BitOr -> BitXor on ``(t[10] | (t[11] << 8)) + 1``:
#   ``t[10]`` is a single byte (0..0xFF) and ``t[11] << 8`` has its low
#   byte forced to 0. The two operands therefore have NO overlapping
#   bits, so ``a | b`` == ``a + b`` == ``a ^ b`` for all reachable values.
#
# parser/displayid.py L216 BitOr -> Add on ``payload[0] | (payload[1] << 8)``:
#   Same non-overlapping-bits argument as L94 — OR == ADD always.
#
# parser/displayid.py L170 BitOr -> Add on ``payload[2] | (payload[3] << 8)``:
#   Same non-overlapping-bits argument — OR == ADD always.
#
# parser/displayid.py L157 / L295 BitOr -> Mul / Pow / Add on
#   ``DisplayIdProductIdentity | None`` and ``DisplayIdEotf | None``
#   return annotations:
#     The file uses ``from __future__ import annotations`` (PEP 563),
#     so all annotations are stored as strings and never evaluated at
#     runtime. The mutated operators are never actually executed.
#
# parser/base.py L158 BitOr -> Add / BitAnd on the tuple-return-type
#   annotation ``str | None`` inside ``_parse_descriptors``:
#     Same PEP-563 reasoning — parser/base.py also uses
#     ``from __future__ import annotations``.
# ===================================================================


# ===================================================================
# KILL5.A: targeted kills of parser/cta.py function-level survivors
# (non-VIC-table; module-level table tests live in test_parser_cta.py)
# ===================================================================


def _k5a_build_cta_block(*data_blocks, dtd_offset=None):
    """Build a 128-byte CTA block from (tag, payload) tuples."""
    block = bytearray(128)
    block[0] = 0x02
    block[1] = 0x03
    block[3] = 0x00
    pos = 4
    for tag, payload in data_blocks:
        length = len(payload)
        block[pos] = ((tag & 0x07) << 5) | (length & 0x1F)
        block[pos + 1:pos + 1 + length] = payload
        pos += 1 + length
    block[2] = dtd_offset if dtd_offset is not None else pos
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


def _k5a_make_hdmi_vsdb_3d(
    *,
    hdmi_video_present_bit: bool,
    _3d_present_bit: bool,
    per_vic_byte0: int = 0x00,
    per_vic_byte1: int = 0x00,
) -> bytes:
    """Minimal HDMI VSDB payload for isolating individual 3D-section bits."""
    p = bytearray()
    p.extend(_K5A_OUI_HDMI)
    p.extend([0x00, 0x00])
    p.append(0x00)
    p.append(0x00)
    p.append(0x20 if hdmi_video_present_bit else 0x00)
    p.append(0x80 if _3d_present_bit else 0x00)
    p.append(0x02)   # vic_len=0, 3d_len=2
    p.append(per_vic_byte0)
    p.append(per_vic_byte1)
    return bytes(p)


class TestParse3dFromHdmiVsdbKILL5A:
    """Pin bit-masks: 0x20 (flags), 0x80 (video_byte0), 0x0F (vic_index)."""

    def test_hdmi_video_present_bit_5_required(self):
        """L300: bit 5 of flags_byte gates 3D parsing."""
        payload = _k5a_make_hdmi_vsdb_3d(
            hdmi_video_present_bit=False,
            _3d_present_bit=True,
            per_vic_byte0=0x10,
        )
        out = _k5a_parse_3d(payload, [])
        assert out == []

    def test_hdmi_video_present_set_enables_3d(self):
        """L300 positive control: bit 5 set -> structures parsed.

        Under corrected variable-stride iteration (Wave C.2): structure_type=0
        is < 8 so each entry consumes 1 byte. The 2-byte 3D-data section
        (per_vic_byte0=0x10, per_vic_byte1=0x00) produces two per-VIC entries:
        (vic_index=1, struct=0) then (vic_index=0, struct=0). Asserting len==2
        also kills a regression of the stride fix back to always pos+=2 (which
        would yield 1 entry that wrongly absorbs 0x00 as a continuation byte).
        """
        payload = _k5a_make_hdmi_vsdb_3d(
            hdmi_video_present_bit=True,
            _3d_present_bit=True,
            per_vic_byte0=0x10,
        )
        out = _k5a_parse_3d(payload, [])
        assert len(out) == 2
        assert out[0].vic_index == 1

    def test_3d_present_bit_7_required(self):
        """L316: bit 7 of video_byte0 gates per-VIC parsing."""
        payload = _k5a_make_hdmi_vsdb_3d(
            hdmi_video_present_bit=True,
            _3d_present_bit=False,
            per_vic_byte0=0x10,
        )
        out = _k5a_parse_3d(payload, [])
        assert out == []

    def test_3d_present_bit_6_alone_does_not_enable(self):
        """L316 isolation: bit 6 of video_byte0 must NOT enable 3D parsing.

        Kills BitAnd_Div: video_byte0 (0x40) & 0x80 == 0 (correct),
        whereas 0x40 / 0x80 == 0.5 (truthy under bool()) — would wrongly
        parse a per-VIC entry.
        """
        p = bytearray(_k5a_make_hdmi_vsdb_3d(
            hdmi_video_present_bit=True,
            _3d_present_bit=False,
            per_vic_byte0=0x10,
        ))
        p[8] = 0x40  # bit 6 only
        out = _k5a_parse_3d(bytes(p), [])
        assert out == []

    def test_vic_index_15_distinguishes_and_from_mod(self):
        """L375: vic_index=15 -> 0xF & 0xF = 15; 0xF % 0xF = 0 (mutation).

        Under corrected variable-stride iteration (Wave C.2): structure_type=0
        is < 8 so the 0xF0 byte is a complete 1-byte entry and the trailing
        0x00 byte is a second 1-byte entry — total len==2. The mutation under
        test (`vic_index = (byte0 >> 4) & 0x0F` -> `% 0x0F`) is still uniquely
        killed by `out[0].vic_index == 15`, and len==2 additionally guards
        against a regression of the stride fix to always pos+=2.
        """
        payload = _k5a_make_hdmi_vsdb_3d(
            hdmi_video_present_bit=True,
            _3d_present_bit=True,
            per_vic_byte0=0xF0,
        )
        out = _k5a_parse_3d(payload, [])
        assert len(out) == 2
        assert out[0].vic_index == 15


class TestAudioDataBlockKILL5A:
    """L690: `2 <= format_code <= 8` boundary (LtE_Lt)."""

    def test_format_code_2_boundary_yields_bitrate(self):
        """format_code == 2 must take compressed branch (sets max_bitrate_kbps)."""
        sad = bytes([0x10, 0x04, 32])  # fc=2, 2ch, 48kHz, byte2=32 -> 256 kbps
        result = _k5a_parse_audio(sad)
        assert len(result) == 1
        assert result[0].format_code == 2
        assert result[0].max_bitrate_kbps == 256
        assert result[0].bit_depths == []

    def test_format_code_3_compressed_branch(self):
        """format_code == 3 also enters compressed branch (regression guard)."""
        sad = bytes([0x18, 0x04, 10])  # fc=3, byte2=10 -> 80 kbps
        result = _k5a_parse_audio(sad)
        assert result[0].format_code == 3
        assert result[0].max_bitrate_kbps == 80


class TestVideoDataBlockKILL5A:
    """L619: `vic = b & 0x7F` when b < 128 (BitAnd_Mod)."""

    def test_svd_byte_127_decodes_as_vic_127(self):
        """0x7F & 0x7F = 127 (kept); 0x7F % 0x7F = 0 (filtered out)."""
        out = _k5a_parse_vdb(bytes([0x7F]))
        assert len(out) == 1
        assert out[0].vic == 127
        assert out[0].native is False


class TestY420CapMapKILL5A:
    """L746: `indices.append(byte_idx * 8 + bit)` (Mul_Mod)."""

    def test_second_byte_bit_zero_yields_index_8(self):
        """1*8+0 = 8 (correct); 1%8+0 = 1 (mutation)."""
        out = _k5a_parse_y420(bytes([0x00, 0x01]))
        assert out.svd_indices == [8]

    def test_third_byte_bit_two_yields_index_18(self):
        """2*8+2 = 18 (correct); 2%8+2 = 4 (mutation)."""
        out = _k5a_parse_y420(bytes([0x00, 0x00, 0x04]))
        assert out.svd_indices == [18]


class TestParseCtaBlockKILL5A:
    """parse_cta_block L917 / L965 survivors."""

    def test_oui_greater_than_hf_vsdb_does_not_match_as_hf(self):
        """L917: `oui == OUI_HF_VSDB` mutated to `>=` would misclassify
        any OUI bytes that compare greater than HF-VSDB as HF-VSDB.
        """
        big_oui_payload = bytes([0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00,
                                 0x00, 0x00, 0x00])
        block = _k5a_build_cta_block((_K5A_TAG_VSDB, big_oui_payload))
        cta = _k5a_parse_cta_block(block)
        assert cta.hf_vsdb is None
        assert any(p == big_oui_payload for p in cta.other_vsdbs)

    def test_oui_exact_hf_vsdb_is_parsed_as_hf(self):
        """Positive control for L917: exact OUI match -> hf_vsdb populated."""
        hf_payload = bytes(_K5A_OUI_HF_VSDB) + bytes(7)  # 10 bytes
        block = _k5a_build_cta_block((_K5A_TAG_VSDB, hf_payload))
        cta = _k5a_parse_cta_block(block)
        assert cta.hf_vsdb is not None

    def test_dtd_loop_upper_bound_includes_offset_109(self):
        """L965: `while dtd_pos + 18 <= 127` — with dtd_offset=109 the
        first DTD spans bytes 109..126 inclusive. Original condition
        admits it (109+18=127 <= 127). Mutated to `< 127` it does not
        (127 < 127 is False), the loop exits immediately and no DTD
        parse is attempted, no DTD-related warning is recorded.
        """
        block = bytearray(128)
        block[0] = 0x02
        block[1] = 0x03
        block[2] = 109
        block[3] = 0x00
        block[109] = 0x10   # non-zero pixel clock byte 0
        block[110] = 0x20   # non-zero pixel clock byte 1
        block[127] = compute_checksum(bytes(block))
        cta = _k5a_parse_cta_block(bytes(block))
        attempted = (
            len(cta.detailed_timings) >= 1
            or any("DTD at offset 109" in w for w in cta.parse_warnings)
        )
        assert attempted

    def test_dtd_loop_rejects_offset_110_kill_number_18_decrement(self):
        """L965 KILL6.A: `while dtd_pos + 18 <= 127` — NumberReplacer on
        the literal ``18`` mutating to ``17`` (or any value <= 17). With
        ``dtd_offset = 110`` the original condition rejects (110+18=128
        > 127), so no DTD parse is attempted and ``detailed_timings``
        stays empty. The ``+ 17`` mutant admits the iteration (110+17=
        127 <= 127), slicing block[110:128] (still 18 bytes because the
        slice literal is a separate token) and calling
        ``_parse_detailed_timing`` on bytes that include the checksum.
        That call either succeeds (producing a spurious timing) or
        raises and appends a warning. Either outcome is observably
        different from the original (zero timings AND zero DTD
        warnings).
        """
        block = bytearray(128)
        block[0] = 0x02
        block[1] = 0x03
        block[2] = 110           # place DTD area at byte 110
        block[3] = 0x00
        # Populate bytes 110..127 so a parse attempt produces SOMETHING
        # (non-zero pixel-clock bytes so the break-on-zero clause does
        # not short-circuit the mutant). Using 0x55 in every byte avoids
        # both the all-zero check and the all-zero pixel clock.
        for i in range(110, 127):
            block[i] = 0x55
        block[127] = compute_checksum(bytes(block))
        # Nonzero partial descriptors cannot consume the checksum byte.
        with pytest.raises(ValueError, match="incomplete descriptor at offset 110"):
            _k5a_parse_cta_block(bytes(block))
        block[110:127] = bytes(17)
        block[127] = compute_checksum(bytes(block))
        assert _k5a_parse_cta_block(bytes(block)).detailed_timings == []


# ===================================================================
# KILL5.A equivalent-mutation survivors (no test possible — documented)
# ===================================================================
#
# parser/cta.py L240 BitOr_FloorDiv on `VicResolution | None`:
#   Return-type annotation. With `from __future__ import annotations`
#   the annotation is a string and the operator is never evaluated.
#
# parser/cta.py L540 BitOr_RShift on `int | None` inside _decode_latency:
#   Same PEP-563 annotation reasoning — never evaluated.
#
# parser/cta.py L412 BitAnd_FloorDiv on `payload[5] & 0x80`:
#   For a byte 0..255, `b & 0x80` is 0 when b < 128 else 0x80, and
#   `b // 0x80` is 0 when b < 128 else 1. bool() of each is identical,
#   so the scdc_present value is unchanged — semantically equivalent.
#
# parser/cta.py L434 BitOr_Add on `(vrr_max_high << 8) | payload[9]`:
#   vrr_max_high is 2 bits, shifted left 8 -> bits 8..9 only.
#   payload[9] is bits 0..7. The two operands have disjoint bit
#   positions, so `|` and `+` agree for every reachable input.
#
# parser/cta.py L933 Eq_Is on `tag == TAG_SPEAKER`:
#   `tag` derives from `(header_byte >> 5) & 0x07` so it is in 0..7;
#   TAG_SPEAKER == 4. CPython caches small ints (-5..256) so any int
#   computed in 0..7 is identical-by-`is` with TAG_SPEAKER. The
#   mutation `is` vs `==` yields the same truth table for this domain.
#
# parser/cta.py L938 Eq_Is on `ext_tag == EXT_TAG_VIDEO_CAPABILITY`:
#   ext_tag is a single byte (0..255); EXT_TAG_VIDEO_CAPABILITY == 0.
#   Same small-int caching argument — `is` and `==` agree across the
#   reachable input domain.
# ===================================================================


# ===================================================================
# KILL6.A: rigorous equivalent-mutation documentation for the final
# parser/* survivors that escaped KILL5.A/E. Each entry shows the
# concrete evidence (PEP citation, operand bit-range analysis, byte
# domain) that the mutation cannot change observable behavior.
# ===================================================================
#
# parser/base.py L158 BitOr -> Add on the tuple return annotation
#   ``list[DetailedTiming], str | None, str | None, ...``:
#     parser/base.py declares ``from __future__ import annotations`` at
#     the top, so under PEP 563 the entire return annotation is stored
#     as a *string* in ``__annotations__`` and the ``|`` operator is
#     never executed at import or call time. The mutated bytecode is
#     unreachable from any code path exercised by tests OR runtime.
#
# parser/cta.py L240 BitOr -> FloorDiv on ``VicResolution | None``
#   (return annotation of ``resolve_vic``):
#     parser/cta.py also declares ``from __future__ import annotations``
#     — same PEP 563 reasoning. The mutated operator is never evaluated.
#
# parser/cta.py L540 BitOr -> RShift on ``int | None`` (return
#   annotation of the nested ``_decode_latency`` function):
#     Annotations inside nested function definitions are still subject
#     to ``from __future__ import annotations``. The annotation is a
#     string; the operator is never executed.
#
# parser/cta.py L316 BitAnd -> Div on ``bool(video_byte0 & 0x80)``:
#     ``video_byte0`` is sourced from ``payload[video_offset]`` where
#     ``payload`` is a ``bytes`` slice, so the value is necessarily an
#     integer in 0..255. For every such ``b``:
#       b & 0x80 = 0 when b < 128   else 128 (== 0x80)
#       b // 0x80 = 0 when b < 128  else 1
#     bool(0) is False, bool(128) and bool(1) are both True. The two
#     expressions therefore agree on bool() across the entire reachable
#     input domain, so ``_3d_present`` (the only consumer) is unchanged.
#
# parser/cta.py L412 BitAnd -> FloorDiv on ``bool(payload[5] & 0x80)``:
#     Identical reasoning to L316. ``payload[5]`` is a single byte from
#     a ``bytes`` payload (range 0..255). For b in 0..127 both ``b &
#     0x80`` and ``b // 0x80`` are 0; for b in 128..255 they are 128 and
#     1 respectively. bool() collapses each pair to the same value, so
#     ``scdc_present`` is bitwise-identical to the original.
#
# parser/displayid.py L295 BitOr -> Mul / Pow on ``DisplayIdEotf |
#   None`` (return annotation of ``_parse_eotf``) [2 mutations]:
#     parser/displayid.py declares ``from __future__ import annotations``
#     — PEP 563 stringifies the annotation; ``|`` is never evaluated.
#
# parser/displayid.py L157 BitOr -> Pow on ``DisplayIdProductIdentity |
#   None`` (return annotation of ``_parse_product_identity``):
#     Same PEP 563 reasoning.
#
# parser/displayid.py L94 BitOr -> BitXor on ``(t[10] | (t[11] << 8))``:
#     ``t[10]`` is a single byte (0..0xFF) occupying bit positions 0..7.
#     ``t[11] << 8`` is a single byte shifted up 8 places — its low
#     8 bits are forced to 0, occupying bit positions 8..15. The two
#     operands have NO overlapping bits. For any pair of integers with
#     disjoint bit sets, ``a | b`` and ``a ^ b`` produce IDENTICAL
#     results (XOR and OR differ only on overlapping 1-bits). The
#     mutation therefore cannot change ``h_sync_width`` for any input.
#
# parser/displayid.py L216 BitOr -> Add on ``payload[0] | (payload[1]
#   << 8)``:
#     Same non-overlapping-bits argument as L94, but for the
#     ``|`` -> ``+`` substitution: ``a + b == a | b`` whenever ``a & b
#     == 0`` (carries never propagate). ``payload[0]`` (bits 0..7) and
#     ``payload[1] << 8`` (bits 8..15) are disjoint, so OR == ADD for
#     all reachable inputs.
#
# parser/displayid.py L170 BitOr -> Add on ``payload[2] | (payload[3]
#   << 8)``:
#     Identical disjoint-bit reasoning to L216 (just at a different
#     offset in the same parsing function). OR == ADD always.
# ===================================================================
