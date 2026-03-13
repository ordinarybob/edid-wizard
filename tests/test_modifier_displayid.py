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
    """Build a product identity payload."""
    from edid_wizard.modifier.displayid import _encode_pnp_id
    payload = bytearray(total_len)
    b0, b1 = _encode_pnp_id(manufacturer)
    payload[0] = b0
    payload[1] = b1
    payload[2] = product_code & 0xFF
    payload[3] = (product_code >> 8) & 0xFF
    payload[4] = serial_number & 0xFF
    payload[5] = (serial_number >> 8) & 0xFF
    payload[6] = (serial_number >> 16) & 0xFF
    payload[7] = (serial_number >> 24) & 0xFF
    payload[8] = model_year - 2000
    encoded = model_string.encode("ascii")
    for i, b in enumerate(encoded):
        payload[9 + i] = b
    return bytes(payload)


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
        """Change model string (shorter than original, null-padded)."""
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
        edid = _make_edid_with_product_identity(total_len=12, model_string="AB")  # 12 - 9 = 3 bytes for string
        with pytest.raises(ValueError, match="model_string too long"):
            set_displayid_product_identity(edid, model_string="ABCDEFGH")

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
