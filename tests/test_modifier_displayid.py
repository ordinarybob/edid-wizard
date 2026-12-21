"""Tests for DisplayID modifier functions."""

import pytest

from edid_wizard.modifier import set_displayid_product_identity, set_displayid_timing
from edid_wizard.parser import compute_checksum, parse_edid, validate_checksum

# ---------------------------------------------------------------------------
# Helpers for building synthetic DisplayID EDIDs
# ---------------------------------------------------------------------------

def _build_displayid_data_block(tag, revision, payload):
    """Build a DisplayID data block with 3-byte header + payload."""
    return bytes([tag, revision, len(payload)]) + payload


def _build_type1_timing(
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
    """Build a 20-byte Type I timing descriptor."""
    t = bytearray(20)
    pclk_10khz = pixel_clock_khz // 10 - 1
    t[0] = pclk_10khz & 0xFF
    t[1] = (pclk_10khz >> 8) & 0xFF
    t[2] = (pclk_10khz >> 16) & 0xFF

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


def _build_displayid_block(version=0x12, data_blocks=None, product_type=0x05):
    """Build a synthetic 128-byte DisplayID extension block with proper checksums."""
    if data_blocks is None:
        data_blocks = []

    block = bytearray(128)
    block[0] = 0x70
    block[1] = version
    block[3] = product_type
    block[4] = 0

    pos = 5
    for db in data_blocks:
        block[pos:pos + len(db)] = db
        pos += len(db)

    payload_length = pos - 5
    block[2] = payload_length

    checksum_pos = 5 + payload_length
    partial_sum = sum(block[1:checksum_pos]) & 0xFF
    block[checksum_pos] = (256 - partial_sum) & 0xFF

    block[127] = compute_checksum(bytes(block))
    return bytes(block)


def _build_edid_with_displayid(displayid_block):
    """Build a minimal 256-byte EDID: base block + DisplayID extension."""
    base = bytearray(128)
    base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    base[8] = 0x22  # manufacturer
    base[9] = 0x0D
    base[18] = 1  # EDID version
    base[19] = 3  # EDID revision
    base[126] = 1  # 1 extension block
    base[127] = compute_checksum(bytes(base))
    return parse_edid(bytes(base) + displayid_block)


def _build_product_identity_payload(
    manufacturer="SAM",
    product_code=0x1234,
    serial_number=0x12345678,
    model_year=2024,
    model_string="Monitor",
    total_len=20,
):
    """Literal wire fixture, independent of the implementation's codecs."""
    name = model_string.encode("utf-8")
    body = (
        manufacturer.encode("ascii") + product_code.to_bytes(2, "little")
        + serial_number.to_bytes(4, "little") + bytes([0xFF, model_year - 2000, len(name)]) + name
    )
    return body.ljust(total_len, b"\x00")


def _make_edid_with_product_identity(**kwargs):
    """Create EDID with a DisplayID product identity block."""
    pi_payload = _build_product_identity_payload(**kwargs)
    db = _build_displayid_data_block(0x00, 0x00, pi_payload)
    did_block = _build_displayid_block(data_blocks=[db])
    return _build_edid_with_displayid(did_block)


def _make_edid_with_timing(**timing_kwargs):
    """Create EDID with a DisplayID Type I timing block."""
    timing_bytes = _build_type1_timing(**timing_kwargs)
    db = _build_displayid_data_block(0x03, 0x00, timing_bytes)
    did_block = _build_displayid_block(data_blocks=[db])
    return _build_edid_with_displayid(did_block)


# ---------------------------------------------------------------------------
# Product Identity Tests
# ---------------------------------------------------------------------------

class TestSetDisplayIdProductIdentity:
    def test_set_manufacturer(self):
        """Change manufacturer PNP ID."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, manufacturer="DEL")
        assert result.displayid.product_identity.manufacturer == "DEL"
        # Other fields preserved
        assert result.displayid.product_identity.product_code == 0x1234
        assert result.displayid.product_identity.serial_number == 0x12345678
        assert result.displayid.product_identity.model_year == 2024
        assert result.displayid.product_identity.model_string == "Monitor"

    def test_set_product_code(self):
        """Change product code."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, product_code=0xABCD)
        assert result.displayid.product_identity.product_code == 0xABCD
        assert result.displayid.product_identity.manufacturer == "SAM"

    def test_set_serial_number(self):
        """Change serial number."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, serial_number=0xDEADBEEF)
        assert result.displayid.product_identity.serial_number == 0xDEADBEEF

    def test_set_model_year(self):
        """Change model year."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, model_year=2026)
        assert result.displayid.product_identity.model_year == 2026

    def test_set_model_string(self):
        """Change a length-delimited model string to a shorter value."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, model_string="TV")
        assert result.displayid.product_identity.model_string == "TV"

    def test_set_multiple_fields(self):
        """Change multiple fields at once."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(
            edid,
            manufacturer="LGD",
            product_code=999,
            model_string="OLED",
        )
        pi = result.displayid.product_identity
        assert pi.manufacturer == "LGD"
        assert pi.product_code == 999
        assert pi.model_string == "OLED"
        # Preserved
        assert pi.serial_number == 0x12345678
        assert pi.model_year == 2024

    def test_none_preserves_all(self):
        """Passing all None preserves all existing values."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid)
        pi = result.displayid.product_identity
        assert pi.manufacturer == "SAM"
        assert pi.product_code == 0x1234
        assert pi.serial_number == 0x12345678
        assert pi.model_year == 2024
        assert pi.model_string == "Monitor"

    def test_checksums_valid_after_modify(self):
        """Both DisplayID section and EDID extension checksums are valid after modify."""
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, manufacturer="DEL")
        did_raw = result.displayid.raw
        # EDID extension checksum
        assert validate_checksum(did_raw)
        # DisplayID section checksum
        length = did_raw[2]
        checksum_end = 5 + length + 1
        section_sum = sum(did_raw[1:checksum_end]) & 0xFF
        assert section_sum == 0

    def test_no_displayid_block_raises(self):
        """Raises ValueError when EDID has no DisplayID extension."""
        base = bytearray(128)
        base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
        base[18] = 1
        base[19] = 3
        base[126] = 0
        base[127] = compute_checksum(bytes(base))
        edid = parse_edid(bytes(base))
        with pytest.raises(ValueError, match="No DisplayID"):
            set_displayid_product_identity(edid, manufacturer="AAA")

    def test_no_product_identity_block_raises(self):
        """Raises ValueError when DisplayID has no product identity data block."""
        # Build DisplayID with only a timing block, no product identity
        timing_bytes = _build_type1_timing()
        db = _build_displayid_data_block(0x03, 0x00, timing_bytes)
        did_block = _build_displayid_block(data_blocks=[db])
        edid = _build_edid_with_displayid(did_block)
        with pytest.raises(ValueError, match="No Product Identification"):
            set_displayid_product_identity(edid, manufacturer="AAA")

    def test_model_string_too_long_raises(self):
        """Raises ValueError when model string exceeds available space."""
        edid = _make_edid_with_product_identity(total_len=14, model_string="AB")
        with pytest.raises(ValueError, match="model_string too long"):
            set_displayid_product_identity(edid, model_string="A" * 107)

    def test_invalid_manufacturer_raises(self):
        """Raises ValueError for invalid manufacturer ID."""
        edid = _make_edid_with_product_identity()
        with pytest.raises(ValueError, match="3 uppercase"):
            set_displayid_product_identity(edid, manufacturer="ab")


# ---------------------------------------------------------------------------
# Timing Tests
# ---------------------------------------------------------------------------

class TestSetDisplayIdTiming:
    def test_set_pixel_clock(self):
        """Change pixel clock."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, pixel_clock_khz=297000)
        assert result.displayid.timings[0].pixel_clock_khz == 297000

    def test_set_h_active(self):
        """Change horizontal active pixels."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_active=3840)
        assert result.displayid.timings[0].h_active == 3840
        # Other fields preserved
        assert result.displayid.timings[0].v_active == 1080

    def test_set_v_active(self):
        """Change vertical active lines."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, v_active=2160)
        assert result.displayid.timings[0].v_active == 2160
        assert result.displayid.timings[0].h_active == 1920

    def test_set_sync_polarity(self):
        """Change sync polarities."""
        edid = _make_edid_with_timing(h_sync_positive=True, v_sync_positive=True)
        result = set_displayid_timing(edid, 0, h_sync_positive=False, v_sync_positive=False)
        assert result.displayid.timings[0].h_sync_positive is False
        assert result.displayid.timings[0].v_sync_positive is False

    def test_set_interlaced(self):
        """Change interlaced flag."""
        edid = _make_edid_with_timing(interlaced=False)
        result = set_displayid_timing(edid, 0, interlaced=True)
        assert result.displayid.timings[0].interlaced is True

    def test_set_blanking_and_porch(self):
        """Change blanking and porch values."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(
            edid, 0,
            h_blank=500,
            h_front_porch=100,
            h_sync_width=50,
            v_blank=100,
            v_front_porch=10,
            v_sync_width=8,
        )
        t = result.displayid.timings[0]
        assert t.h_blank == 500
        assert t.h_front_porch == 100
        assert t.h_sync_width == 50
        assert t.v_blank == 100
        assert t.v_front_porch == 10
        assert t.v_sync_width == 8

    def test_none_preserves_all(self):
        """Passing all None preserves all values."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0)
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 148500
        assert t.h_active == 1920
        assert t.v_active == 1080
        assert t.h_blank == 280
        assert t.h_front_porch == 88
        assert t.h_sync_width == 44
        assert t.h_sync_positive is True
        assert t.v_blank == 45
        assert t.v_front_porch == 4
        assert t.v_sync_width == 5
        assert t.v_sync_positive is True
        assert t.interlaced is False

    def test_checksums_valid_after_modify(self):
        """Both checksums valid after timing modification."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, pixel_clock_khz=297000)
        did_raw = result.displayid.raw
        assert validate_checksum(did_raw)
        length = did_raw[2]
        checksum_end = 5 + length + 1
        section_sum = sum(did_raw[1:checksum_end]) & 0xFF
        assert section_sum == 0

    def test_index_out_of_range_raises(self):
        """Raises ValueError when index is out of range."""
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match="out of range"):
            set_displayid_timing(edid, 1)  # only index 0 exists

    def test_negative_index_raises(self):
        """Raises ValueError for negative index."""
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match="out of range"):
            set_displayid_timing(edid, -1)

    def test_no_timing_block_raises(self):
        """Raises ValueError when DisplayID has no timing data block."""
        pi_payload = _build_product_identity_payload()
        db = _build_displayid_data_block(0x00, 0x00, pi_payload)
        did_block = _build_displayid_block(data_blocks=[db])
        edid = _build_edid_with_displayid(did_block)
        with pytest.raises(ValueError, match="No timing data block"):
            set_displayid_timing(edid, 0, pixel_clock_khz=100000)

    def test_multiple_timings_modify_second(self):
        """Modify the second timing in a block with two timings."""
        t1 = _build_type1_timing(pixel_clock_khz=148500, h_active=1920, v_active=1080)
        t2 = _build_type1_timing(pixel_clock_khz=297000, h_active=3840, v_active=2160)
        db = _build_displayid_data_block(0x03, 0x00, t1 + t2)
        did_block = _build_displayid_block(data_blocks=[db])
        edid = _build_edid_with_displayid(did_block)

        result = set_displayid_timing(edid, 1, h_active=2560, v_active=1440)
        # First timing unchanged
        assert result.displayid.timings[0].h_active == 1920
        assert result.displayid.timings[0].v_active == 1080
        # Second timing modified
        assert result.displayid.timings[1].h_active == 2560
        assert result.displayid.timings[1].v_active == 1440
        assert result.displayid.timings[1].pixel_clock_khz == 297000  # preserved

    def test_preferred_flag_preserved(self):
        """Preferred flag is preserved when modifying other fields."""
        edid = _make_edid_with_timing(preferred=True)
        result = set_displayid_timing(edid, 0, h_active=2560)
        assert result.displayid.timings[0].preferred is True


# ---------------------------------------------------------------------------
# Round-Trip Tests (mutation-killing)
# ---------------------------------------------------------------------------

class TestDisplayIdTimingRoundTrip:
    """Round-trip tests that encode via set_displayid_timing then reparse,
    verifying EXACT numeric values to kill NumberReplacer and bit-op mutations."""

    def test_pixel_clock_round_trip(self):
        """Set a specific pixel clock, reparse, verify exact value."""
        edid = _make_edid_with_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=533210)
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 533210
        # Verify other fields preserved
        assert t.h_active == 1920
        assert t.v_active == 1080

    def test_pixel_clock_low_value_round_trip(self):
        """Pixel clock near minimum to test 3-byte LE encoding low byte."""
        edid = _make_edid_with_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=250)
        assert result.displayid.timings[0].pixel_clock_khz == 250

    def test_pixel_clock_large_value_round_trip(self):
        """Large pixel clock to exercise all 3 bytes of encoding."""
        edid = _make_edid_with_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=1000000)
        assert result.displayid.timings[0].pixel_clock_khz == 1000000

    def test_h_active_round_trip(self):
        """Set h_active, reparse, verify exact value."""
        edid = _make_edid_with_timing(h_active=1920)
        result = set_displayid_timing(edid, 0, h_active=2560)
        t = result.displayid.timings[0]
        assert t.h_active == 2560
        assert t.pixel_clock_khz == 148500

    def test_h_active_small_round_trip(self):
        """Small h_active to test low-byte-only encoding (value-1 fits in 8 bits)."""
        edid = _make_edid_with_timing(h_active=1920)
        result = set_displayid_timing(edid, 0, h_active=200)
        assert result.displayid.timings[0].h_active == 200

    def test_h_active_large_round_trip(self):
        """Large h_active to exercise both bytes of the 2-byte LE encoding."""
        edid = _make_edid_with_timing(h_active=1920)
        result = set_displayid_timing(edid, 0, h_active=7680)
        assert result.displayid.timings[0].h_active == 7680

    def test_v_active_round_trip(self):
        """Set v_active, reparse, verify exact value."""
        edid = _make_edid_with_timing(v_active=1080)
        result = set_displayid_timing(edid, 0, v_active=1440)
        t = result.displayid.timings[0]
        assert t.v_active == 1440
        assert t.h_active == 1920

    def test_v_active_small_round_trip(self):
        """Small v_active to test single-byte encoding."""
        edid = _make_edid_with_timing(v_active=1080)
        result = set_displayid_timing(edid, 0, v_active=100)
        assert result.displayid.timings[0].v_active == 100

    def test_v_active_large_round_trip(self):
        """Large v_active to test two-byte encoding."""
        edid = _make_edid_with_timing(v_active=1080)
        result = set_displayid_timing(edid, 0, v_active=4320)
        assert result.displayid.timings[0].v_active == 4320

    def test_h_blank_round_trip(self):
        """Set h_blank, verify exact value."""
        edid = _make_edid_with_timing(h_blank=280)
        result = set_displayid_timing(edid, 0, h_blank=560)
        t = result.displayid.timings[0]
        assert t.h_blank == 560
        assert t.h_active == 1920

    def test_h_blank_small_round_trip(self):
        """Small h_blank value."""
        edid = _make_edid_with_timing(h_blank=280, h_front_porch=2, h_sync_width=4)
        result = set_displayid_timing(edid, 0, h_blank=10)
        assert result.displayid.timings[0].h_blank == 10

    def test_v_blank_round_trip(self):
        """Set v_blank, verify exact value."""
        edid = _make_edid_with_timing(v_blank=45)
        result = set_displayid_timing(edid, 0, v_blank=90)
        t = result.displayid.timings[0]
        assert t.v_blank == 90
        assert t.v_active == 1080

    def test_v_blank_small_round_trip(self):
        """Small v_blank value."""
        edid = _make_edid_with_timing(v_blank=45, v_front_porch=1, v_sync_width=1)
        result = set_displayid_timing(edid, 0, v_blank=3)
        assert result.displayid.timings[0].v_blank == 3

    def test_h_front_porch_round_trip(self):
        """Set h_front_porch, verify exact value."""
        edid = _make_edid_with_timing(h_front_porch=88)
        result = set_displayid_timing(edid, 0, h_front_porch=176)
        assert result.displayid.timings[0].h_front_porch == 176

    def test_h_sync_width_round_trip(self):
        """Set h_sync_width, verify exact value."""
        edid = _make_edid_with_timing(h_sync_width=44)
        result = set_displayid_timing(edid, 0, h_sync_width=88)
        assert result.displayid.timings[0].h_sync_width == 88

    def test_v_front_porch_round_trip(self):
        """Set v_front_porch, verify exact value."""
        edid = _make_edid_with_timing(v_front_porch=4)
        result = set_displayid_timing(edid, 0, v_front_porch=8)
        assert result.displayid.timings[0].v_front_porch == 8

    def test_v_sync_width_round_trip(self):
        """Set v_sync_width, verify exact value."""
        edid = _make_edid_with_timing(v_sync_width=5)
        result = set_displayid_timing(edid, 0, v_sync_width=10)
        assert result.displayid.timings[0].v_sync_width == 10

    def test_sync_polarity_round_trip_positive(self):
        """Set both syncs positive, verify exact values."""
        edid = _make_edid_with_timing(h_sync_positive=False, v_sync_positive=False)
        result = set_displayid_timing(edid, 0, h_sync_positive=True, v_sync_positive=True)
        t = result.displayid.timings[0]
        assert t.h_sync_positive is True
        assert t.v_sync_positive is True

    def test_sync_polarity_round_trip_negative(self):
        """Set both syncs negative, verify exact values."""
        edid = _make_edid_with_timing(h_sync_positive=True, v_sync_positive=True)
        result = set_displayid_timing(edid, 0, h_sync_positive=False, v_sync_positive=False)
        t = result.displayid.timings[0]
        assert t.h_sync_positive is False
        assert t.v_sync_positive is False

    def test_sync_polarity_round_trip_mixed(self):
        """Set h positive, v negative -- verify independence of the two polarity bits."""
        edid = _make_edid_with_timing(h_sync_positive=False, v_sync_positive=True)
        result = set_displayid_timing(edid, 0, h_sync_positive=True, v_sync_positive=False)
        t = result.displayid.timings[0]
        assert t.h_sync_positive is True
        assert t.v_sync_positive is False

    def test_sync_polarity_round_trip_mixed_reversed(self):
        """Set h negative, v positive -- the other mixed case."""
        edid = _make_edid_with_timing(h_sync_positive=True, v_sync_positive=False)
        result = set_displayid_timing(edid, 0, h_sync_positive=False, v_sync_positive=True)
        t = result.displayid.timings[0]
        assert t.h_sync_positive is False
        assert t.v_sync_positive is True

    def test_interlaced_round_trip_true(self):
        """Set interlaced=True, verify."""
        edid = _make_edid_with_timing(interlaced=False)
        result = set_displayid_timing(edid, 0, interlaced=True)
        assert result.displayid.timings[0].interlaced is True

    def test_interlaced_round_trip_false(self):
        """Set interlaced=False from True, verify."""
        edid = _make_edid_with_timing(interlaced=True)
        result = set_displayid_timing(edid, 0, interlaced=False)
        assert result.displayid.timings[0].interlaced is False

    def test_all_params_round_trip(self):
        """Set ALL timing parameters simultaneously and verify each one."""
        edid = _make_edid_with_timing(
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
        )
        result = set_displayid_timing(
            edid, 0,
            pixel_clock_khz=297000,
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
        )
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 297000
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

    def test_all_params_round_trip_opposite(self):
        """Set ALL parameters to the opposite direction of the previous test."""
        edid = _make_edid_with_timing(
            pixel_clock_khz=297000,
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
        )
        result = set_displayid_timing(
            edid, 0,
            pixel_clock_khz=74250,
            h_active=1280,
            h_blank=370,
            h_front_porch=110,
            h_sync_width=40,
            h_sync_positive=True,
            v_active=720,
            v_blank=30,
            v_front_porch=5,
            v_sync_width=5,
            v_sync_positive=True,
            interlaced=False,
        )
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 74250
        assert t.h_active == 1280
        assert t.h_blank == 370
        assert t.h_front_porch == 110
        assert t.h_sync_width == 40
        assert t.h_sync_positive is True
        assert t.v_active == 720
        assert t.v_blank == 30
        assert t.v_front_porch == 5
        assert t.v_sync_width == 5
        assert t.v_sync_positive is True
        assert t.interlaced is False

    def test_boundary_values_round_trip(self):
        """Test with value=1 for fields that use +1/-1 encoding (boundary case)."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(
            edid, 0,
            pixel_clock_khz=10,
            h_active=1,
            h_blank=2,
            h_front_porch=1,
            h_sync_width=1,
            v_active=1,
            v_blank=2,
            v_front_porch=1,
            v_sync_width=1,
        )
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 10
        assert t.h_active == 1
        assert t.h_blank == 2
        assert t.h_front_porch == 1
        assert t.h_sync_width == 1
        assert t.v_active == 1
        assert t.v_blank == 2
        assert t.v_front_porch == 1
        assert t.v_sync_width == 1

    def test_value_256_round_trip(self):
        """Value 256 straddles byte boundary (256-1=255=0xFF fits in 1 byte)."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(
            edid, 0,
            h_active=256,
            h_blank=256,
            v_active=256,
            v_blank=256,
        )
        t = result.displayid.timings[0]
        assert t.h_active == 256
        assert t.h_blank == 256
        assert t.v_active == 256
        assert t.v_blank == 256

    def test_value_257_round_trip(self):
        """Value 257: 257-1=256=0x100, needs 2 bytes -- kills shifts/masks mutations."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(
            edid, 0,
            h_active=257,
            h_blank=257,
            v_active=257,
            v_blank=257,
        )
        t = result.displayid.timings[0]
        assert t.h_active == 257
        assert t.h_blank == 257
        assert t.v_active == 257
        assert t.v_blank == 257

    def test_pixel_clock_byte_boundary(self):
        """Pixel clock that crosses byte boundaries in 3-byte LE encoding.
        Value 65540 kHz: pclk_10khz = 65540//10 - 1 = 6553 = 0x1999,
        needs bytes [0x99, 0x19, 0x00]."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, pixel_clock_khz=65540)
        assert result.displayid.timings[0].pixel_clock_khz == 65540

    def test_h_front_porch_with_polarity_bit(self):
        """h_front_porch shares word with h_sync_positive (bit 15).
        Verify both are independent after encoding."""
        edid = _make_edid_with_timing(h_blank=400, h_front_porch=300, h_sync_positive=True)
        result = set_displayid_timing(edid, 0, h_front_porch=300, h_sync_positive=True)
        t = result.displayid.timings[0]
        assert t.h_front_porch == 300
        assert t.h_sync_positive is True

        # Now flip polarity only
        result2 = set_displayid_timing(edid, 0, h_front_porch=300, h_sync_positive=False)
        t2 = result2.displayid.timings[0]
        assert t2.h_front_porch == 300
        assert t2.h_sync_positive is False

    def test_v_front_porch_with_polarity_bit(self):
        """v_front_porch shares word with v_sync_positive (bit 15).
        Verify both are independent after encoding."""
        edid = _make_edid_with_timing(v_front_porch=20, v_sync_positive=True)
        result = set_displayid_timing(edid, 0, v_front_porch=20, v_sync_positive=True)
        t = result.displayid.timings[0]
        assert t.v_front_porch == 20
        assert t.v_sync_positive is True

        result2 = set_displayid_timing(edid, 0, v_front_porch=20, v_sync_positive=False)
        t2 = result2.displayid.timings[0]
        assert t2.v_front_porch == 20
        assert t2.v_sync_positive is False


# ---------------------------------------------------------------------------
# Byte-level mutation kill tests
# ---------------------------------------------------------------------------
# The DisplayID extension lives at bytes [128..256) of the EDID. The Product
# Identity / Type I Timing data blocks live with payload at block-relative
# offset 8 (block_header_offset=5, plus 3-byte data-block header).
# Absolute payload start in raw EDID = 128 + 8 = 136.
DID_BASE = 128  # start of DisplayID extension in raw EDID
PAYLOAD_REL = 8  # within DisplayID block: 5 (block header) + 3 (DB header)
PAYLOAD_ABS = DID_BASE + PAYLOAD_REL  # 136


class TestSetDisplayIDTimingByteLevel:
    """Byte-exact assertions on the 20-byte Type I timing descriptor.

    These tests pin every byte of the encoded timing descriptor so that
    NumberReplacer mutations on offsets/constants, AddNot mutations on
    flag bits, and BitOr/BitAnd mutations on shifts/masks are killed.
    """

    def _raw_timing(self, edid):
        return edid.displayid.raw[PAYLOAD_REL:PAYLOAD_REL + 20]

    # --- pixel clock (bytes 0,1,2) ---
    def test_pixel_clock_byte0_low(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 14850 // ... actually pixel_clock_khz=148500 -> 14849 -> 0x3A01
        result = set_displayid_timing(edid, 0, pixel_clock_khz=148500)
        # pclk_10khz = 148500//10 - 1 = 14849 = 0x3A01
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x01
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x3A
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x00

    def test_pixel_clock_byte0_distinct(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 297000//10 - 1 = 29699 = 0x7403
        result = set_displayid_timing(edid, 0, pixel_clock_khz=297000)
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x03
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x74
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x00

    def test_pixel_clock_uses_byte2(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 1000000//10 - 1 = 99999 = 0x01869F
        result = set_displayid_timing(edid, 0, pixel_clock_khz=1000000)
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x9F
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x86
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x01

    def test_pixel_clock_minimum_10khz(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 10//10 - 1 = 0
        result = set_displayid_timing(edid, 0, pixel_clock_khz=10)
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x00

    def test_pixel_clock_byte_boundary_256(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 2570//10 - 1 = 256 = 0x0100
        result = set_displayid_timing(edid, 0, pixel_clock_khz=2570)
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x01
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x00

    def test_pixel_clock_byte2_boundary(self):
        edid = _make_edid_with_timing()
        # pclk_10khz = 655370//10 - 1 = 65536 = 0x010000
        result = set_displayid_timing(edid, 0, pixel_clock_khz=655370)
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x01

    # --- flags byte (byte 3) ---
    def test_flags_interlaced_clear(self):
        edid = _make_edid_with_timing(interlaced=True, preferred=True)
        result = set_displayid_timing(edid, 0, interlaced=False)
        # preferred (0x80) should be preserved; interlaced (0x10) cleared
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x10 == 0
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x80 == 0x80

    def test_flags_interlaced_set(self):
        edid = _make_edid_with_timing(interlaced=False, preferred=True)
        result = set_displayid_timing(edid, 0, interlaced=True)
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x10 == 0x10
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x80 == 0x80

    def test_flags_preferred_preserved_when_modifying_other(self):
        edid = _make_edid_with_timing(interlaced=False, preferred=True)
        result = set_displayid_timing(edid, 0, h_active=2560)
        # bit 7 (preferred) must be preserved exactly
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x80 == 0x80

    def test_flags_preferred_zero_preserved(self):
        edid = _make_edid_with_timing(interlaced=False, preferred=False)
        result = set_displayid_timing(edid, 0, h_active=2560)
        assert result.displayid.raw[PAYLOAD_REL + 3] & 0x80 == 0

    def test_flags_only_interlaced_bit_changes(self):
        # If we set interlaced=True from False, no other bit should flip
        edid = _make_edid_with_timing(interlaced=False, preferred=True)
        before = edid.displayid.raw[PAYLOAD_REL + 3]
        result = set_displayid_timing(edid, 0, interlaced=True)
        after = result.displayid.raw[PAYLOAD_REL + 3]
        # XOR must be exactly 0x10
        assert (before ^ after) == 0x10

    # --- h_active (bytes 4, 5) ---
    def test_h_active_byte4(self):
        edid = _make_edid_with_timing()
        # h_active=1920 -> ha=1919=0x77F
        result = set_displayid_timing(edid, 0, h_active=1920)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0x7F
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x07

    def test_h_active_byte4_distinct(self):
        edid = _make_edid_with_timing()
        # h_active=3840 -> ha=3839=0xEFF
        result = set_displayid_timing(edid, 0, h_active=3840)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0xFF
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x0E

    def test_h_active_low_byte_only(self):
        edid = _make_edid_with_timing()
        # h_active=256 -> 255 = 0xFF
        result = set_displayid_timing(edid, 0, h_active=256)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0xFF
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x00

    def test_h_active_crosses_byte(self):
        edid = _make_edid_with_timing()
        # h_active=257 -> 256 = 0x100
        result = set_displayid_timing(edid, 0, h_active=257)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x01

    # --- h_blank (bytes 6, 7) ---
    def test_h_blank_byte6(self):
        edid = _make_edid_with_timing()
        # h_blank=280 -> 279 = 0x117
        result = set_displayid_timing(edid, 0, h_blank=280)
        assert result.displayid.raw[PAYLOAD_REL + 6] == 0x17
        assert result.displayid.raw[PAYLOAD_REL + 7] == 0x01

    def test_h_blank_byte6_distinct(self):
        edid = _make_edid_with_timing()
        # h_blank=560 -> 559 = 0x22F
        result = set_displayid_timing(edid, 0, h_blank=560)
        assert result.displayid.raw[PAYLOAD_REL + 6] == 0x2F
        assert result.displayid.raw[PAYLOAD_REL + 7] == 0x02

    def test_h_blank_crosses_byte(self):
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_blank=257)
        assert result.displayid.raw[PAYLOAD_REL + 6] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 7] == 0x01

    # --- h_front_porch with polarity bit (bytes 8, 9) ---
    def test_h_fp_polarity_positive(self):
        edid = _make_edid_with_timing()
        # h_front_porch=88 + positive -> 87 | 0x8000 = 0x8057
        result = set_displayid_timing(edid, 0, h_front_porch=88, h_sync_positive=True)
        assert result.displayid.raw[PAYLOAD_REL + 8] == 0x57
        assert result.displayid.raw[PAYLOAD_REL + 9] == 0x80

    def test_h_fp_polarity_negative(self):
        edid = _make_edid_with_timing()
        # h_front_porch=88 + negative -> 87 = 0x0057, no high bit
        result = set_displayid_timing(edid, 0, h_front_porch=88, h_sync_positive=False)
        assert result.displayid.raw[PAYLOAD_REL + 8] == 0x57
        assert result.displayid.raw[PAYLOAD_REL + 9] == 0x00

    def test_h_fp_polarity_bit_15_only(self):
        # Only bit 15 of the 2-byte word should change when polarity flips
        edid = _make_edid_with_timing(h_front_porch=88, h_sync_positive=False)
        result = set_displayid_timing(edid, 0, h_sync_positive=True)
        # byte 8 unchanged, byte 9 differs only in bit 7
        assert result.displayid.raw[PAYLOAD_REL + 8] == 0x57
        assert result.displayid.raw[PAYLOAD_REL + 9] == 0x80

    def test_h_fp_large_value_with_polarity(self):
        edid = _make_edid_with_timing(h_blank=400)
        # h_front_porch=300 + positive -> 299 = 0x012B, | 0x8000 = 0x812B
        result = set_displayid_timing(edid, 0, h_front_porch=300, h_sync_positive=True)
        assert result.displayid.raw[PAYLOAD_REL + 8] == 0x2B
        assert result.displayid.raw[PAYLOAD_REL + 9] == 0x81

    # --- h_sync_width (bytes 10, 11) ---
    def test_h_sync_width_byte10(self):
        edid = _make_edid_with_timing()
        # h_sync_width=44 -> 43 = 0x2B
        result = set_displayid_timing(edid, 0, h_sync_width=44)
        assert result.displayid.raw[PAYLOAD_REL + 10] == 0x2B
        assert result.displayid.raw[PAYLOAD_REL + 11] == 0x00

    def test_h_sync_width_byte10_high(self):
        edid = _make_edid_with_timing(h_blank=600)
        # h_sync_width=500 -> 499 = 0x1F3
        result = set_displayid_timing(edid, 0, h_sync_width=500)
        assert result.displayid.raw[PAYLOAD_REL + 10] == 0xF3
        assert result.displayid.raw[PAYLOAD_REL + 11] == 0x01

    # --- v_active (bytes 12, 13) ---
    def test_v_active_byte12(self):
        edid = _make_edid_with_timing()
        # v_active=1080 -> 1079 = 0x437
        result = set_displayid_timing(edid, 0, v_active=1080)
        assert result.displayid.raw[PAYLOAD_REL + 12] == 0x37
        assert result.displayid.raw[PAYLOAD_REL + 13] == 0x04

    def test_v_active_byte12_distinct(self):
        edid = _make_edid_with_timing()
        # v_active=2160 -> 2159 = 0x86F
        result = set_displayid_timing(edid, 0, v_active=2160)
        assert result.displayid.raw[PAYLOAD_REL + 12] == 0x6F
        assert result.displayid.raw[PAYLOAD_REL + 13] == 0x08

    def test_v_active_crosses_byte(self):
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, v_active=257)
        assert result.displayid.raw[PAYLOAD_REL + 12] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 13] == 0x01

    # --- v_blank (bytes 14, 15) ---
    def test_v_blank_byte14(self):
        edid = _make_edid_with_timing()
        # v_blank=45 -> 44 = 0x2C
        result = set_displayid_timing(edid, 0, v_blank=45)
        assert result.displayid.raw[PAYLOAD_REL + 14] == 0x2C
        assert result.displayid.raw[PAYLOAD_REL + 15] == 0x00

    def test_v_blank_crosses_byte(self):
        edid = _make_edid_with_timing()
        # v_blank=300 -> 299 = 0x12B
        result = set_displayid_timing(edid, 0, v_blank=300)
        assert result.displayid.raw[PAYLOAD_REL + 14] == 0x2B
        assert result.displayid.raw[PAYLOAD_REL + 15] == 0x01

    # --- v_front_porch with polarity bit (bytes 16, 17) ---
    def test_v_fp_polarity_positive(self):
        edid = _make_edid_with_timing()
        # v_front_porch=4 + positive -> 3 | 0x8000 = 0x8003
        result = set_displayid_timing(edid, 0, v_front_porch=4, v_sync_positive=True)
        assert result.displayid.raw[PAYLOAD_REL + 16] == 0x03
        assert result.displayid.raw[PAYLOAD_REL + 17] == 0x80

    def test_v_fp_polarity_negative(self):
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, v_front_porch=4, v_sync_positive=False)
        assert result.displayid.raw[PAYLOAD_REL + 16] == 0x03
        assert result.displayid.raw[PAYLOAD_REL + 17] == 0x00

    def test_v_fp_polarity_bit15_only_flips(self):
        edid = _make_edid_with_timing(v_front_porch=4, v_sync_positive=False)
        result = set_displayid_timing(edid, 0, v_sync_positive=True)
        assert result.displayid.raw[PAYLOAD_REL + 16] == 0x03
        assert result.displayid.raw[PAYLOAD_REL + 17] == 0x80

    # --- v_sync_width (bytes 18, 19) ---
    def test_v_sync_width_byte18(self):
        edid = _make_edid_with_timing()
        # v_sync_width=5 -> 4 = 0x04
        result = set_displayid_timing(edid, 0, v_sync_width=5)
        assert result.displayid.raw[PAYLOAD_REL + 18] == 0x04
        assert result.displayid.raw[PAYLOAD_REL + 19] == 0x00

    def test_v_sync_width_large(self):
        edid = _make_edid_with_timing(v_blank=320)
        # v_sync_width=300 -> 299 = 0x12B
        result = set_displayid_timing(edid, 0, v_sync_width=300)
        assert result.displayid.raw[PAYLOAD_REL + 18] == 0x2B
        assert result.displayid.raw[PAYLOAD_REL + 19] == 0x01

    # --- Surrounding bytes must NOT be touched ---
    def test_does_not_touch_byte_before_payload(self):
        edid = _make_edid_with_timing()
        before = edid.displayid.raw[PAYLOAD_REL - 1]
        result = set_displayid_timing(edid, 0, h_active=2560)
        assert result.displayid.raw[PAYLOAD_REL - 1] == before

    def test_does_not_touch_byte_after_payload(self):
        # add a sentinel payload byte after the timing
        t1 = _build_type1_timing()
        db = _build_displayid_data_block(0x03, 0x00, t1)
        # Add a Type I block + an additional data block (e.g., product identity) after it
        pi_payload = _build_product_identity_payload()
        db2 = _build_displayid_data_block(0x00, 0x00, pi_payload)
        did_block = _build_displayid_block(data_blocks=[db, db2])
        edid = _build_edid_with_displayid(did_block)
        # capture bytes for the PI block (starts after timing payload end)
        pi_db_start = 5 + 3 + 20  # block_header + DB_header + 20 bytes timing
        before_pi = bytes(edid.displayid.raw[pi_db_start:pi_db_start + 3 + 20])
        result = set_displayid_timing(edid, 0, h_active=2560)
        after_pi = bytes(result.displayid.raw[pi_db_start:pi_db_start + 3 + 20])
        assert before_pi == after_pi

    def test_index1_writes_to_offset_20(self):
        """Modifying timing index 1 writes at offset payload+20, not payload+0."""
        t1 = _build_type1_timing(pixel_clock_khz=148500, h_active=1920)
        t2 = _build_type1_timing(pixel_clock_khz=297000, h_active=3840)
        db = _build_displayid_data_block(0x03, 0x00, t1 + t2)
        did_block = _build_displayid_block(data_blocks=[db])
        edid = _build_edid_with_displayid(did_block)
        result = set_displayid_timing(edid, 1, h_active=2560)
        # First timing's h_active bytes (at PAYLOAD_REL+4) are unchanged
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0x7F  # 1919 low
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x07
        # Second timing's h_active at PAYLOAD_REL+20+4 should be 2559=0x9FF
        assert result.displayid.raw[PAYLOAD_REL + 20 + 4] == 0xFF
        assert result.displayid.raw[PAYLOAD_REL + 20 + 5] == 0x09


class TestSetDisplayIDProductIdentityByteLevel:
    @pytest.mark.parametrize("name,start,values,width", [
        ("product_code", 3, (0, 1, 0xFF, 0x100, 0xABCD, 65535), 2),
        ("serial_number", 5, (0, 1, 0x100, 0x10000, 0x1000000, 0xDEADBEEF, 0xFFFFFFFF), 4),
        ("week", 9, (0, 1, 54, 255), 1),
        ("model_year", 10, (2000, 2024, 2255), 1),
    ])
    def test_numeric_offsets_only_change_the_requested_bytes(self, name, start, values, width):
        edid = _make_edid_with_product_identity()
        original = edid.displayid.data_blocks[0].payload
        for value in values:
            result = set_displayid_product_identity(edid, **{name: value})
            payload = result.displayid.data_blocks[0].payload
            number = value - 2000 if name == "model_year" else value
            assert payload == original[:start] + number.to_bytes(width, "little") + original[start + width:]
            assert getattr(result.displayid.product_identity, name) == value
            assert edid.displayid.data_blocks[0].payload == original

    @pytest.mark.parametrize("name,value", [
        ("product_code", -1), ("product_code", 65536), ("serial_number", -1), ("serial_number", 0x100000000),
        ("model_year", 1999), ("model_year", 2256), ("week", -1), ("week", 55), ("week", 254), ("week", 256),
    ])
    def test_unsigned_ranges(self, name, value):
        with pytest.raises(ValueError, match=name):
            set_displayid_product_identity(_make_edid_with_product_identity(), **{name: value})

    @pytest.mark.parametrize("name", ["", "A", "TV", "Multiple words", "Panel  ", "Écran", "A" * 106])
    def test_model_string_writes_counted_bytes(self, name):
        edid = _make_edid_with_product_identity(total_len=19)
        if not name.isascii():
            with pytest.raises(ValueError, match="ASCII"):
                set_displayid_product_identity(edid, model_string=name)
            edid = _make_edid_with_product_identity(total_len=0, model_string=name)
        result = set_displayid_product_identity(edid, model_string=name)
        original = edid.displayid.data_blocks[0].payload
        data = name.encode("utf-8")
        assert result.displayid.data_blocks[0].payload == original[:11] + bytes([len(data)]) + data
        assert result.displayid.product_identity.model_string == name

    def test_model_change_preserves_unrelated_trailing_bytes(self):
        edid = _make_edid_with_product_identity(total_len=20)
        result = set_displayid_product_identity(edid, model_string="TV")
        assert result.displayid.data_blocks[0].payload[11:] == b"\x02TV\x00"


class TestFindDisplayIDDataBlockByteLevel:
    """Pin offset returns from _find_displayid_data_block for known tags."""

    def test_find_tag_0x00_at_start(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        pi_payload = _build_product_identity_payload()
        db = _build_displayid_data_block(0x00, 0x00, pi_payload)
        block = _build_displayid_block(data_blocks=[db])
        loc = _find_displayid_data_block(block, 0x00)
        # header at 5, payload at 8, length 20
        assert loc == (5, 8, 20)

    def test_find_tag_0x03_at_start(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        timing = _build_type1_timing()
        db = _build_displayid_data_block(0x03, 0x00, timing)
        block = _build_displayid_block(data_blocks=[db])
        loc = _find_displayid_data_block(block, 0x03)
        assert loc == (5, 8, 20)

    def test_find_tag_after_first_block(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        # First a timing block (3 hdr + 20 payload = 23 bytes), then PI
        timing = _build_type1_timing()
        db1 = _build_displayid_data_block(0x03, 0x00, timing)
        pi = _build_product_identity_payload()
        db2 = _build_displayid_data_block(0x00, 0x00, pi)
        block = _build_displayid_block(data_blocks=[db1, db2])
        # db1: pos=5, payload=8, len=20 -> next pos = 8+20 = 28
        loc = _find_displayid_data_block(block, 0x00)
        assert loc == (28, 31, 20)

    def test_find_missing_tag_returns_none(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        timing = _build_type1_timing()
        db = _build_displayid_data_block(0x03, 0x00, timing)
        block = _build_displayid_block(data_blocks=[db])
        # Tag 0x22 not present
        assert _find_displayid_data_block(block, 0x22) is None

    def test_find_tag_0x22_type7(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        # Build a Type VII block (also 20-byte timing for our purposes)
        timing = _build_type1_timing()
        db = _build_displayid_data_block(0x22, 0x00, timing)
        block = _build_displayid_block(data_blocks=[db])
        loc = _find_displayid_data_block(block, 0x22)
        assert loc == (5, 8, 20)

    def test_find_returns_first_match(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        # Two timing blocks; first one is returned
        timing1 = _build_type1_timing(h_active=1920)
        timing2 = _build_type1_timing(h_active=3840)
        db1 = _build_displayid_data_block(0x03, 0x00, timing1)
        db2 = _build_displayid_data_block(0x03, 0x00, timing2)
        block = _build_displayid_block(data_blocks=[db1, db2])
        loc = _find_displayid_data_block(block, 0x03)
        assert loc == (5, 8, 20)  # first block

    def test_find_end_sentinel_breaks(self):
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        # Empty payload (no blocks) -> no data block found
        block = _build_displayid_block(data_blocks=[])
        assert _find_displayid_data_block(block, 0x03) is None

    def test_find_payload_length_at_byte2(self):
        """_find reads length from block[2]; constructed block must reflect it."""
        from edid_wizard.modifier.displayid import _find_displayid_data_block
        timing = _build_type1_timing()
        db = _build_displayid_data_block(0x03, 0x00, timing)
        block = _build_displayid_block(data_blocks=[db])
        # block[2] should be the DisplayID payload length = 3+20 = 23
        assert block[2] == 23
        # And we can still find the block
        assert _find_displayid_data_block(block, 0x03) is not None


class TestDisplayIdManufacturer:
    @pytest.mark.parametrize("manufacturer", [
        "AAA", "AAB", "AAZ", "ABA", "AZA", "BAA", "ZAA", "ZZZ", "SAM", "DEL", "LGD",
    ])
    def test_three_literal_vendor_bytes(self, manufacturer):
        edid = _make_edid_with_product_identity()
        result = set_displayid_product_identity(edid, manufacturer=manufacturer)
        original = edid.displayid.data_blocks[0].payload
        assert result.displayid.data_blocks[0].payload == manufacturer.encode("ascii") + original[3:]

    @pytest.mark.parametrize("manufacturer", ["AB", "ABCD", "abc", "AB1", "ÄBC", "AA ", "AA\x00", ""])
    def test_invalid_vendor_rejected(self, manufacturer):
        with pytest.raises(ValueError, match="3 uppercase"):
            set_displayid_product_identity(_make_edid_with_product_identity(), manufacturer=manufacturer)


class TestRebuildAndChecksums:
    """Pin behavior of _rebuild_displayid_edid and _recalculate_displayid_checksums."""

    def test_rebuild_preserves_base_block(self):
        edid = _make_edid_with_timing()
        before_base = bytes(edid.raw[0:128])
        result = set_displayid_timing(edid, 0, h_active=2560)
        # Base block unchanged
        assert bytes(result.raw[0:128]) == before_base

    def test_rebuild_writes_at_block_index_128(self):
        """DisplayID is block_index=1, so writes start at byte 128."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_active=2560)
        # DisplayID block header byte (0x70) must be at byte 128
        assert result.raw[128] == 0x70

    def test_section_checksum_makes_section_zero(self):
        """After modification, sum of [1..5+length+1) in DID block is 0 mod 256."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, pixel_clock_khz=297000)
        did = result.displayid.raw
        length = did[2]
        checksum_end = 5 + length + 1
        assert sum(did[1:checksum_end]) & 0xFF == 0

    def test_extension_checksum_at_byte_127(self):
        """Extension checksum is stored at byte 127 of the DisplayID block."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_active=2560)
        did = result.displayid.raw
        # Sum of all 128 bytes == 0 mod 256
        assert sum(did) & 0xFF == 0


class TestFindDisplayIDBlockIndex:
    """Pin behavior of _find_displayid_block_index."""

    def test_finds_block_index_1(self):
        from edid_wizard.modifier.displayid import _find_displayid_block_index
        edid = _make_edid_with_timing()
        assert _find_displayid_block_index(edid) == 1

    def test_no_displayid_raises(self):
        from edid_wizard.modifier.displayid import _find_displayid_block_index
        base = bytearray(128)
        base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
        base[18] = 1
        base[19] = 3
        base[126] = 0
        base[127] = compute_checksum(bytes(base))
        edid = parse_edid(bytes(base))
        with pytest.raises(ValueError, match="No DisplayID"):
            _find_displayid_block_index(edid)


# ---------------------------------------------------------------------------
# Post-S20 mutant kill tests
# ---------------------------------------------------------------------------
# Targets actionable survivors in modifier/displayid.py:
#   L217:33-34  NumberReplacer       on t[0] index of pclk decode
#   L217:58-60  LShift -> BitOr       on (t[2] << 16) in pclk decode
#   L253:24-25  Sub    -> Mod         on (new_pclk - 1) in is_type7 branch
#
# Equivalent mutants are documented inline below the class.


def _build_type7_timing(pixel_clock_khz=148500, h_active=1920, h_blank=280,
                        h_front_porch=88, h_sync_width=44, h_sync_positive=True,
                        v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
                        v_sync_positive=True, interlaced=False, preferred=True):
    """Build a 20-byte Type VII timing descriptor (no //10 scaling on pclk)."""
    t = bytearray(20)
    # Type VII: pclk stored as-is minus 1 (no division by 10)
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


def _make_edid_with_type7_timing(**kwargs):
    """Create EDID with a DisplayID Type VII (0x22) timing block."""
    timing_bytes = _build_type7_timing(**kwargs)
    db = _build_displayid_data_block(0x22, 0x00, timing_bytes)
    did_block = _build_displayid_block(version=0x20, data_blocks=[db])
    return _build_edid_with_displayid(did_block)


class TestSetDisplayIdTimingPostS20Survivors:
    """Targeted kill tests for surviving mutants in set_displayid_timing
    after S20 sweep. Each test asserts a tight, byte-exact invariant that
    fails under the corresponding mutant.
    """

    # --- L217:33-34 NumberReplacer (t[0] index in pclk decode) ---
    def test_decode_uses_index_0_for_pclk_low_byte(self):
        """If `t[0]` becomes `t[1]` (or any other index), cur_pixel_clock_khz
        changes. Re-encoding then overwrites bytes 0..2 with the wrong value.
        Build a fixture where t[0..2] are all distinct so any index swap
        produces a different round-trip pixel clock.
        """
        # pclk_10khz=14849=0x3A01 -> t[0]=0x01, t[1]=0x3A, t[2]=0x00
        # All three bytes are distinct (1, 58, 0).
        edid = _make_edid_with_timing(pixel_clock_khz=148500)
        # Call with no pclk override; encoder must re-derive from t[0..2].
        result = set_displayid_timing(edid, 0, h_active=1920)
        # If t[0] decoder index was wrong, the re-encoded pixel_clock_khz
        # would differ. Pin exact value.
        assert result.displayid.timings[0].pixel_clock_khz == 148500
        # Pin the exact raw bytes too.
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x01
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x3A
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x00

    def test_decode_pclk_with_nonzero_t2(self):
        """Same kill, but pclk has nonzero t[2] so the index-swap is even
        more catastrophic (off-by-one bytes change a megahertz-scale value)."""
        # pclk_10khz = 99999 = 0x01869F -> t[0]=0x9F, t[1]=0x86, t[2]=0x01
        edid = _make_edid_with_timing(pixel_clock_khz=1000000)
        result = set_displayid_timing(edid, 0, h_active=3840)
        assert result.displayid.timings[0].pixel_clock_khz == 1000000
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x9F
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x86
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x01

    # --- L217:58-60 LShift -> BitOr (on t[2] << 16) ---
    def test_decode_t2_uses_left_shift_not_or(self):
        """`(t[2] << 16)` mutated to `(t[2] | 16)` reads t[2] as a low-order
        OR-ed value instead of a high byte. With t[2]=0x01 the original
        contributes 0x010000=65536; the mutant contributes (1 | 16) = 17,
        which collides with the low-byte path and corrupts the pclk."""
        # pclk_10khz = 65536 = 0x010000 -> t[0]=0, t[1]=0, t[2]=1.
        # Pixel clock kHz = (65536 + 1) * 10 = 655370.
        edid = _make_edid_with_timing(pixel_clock_khz=655370)
        result = set_displayid_timing(edid, 0, h_active=1920)
        assert result.displayid.timings[0].pixel_clock_khz == 655370
        # Pin t[0..2] exactly.
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x01

    def test_decode_t2_distinct_high_byte(self):
        """Stronger version: t[2]=0x02 so OR-ing with 16 still yields
        a low value (18), making the mismatch trivially detectable."""
        # pclk_10khz = 133274 = 0x0208 9A -> t[0]=0x9A, t[1]=0x08, t[2]=0x02
        # pixel_clock_khz = (133274 + 1) * 10 = 1332750
        edid = _make_edid_with_timing(pixel_clock_khz=1332750)
        result = set_displayid_timing(edid, 0, h_active=3840)
        assert result.displayid.timings[0].pixel_clock_khz == 1332750
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x9A
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x08
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x02

    # --- L253:24-25 Sub -> Mod (new_pclk - 1 in is_type7 path) ---
    def test_type7_pclk_encode_uses_subtract_not_modulo(self):
        """`new_pclk - 1` mutated to `new_pclk % 1` -> always 0. With the
        mutant, every Type VII pclk write yields t[0..2] = 0, 0, 0 which
        round-trips to pixel_clock_khz = 1. We assert exact preservation
        of a distinctive pclk to detect this.
        """
        # Type VII block: pclk stored directly minus 1.
        # pixel_clock_khz=300000 -> pclk_val = 299999 = 0x0493DF
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=300000)
        # Round-trip parse must give back 300000.
        assert result.displayid.timings[0].pixel_clock_khz == 300000
        # Raw bytes must match the subtract-1 encoding, not the mod-1=0 path.
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0xDF
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x93
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x04

    def test_type7_pclk_preserve_when_unchanged(self):
        """Same kill, but pclk is decoded then re-encoded (None override).
        Both the L217 decode mutants AND the L253 encode mutant get exercised.
        """
        # pclk_val starts at 148499 = 0x024413 -> t[0..2] = 0x13, 0x44, 0x02
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, h_active=1920)
        assert result.displayid.timings[0].pixel_clock_khz == 148500
        assert result.displayid.raw[PAYLOAD_REL + 0] == 0x13
        assert result.displayid.raw[PAYLOAD_REL + 1] == 0x44
        assert result.displayid.raw[PAYLOAD_REL + 2] == 0x02

class TestSetDisplayIdTimingRangeValidation:
    """EDID-MOD-CRIT-1: out-of-range params must raise, not silently truncate.

    Before the fix, values exceeding the 16-bit / 24-bit encoding would silently
    drop their high bits via `& 0xFF` masking, producing an EDID where
    parse(modify(x)) decodes to a *different* value than what the caller asked
    for — a constitutional EDID Safety Invariant breach.
    """

    # --- 16-bit (value-1) horizontal/vertical params, max 65536 ---
    def test_h_active_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_active=100000 out of range"):
            set_displayid_timing(edid, 0, h_active=100000)

    def test_h_active_zero_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_active=0 out of range"):
            set_displayid_timing(edid, 0, h_active=0)

    def test_h_active_negative_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_active=-1 out of range"):
            set_displayid_timing(edid, 0, h_active=-1)

    def test_h_blank_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_blank=65537 out of range"):
            set_displayid_timing(edid, 0, h_blank=65537)

    def test_h_front_porch_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_front_porch=70000 out of range"):
            set_displayid_timing(edid, 0, h_front_porch=70000)

    def test_h_sync_width_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"h_sync_width=65537 out of range"):
            set_displayid_timing(edid, 0, h_sync_width=65537)

    def test_v_active_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"v_active=100000 out of range"):
            set_displayid_timing(edid, 0, v_active=100000)

    def test_v_blank_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"v_blank=65537 out of range"):
            set_displayid_timing(edid, 0, v_blank=65537)

    def test_v_front_porch_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"v_front_porch=65537 out of range"):
            set_displayid_timing(edid, 0, v_front_porch=65537)

    def test_v_sync_width_too_large_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"v_sync_width=65537 out of range"):
            set_displayid_timing(edid, 0, v_sync_width=65537)

    # --- boundary values (encodable) ---
    def test_h_active_max_boundary_succeeds(self):
        """h_active=65536 -> (65536-1)=0xFFFF fits exactly in 16 bits."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_active=65536)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0xFF
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0xFF

    def test_h_active_min_boundary_succeeds(self):
        """h_active=1 -> (1-1)=0 is the minimum encodable value."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, h_active=1)
        assert result.displayid.raw[PAYLOAD_REL + 4] == 0x00
        assert result.displayid.raw[PAYLOAD_REL + 5] == 0x00

    # --- 24-bit pixel clock (Type I, value//10 - 1) ---
    def test_type1_pixel_clock_too_large_raises(self):
        """Type I pixel clock above (16M+1)*10 must raise, not truncate."""
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"pixel_clock_khz=200000000 out of range"):
            set_displayid_timing(edid, 0, pixel_clock_khz=200_000_000)

    def test_type1_pixel_clock_zero_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"pixel_clock_khz=0 out of range"):
            set_displayid_timing(edid, 0, pixel_clock_khz=0)

    def test_type1_pixel_clock_below_10khz_raises(self):
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"pixel_clock_khz=5 out of range"):
            set_displayid_timing(edid, 0, pixel_clock_khz=5)

    def test_type1_pixel_clock_not_multiple_of_10_raises(self):
        """Type I has a 10kHz quantum; sub-10kHz precision is not encodable."""
        edid = _make_edid_with_timing()
        with pytest.raises(ValueError, match=r"must be a multiple of 10 for Type I"):
            set_displayid_timing(edid, 0, pixel_clock_khz=148501)

    def test_type1_pixel_clock_max_boundary_succeeds(self):
        """Type I max: 167_772_160 kHz -> (167772160//10 - 1) = 0xFFFFFF."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(edid, 0, pixel_clock_khz=167_772_160)
        assert result.displayid.timings[0].pixel_clock_khz == 167_772_160

    # --- 24-bit pixel clock (Type VII, value - 1) ---
    def test_type7_pixel_clock_too_large_raises(self):
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        with pytest.raises(ValueError, match=r"pixel_clock_khz=20000000 out of range"):
            set_displayid_timing(edid, 0, pixel_clock_khz=20_000_000)

    def test_type7_pixel_clock_zero_raises(self):
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        with pytest.raises(ValueError, match=r"pixel_clock_khz=0 out of range"):
            set_displayid_timing(edid, 0, pixel_clock_khz=0)

    def test_type7_pixel_clock_non_multiple_of_10_succeeds(self):
        """Type VII has a 1kHz quantum; non-multiples of 10 are fine here."""
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=148501)
        assert result.displayid.timings[0].pixel_clock_khz == 148501

    def test_type7_pixel_clock_max_boundary_succeeds(self):
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=16_777_216)
        assert result.displayid.timings[0].pixel_clock_khz == 16_777_216

    # --- regression guard: valid values still succeed ---
    def test_valid_in_range_values_unaffected(self):
        """A normal valid call must still work — guards against over-eager validation."""
        edid = _make_edid_with_timing()
        result = set_displayid_timing(
            edid, 0,
            pixel_clock_khz=297000,
            h_active=3840,
            h_blank=560,
            h_front_porch=176,
            h_sync_width=88,
            v_active=2160,
            v_blank=90,
            v_front_porch=8,
            v_sync_width=10,
        )
        t = result.displayid.timings[0]
        assert t.pixel_clock_khz == 297000
        assert t.h_active == 3840
        assert t.v_active == 2160


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISC Wave A.7 — physical-order timing-slot walk
# ---------------------------------------------------------------------------
#
# Audit CRIT (set_displayid_timing): pre-fix dispatch tried tag 0x03 first and
# only fell back to 0x22 if Type I was absent. is_type7 was set from search
# order, not the tag of the block actually selected. The parser, by contrast,
# walks data blocks in physical (pos-ascending) order and extend()s BOTH Type I
# and Type VII timings into one flat list. When Type VII appeared physically
# BEFORE Type I in the data-block area, the user called set_displayid_timing
# with index 0 — meaning the Type VII 4K@120 surfaced as timings[0] — but the
# modifier silently picked the Type I 1080p@60 block, encoded the new
# pixel_clock with the Type I (khz/10)-1 formula, and corrupted that slot
# while leaving the Type VII timing unchanged.
#
# Each descriptor keeps its physical index. The section version determines
# which of the indexed descriptors the typed editor can change.
# ---------------------------------------------------------------------------

class TestSetDisplayidTimingPhysicalOrder:
    """R-S25-NARROW-DISC Wave A.7 — block selection mirrors parser physical order."""

    @staticmethod
    def _mixed_timing_records():
        """Original audit input with Type VII 4K120 before Type I 1080p60."""
        type7_t = _build_type7_timing(
            pixel_clock_khz=1188000,
            h_active=3840, h_blank=560,
            h_front_porch=176, h_sync_width=88, h_sync_positive=True,
            v_active=2160, v_blank=90,
            v_front_porch=8, v_sync_width=10, v_sync_positive=True,
        )
        type1_t = _build_type1_timing(
            pixel_clock_khz=148500,
            h_active=1920, h_blank=280,
            h_front_porch=88, h_sync_width=44, h_sync_positive=True,
            v_active=1080, v_blank=45,
            v_front_porch=4, v_sync_width=5, v_sync_positive=True,
        )
        db7 = _build_displayid_data_block(0x22, 0x00, type7_t)
        db1 = _build_displayid_data_block(0x03, 0x00, type1_t)
        return [db7, db1]

    @pytest.mark.parametrize(("version", "blocked", "editable", "khz", "clock_bytes"), [
        (0x12, 0, 1, 297000, "03 74 00"),
        (0x20, 1, 0, 594000, "4f 10 09"),
    ])
    def test_mixed_timing_edit_respects_section_version(self, version, blocked, editable, khz, clock_bytes):
        records = self._mixed_timing_records()
        edid = _build_edid_with_displayid(_build_displayid_block(version=version, data_blocks=records))
        original = edid.raw
        assert [t.pixel_clock_khz for t in edid.displayid.timings] == [1188000, 148500]
        with pytest.raises(ValueError, match="another DisplayID version"):
            set_displayid_timing(edid, blocked, pixel_clock_khz=khz)
        assert edid.raw == original

        result = set_displayid_timing(edid, editable, pixel_clock_khz=khz)
        # Only the three clock bytes following the selected record header and checksums may change.
        target = records[editable]
        records[editable] = target[:3] + bytes.fromhex(clock_bytes) + target[6:]
        assert result.raw == original[:128] + _build_displayid_block(version=version, data_blocks=records)
        assert result.displayid.timings[editable].pixel_clock_khz == khz

    def test_type7_before_type1_index0_targets_type7(self):
        """Index zero in a DisplayID 2.0 section targets the physically first Type VII slot."""
        did_block = _build_displayid_block(version=0x20, data_blocks=self._mixed_timing_records())
        edid = _build_edid_with_displayid(did_block)

        # Baseline: parser surfaces Type VII first, Type I second.
        assert edid.displayid.timings[0].pixel_clock_khz == 1188000
        assert edid.displayid.timings[0].h_active == 3840
        assert edid.displayid.timings[0].v_active == 2160
        assert edid.displayid.timings[1].pixel_clock_khz == 148500
        assert edid.displayid.timings[1].h_active == 1920
        assert edid.displayid.timings[1].v_active == 1080

        # Retune the Type VII slot (4K@120 -> 4K@60-ish pclk).
        result = set_displayid_timing(edid, 0, pixel_clock_khz=594000)

        # Post-fix: Type VII pclk changes, Type I 1080p@60 untouched.
        assert result.displayid.timings[0].pixel_clock_khz == 594000
        assert result.displayid.timings[0].h_active == 3840
        assert result.displayid.timings[0].v_active == 2160
        assert result.displayid.timings[1].pixel_clock_khz == 148500
        assert result.displayid.timings[1].h_active == 1920
        assert result.displayid.timings[1].v_active == 1080

    def test_type7_before_type1_index1_targets_type1(self):
        """With Type VII first then Type I, index 1 must hit the Type I slot.

        Validates that the Type I (khz/10)-1 encoding is applied for index 1,
        not the Type VII (khz-1) encoding — i.e. is_type7 is set from the
        landed tag (0x03), not from search order.
        """
        type7_t = _build_type7_timing(pixel_clock_khz=1188000, h_active=3840, v_active=2160)
        type1_t = _build_type1_timing(pixel_clock_khz=148500, h_active=1920, v_active=1080)
        did_block = _build_displayid_block(data_blocks=[
            _build_displayid_data_block(0x22, 0x00, type7_t),
            _build_displayid_data_block(0x03, 0x00, type1_t),
        ])
        edid = _build_edid_with_displayid(did_block)

        # Retune the Type I slot via index 1.
        result = set_displayid_timing(edid, 1, pixel_clock_khz=297000)

        # Type I pixel_clock must round-trip via the /10 encoding (297000 kHz).
        assert result.displayid.timings[1].pixel_clock_khz == 297000
        # Type VII untouched.
        assert result.displayid.timings[0].pixel_clock_khz == 1188000

    def test_two_type1_blocks_index_falls_in_second_block(self):
        """MAJOR sub-finding: multiple Type I blocks must walk cumulatively.

        Builds 2 Type I blocks: block A has 3 timings, block B has 2 timings
        (total 5, within the 121-byte DisplayID payload budget). Calling
        set_displayid_timing at index 4 must land in slot (4 - 3) = 1 of
        block B, leaving block A and the other slot of block B untouched.
        """
        # Block A: 3 distinct Type I timings.
        a0 = _build_type1_timing(pixel_clock_khz=148500, h_active=1920, v_active=1080)
        a1 = _build_type1_timing(pixel_clock_khz=74250,  h_active=1280, v_active=720)
        a2 = _build_type1_timing(pixel_clock_khz=65000,  h_active=1024, v_active=768)
        block_a_payload = a0 + a1 + a2

        # Block B: 2 distinct Type I timings.
        b0 = _build_type1_timing(pixel_clock_khz=25200, h_active=640,  v_active=480)
        b1 = _build_type1_timing(pixel_clock_khz=85500, h_active=1366, v_active=768)
        block_b_payload = b0 + b1

        did_block = _build_displayid_block(data_blocks=[
            _build_displayid_data_block(0x03, 0x00, block_a_payload),
            _build_displayid_data_block(0x03, 0x00, block_b_payload),
        ])
        edid = _build_edid_with_displayid(did_block)

        # Baseline: 5 timings, in cumulative order across blocks.
        assert len(edid.displayid.timings) == 5
        assert edid.displayid.timings[0].h_active == 1920
        assert edid.displayid.timings[2].h_active == 1024
        assert edid.displayid.timings[3].h_active == 640
        assert edid.displayid.timings[4].h_active == 1366

        # Retune index 4 -> slot 1 of block B (1366x768 timing).
        result = set_displayid_timing(edid, 4, pixel_clock_khz=120000)

        # The targeted slot was changed.
        assert result.displayid.timings[4].pixel_clock_khz == 120000
        assert result.displayid.timings[4].h_active == 1366
        # Block A (indices 0..2) is byte-identical.
        for i, (h, pclk) in enumerate(
            [(1920, 148500), (1280, 74250), (1024, 65000)]
        ):
            assert result.displayid.timings[i].h_active == h
            assert result.displayid.timings[i].pixel_clock_khz == pclk
        # Other slot of block B is untouched.
        assert result.displayid.timings[3].h_active == 640
        assert result.displayid.timings[3].pixel_clock_khz == 25200

    def test_single_type1_block_backward_compat(self):
        """Non-regression: single Type I block (no Type VII) still works.

        This is the layout the vast majority of existing tests exercise.
        The physical-order walk must produce the same result as the prior
        first-match dispatch for this case.
        """
        edid = _make_edid_with_timing(pixel_clock_khz=148500, h_active=1920, v_active=1080)

        # Set pixel clock — Type I (khz/10)-1 encoding path.
        result = set_displayid_timing(edid, 0, pixel_clock_khz=297000)
        assert result.displayid.timings[0].pixel_clock_khz == 297000
        assert result.displayid.timings[0].h_active == 1920
        assert result.displayid.timings[0].v_active == 1080

    def test_single_type7_block_backward_compat(self):
        """Non-regression: single Type VII block (no Type I) still works."""
        edid = _make_edid_with_type7_timing(pixel_clock_khz=148500)
        result = set_displayid_timing(edid, 0, pixel_clock_khz=594000)
        # Type VII pclk: stored as (khz-1) — round-trips exactly.
        assert result.displayid.timings[0].pixel_clock_khz == 594000

    def test_index_out_of_range_uses_total_across_blocks(self):
        """Index out-of-range message should reflect TOTAL slot count, not
        single-block count.

        With 3 Type I slots + 2 Type VII slots = 5 total, index 5 is the
        first invalid index, and the error must mention 0-4 (not 0-2).
        """
        block_a = (
            _build_type1_timing(pixel_clock_khz=148500, h_active=1920) +
            _build_type1_timing(pixel_clock_khz=74250,  h_active=1280) +
            _build_type1_timing(pixel_clock_khz=65000,  h_active=1024)
        )
        block_b = (
            _build_type7_timing(pixel_clock_khz=1188000, h_active=3840) +
            _build_type7_timing(pixel_clock_khz=594000,  h_active=3840)
        )
        did_block = _build_displayid_block(data_blocks=[
            _build_displayid_data_block(0x03, 0x00, block_a),
            _build_displayid_data_block(0x22, 0x00, block_b),
        ])
        edid = _build_edid_with_displayid(did_block)

        with pytest.raises(ValueError, match=r"out of range \(0-4\)"):
            set_displayid_timing(edid, 5, pixel_clock_khz=200000)


# ---------------------------------------------------------------------------
# Documented EQUIVALENT mutants (no test needed; behavior is identical)
# ---------------------------------------------------------------------------
#
# modifier/displayid.py:
#   L28:30-31  `ord(manufacturer[0]) - 0x40`  Sub -> BitXor
#       For uppercase ASCII letters (0x41-0x5A), bit 6 (0x40) is always set
#       on the letter and on no other position used in the result. Therefore
#       `letter - 0x40` == `letter ^ 0x40` for every legal input. The input
#       validator (isupper + isalpha) rejects anything else with ValueError
#       *before* this line runs, so the mutation is semantically equivalent.
#
#   L31:26-27  `(c1 << 10) | (c2 << 5) | c3`  BitOr -> Add
#       c1, c2, c3 are 5-bit values (0..31, post-validation). The fields
#       (bits 14..10, 9..5, 4..0) are non-overlapping, so `|` == `+` for
#       every legal input.
#
#   L98, L102 / L171, L178 — `str | None` / `int | None` type annotations
#       PEP 604 runtime expressions evaluated at function-definition time
#       to build a `types.UnionType`. Replacing `|` with `>>`, `//`, `%`,
#       `/` would raise TypeError at *import* time, but cosmic-ray reports
#       them as survivors because the union is only built once at import
#       and is not introspected by the modifier functions. We treat these
#       as equivalent in behavior of the public API (set_displayid_timing
#       and set_displayid_product_identity).
