"""Tests for DisplayID extension block parsing."""

import pytest

from edid_wizard.parser import (
    compute_checksum,
    parse_displayid_block,
    parse_edid,
)

# ---------------------------------------------------------------------------
# Helpers for building synthetic DisplayID blocks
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
    """
    Build a synthetic 128-byte DisplayID extension block with proper checksums.

    Args:
        version: Version byte (e.g., 0x12 for v1.2, 0x20 for v2.0).
        data_blocks: List of bytes, each a complete data block (header + payload).
        product_type: Display product type identifier.
    """
    if data_blocks is None:
        data_blocks = []

    block = bytearray(128)
    block[0] = 0x70  # DisplayID extension tag
    block[1] = version
    block[3] = product_type
    block[4] = 0  # extension count

    # Write data blocks starting at offset 5
    pos = 5
    for db in data_blocks:
        block[pos:pos + len(db)] = db
        pos += len(db)

    payload_length = pos - 5
    block[2] = payload_length

    # DisplayID section checksum
    checksum_pos = 5 + payload_length
    partial_sum = sum(block[1:checksum_pos]) & 0xFF
    block[checksum_pos] = (256 - partial_sum) & 0xFF

    # EDID extension checksum
    block[127] = compute_checksum(bytes(block))

    return bytes(block)


# ---------------------------------------------------------------------------
# DisplayID tests
# ---------------------------------------------------------------------------

class TestDisplayIdParsing:
    def test_parse_displayid_basic(self):
        """Minimal DisplayID block with a product ID data block."""
        product_id_payload = b"\x4C\x2D\x00\x00\x00\x00\x00\x00\x18X\x00"  # 11 bytes
        db = _build_displayid_data_block(0x00, 0x00, product_id_payload)
        block = _build_displayid_block(version=0x12, data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.version_major == 1
        assert parsed.version_minor == 2
        assert parsed.product_type == 0x05
        assert len(parsed.data_blocks) == 1
        assert parsed.data_blocks[0].tag == 0x00
        assert parsed.data_blocks[0].payload == product_id_payload
        assert len(parsed.parse_warnings) == 0

    def test_parse_displayid_with_timings(self):
        """DisplayID block with a Type I timing descriptor."""
        timing_bytes = _build_type1_timing(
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
        db = _build_displayid_data_block(0x03, 0x00, timing_bytes)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.timings) == 1
        t = parsed.timings[0]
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

    def test_parse_displayid_checksum_valid(self):
        """Valid DisplayID block should produce no checksum warnings."""
        block = _build_displayid_block()
        parsed = parse_displayid_block(block)
        checksum_warnings = [w for w in parsed.parse_warnings if "checksum" in w.lower()]
        assert len(checksum_warnings) == 0

    def test_parse_displayid_checksum_invalid(self):
        """Corrupt DisplayID section checksum should produce a warning."""
        block = bytearray(_build_displayid_block())
        # Corrupt a byte in the section to break section checksum
        # but fix EDID checksum so it doesn't add a second warning
        block[5] ^= 0x01
        block[127] = compute_checksum(bytes(block))
        parsed = parse_displayid_block(bytes(block))
        section_warnings = [w for w in parsed.parse_warnings if "section checksum" in w.lower()]
        assert len(section_warnings) == 1

    def test_parse_displayid_edid_checksum_invalid(self):
        """Corrupt EDID checksum should produce a warning."""
        block = bytearray(_build_displayid_block())
        block[127] ^= 0xFF
        parsed = parse_displayid_block(bytes(block))
        edid_warnings = [w for w in parsed.parse_warnings if "edid checksum" in w.lower()]
        assert len(edid_warnings) == 1

    def test_parse_displayid_version_v12(self):
        """Version 1.2 detection."""
        block = _build_displayid_block(version=0x12)
        parsed = parse_displayid_block(block)
        assert parsed.version_major == 1
        assert parsed.version_minor == 2

    def test_parse_displayid_version_v20(self):
        """Version 2.0 detection."""
        block = _build_displayid_block(version=0x20)
        parsed = parse_displayid_block(block)
        assert parsed.version_major == 2
        assert parsed.version_minor == 0

    def test_parse_displayid_empty_data_blocks(self):
        """DisplayID block with no data blocks (length covers just checksum area)."""
        block = _build_displayid_block(data_blocks=[])
        parsed = parse_displayid_block(block)
        assert len(parsed.data_blocks) == 0
        assert len(parsed.timings) == 0

    def test_parse_displayid_wrong_tag(self):
        """Block with wrong tag should raise ValueError."""
        block = bytearray(_build_displayid_block())
        block[0] = 0x02
        block[127] = compute_checksum(bytes(block))
        with pytest.raises(ValueError, match="Not a DisplayID block"):
            parse_displayid_block(bytes(block))

    def test_parse_displayid_wrong_length(self):
        """Block that is not 128 bytes should raise ValueError."""
        with pytest.raises(ValueError, match="must be 128 bytes"):
            parse_displayid_block(b"\x70" * 64)

    def test_parse_displayid_type7_timing(self):
        """Type VII timing with 1 kHz precision."""
        t = bytearray(20)
        # pixel_clock_khz = value + 1, so store 594000 - 1 = 593999
        pclk = 594000 - 1
        t[0] = pclk & 0xFF
        t[1] = (pclk >> 8) & 0xFF
        t[2] = (pclk >> 16) & 0xFF
        t[3] = 0x80  # preferred, not interlaced
        # h_active = 3840, stored as 3839
        t[4] = (3840 - 1) & 0xFF
        t[5] = ((3840 - 1) >> 8) & 0xFF
        t[6] = (560 - 1) & 0xFF  # h_blank
        t[7] = ((560 - 1) >> 8) & 0xFF
        t[8] = (176 - 1) & 0xFF  # h_front_porch, hsync positive
        t[9] = (((176 - 1) | 0x8000) >> 8) & 0xFF
        t[10] = (88 - 1) & 0xFF  # h_sync_width
        t[11] = ((88 - 1) >> 8) & 0xFF
        t[12] = (2160 - 1) & 0xFF  # v_active
        t[13] = ((2160 - 1) >> 8) & 0xFF
        t[14] = (90 - 1) & 0xFF  # v_blank
        t[15] = ((90 - 1) >> 8) & 0xFF
        t[16] = (8 - 1) & 0xFF  # v_front_porch, vsync positive
        t[17] = (((8 - 1) | 0x8000) >> 8) & 0xFF
        t[18] = (10 - 1) & 0xFF  # v_sync_width
        t[19] = ((10 - 1) >> 8) & 0xFF

        db = _build_displayid_data_block(0x22, 0x00, bytes(t))
        block = _build_displayid_block(version=0x20, data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.timings) == 1
        tt = parsed.timings[0]
        assert tt.pixel_clock_khz == 594000
        assert tt.h_active == 3840
        assert tt.v_active == 2160
        assert tt.preferred is True

    def test_parse_displayid_truncated_block(self):
        """Data block that extends beyond available space should warn."""
        block = bytearray(128)
        block[0] = 0x70
        block[1] = 0x12
        block[2] = 5  # payload length = 5 bytes
        block[3] = 0x05
        block[4] = 0x00
        # Put a data block at offset 5 that claims more payload than available
        block[5] = 0x01  # tag
        block[6] = 0x00  # revision
        block[7] = 0x10  # claims 16 bytes payload, but only 2 bytes remain
        # Fix checksums
        checksum_pos = 5 + 5
        partial_sum = sum(block[1:checksum_pos]) & 0xFF
        block[checksum_pos] = (256 - partial_sum) & 0xFF
        block[127] = compute_checksum(bytes(block))
        parsed = parse_displayid_block(bytes(block))
        truncated_warnings = [w for w in parsed.parse_warnings if "truncated" in w.lower()]
        assert len(truncated_warnings) == 1

    def test_parse_displayid_multiple_data_blocks(self):
        """Multiple data blocks parsed correctly."""
        db1 = _build_displayid_data_block(0x0A, 0x00, b"SN12345")
        db2 = _build_displayid_data_block(0x0B, 0x00, b"Hello")
        block = _build_displayid_block(data_blocks=[db1, db2])
        parsed = parse_displayid_block(block)
        assert len(parsed.data_blocks) == 2
        assert parsed.data_blocks[0].tag == 0x0A
        assert parsed.data_blocks[0].payload == b"SN12345"
        assert parsed.data_blocks[1].tag == 0x0B
        assert parsed.data_blocks[1].payload == b"Hello"


class TestDisplayIdProductIdentity:
    def test_product_identity_basic(self):
        """Product Identity data block parsed correctly."""
        # Encode PNP "SAM": S=19, A=1, M=13
        # combined = (19 << 10) | (1 << 5) | 13 = 0x4C2D
        payload = bytearray(20)
        payload[0] = 0x4C  # PNP byte 0
        payload[1] = 0x2D  # PNP byte 1
        payload[2] = 0x34  # product code low
        payload[3] = 0x12  # product code high -> 0x1234
        payload[4] = 0x78  # serial low
        payload[5] = 0x56
        payload[6] = 0x34
        payload[7] = 0x12  # serial -> 0x12345678
        payload[8] = 24   # year offset -> 2024
        payload[9:9+7] = b"Monitor"
        db = _build_displayid_data_block(0x00, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is not None
        pi = parsed.product_identity
        assert pi.manufacturer == "SAM"
        assert pi.product_code == 0x1234
        assert pi.serial_number == 0x12345678
        assert pi.model_year == 2024
        assert pi.model_string == "Monitor"

    def test_product_identity_null_terminated_string(self):
        """Model string null-terminated mid-payload."""
        payload = bytearray(15)
        payload[0] = 0x4C
        payload[1] = 0x2D
        payload[8] = 22  # year -> 2022
        payload[9:15] = b"AB\x00CDE"
        db = _build_displayid_data_block(0x00, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is not None
        assert parsed.product_identity.model_string == "AB"

    def test_product_identity_space_padded_string(self):
        """Model string space-padded."""
        payload = bytearray(14)
        payload[0] = 0x4C
        payload[1] = 0x2D
        payload[8] = 20
        payload[9:14] = b"XY   "
        db = _build_displayid_data_block(0x00, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is not None
        assert parsed.product_identity.model_string == "XY"

    def test_product_identity_too_short(self):
        """Payload shorter than minimum should produce warning and None."""
        payload = b"\x00" * 5  # only 5 bytes, need >= 10
        db = _build_displayid_data_block(0x00, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is None
        short_warnings = [w for w in parsed.parse_warnings if "too short" in w.lower()]
        assert len(short_warnings) == 1

    def test_product_identity_minimal_10_bytes(self):
        """Exactly 10-byte payload (no model string bytes) should work."""
        payload = bytearray(10)
        payload[0] = 0x4C
        payload[1] = 0x2D
        payload[8] = 25  # year -> 2025
        payload[9] = 0x00  # single null byte for model string
        db = _build_displayid_data_block(0x00, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is not None
        assert parsed.product_identity.model_string == ""
        assert parsed.product_identity.model_year == 2025


class TestDisplayIdPnpDecode:
    def test_pnp_decode_sam(self):
        """Decode 'SAM' (Samsung)."""
        from edid_wizard.parser.displayid import _decode_pnp_id
        assert _decode_pnp_id(0x4C, 0x2D) == "SAM"

    def test_pnp_decode_del(self):
        """Decode 'DEL' (Dell)."""
        from edid_wizard.parser.displayid import _decode_pnp_id
        # D=4, E=5, L=12 -> combined = (4<<10)|(5<<5)|12 = 0x10AC
        assert _decode_pnp_id(0x10, 0xAC) == "DEL"

    def test_pnp_decode_aaa(self):
        """Decode 'AAA' (minimum)."""
        from edid_wizard.parser.displayid import _decode_pnp_id
        # A=1 -> combined = (1<<10)|(1<<5)|1 = 0x0421
        assert _decode_pnp_id(0x04, 0x21) == "AAA"


class TestDisplayIdDisplayParams:
    def test_display_params_basic(self):
        """Display Parameters data block parsed correctly."""
        payload = bytearray(15)
        # H image size: 6000 tenths of mm = 600.0mm -> 600000 um
        h_tenth_mm = 6000
        payload[0] = h_tenth_mm & 0xFF
        payload[1] = (h_tenth_mm >> 8) & 0xFF
        payload[2] = 0
        payload[3] = 0
        # V image size: 3375 tenths of mm = 337.5mm -> 337500 um
        v_tenth_mm = 3375
        payload[4] = v_tenth_mm & 0xFF
        payload[5] = (v_tenth_mm >> 8) & 0xFF
        payload[6] = 0
        payload[7] = 0
        # H pixel count: 3840
        payload[8] = 3840 & 0xFF
        payload[9] = (3840 >> 8) & 0xFF
        # V pixel count: 2160
        payload[10] = 2160 & 0xFF
        payload[11] = (2160 >> 8) & 0xFF
        # Feature bits
        payload[12] = 0xAB
        # Gamma: 120 -> 1.2 + 1.0 = 2.2
        payload[13] = 120
        # Color depth
        payload[14] = 10

        db = _build_displayid_data_block(0x01, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.display_params is not None
        dp = parsed.display_params
        assert dp.h_image_size_um == 600000
        assert dp.v_image_size_um == 337500
        assert dp.h_pixel_count == 3840
        assert dp.v_pixel_count == 2160
        assert dp.feature_bits == 0xAB
        assert dp.gamma == pytest.approx(2.2)
        assert dp.color_depth == 10
        assert dp.aspect_ratio == "16:9"

    def test_display_params_gamma_none(self):
        """Gamma 0xFF means no gamma info (None)."""
        payload = bytearray(15)
        payload[8] = 1920 & 0xFF
        payload[9] = (1920 >> 8) & 0xFF
        payload[10] = 1080 & 0xFF
        payload[11] = (1080 >> 8) & 0xFF
        payload[13] = 0xFF  # no gamma
        db = _build_displayid_data_block(0x01, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.display_params is not None
        assert parsed.display_params.gamma is None

    def test_display_params_aspect_ratio_16_9(self):
        """Aspect ratio calculation for 1920x1080 -> 16:9."""
        payload = bytearray(15)
        payload[8] = 1920 & 0xFF
        payload[9] = (1920 >> 8) & 0xFF
        payload[10] = 1080 & 0xFF
        payload[11] = (1080 >> 8) & 0xFF
        payload[13] = 0xFF
        db = _build_displayid_data_block(0x01, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)
        assert parsed.display_params is not None
        assert parsed.display_params.aspect_ratio == "16:9"

    def test_display_params_aspect_ratio_ultrawide(self):
        """Aspect ratio calculation for 2560x1080 -> 64:27 (ultrawide)."""
        payload = bytearray(15)
        payload[8] = 2560 & 0xFF
        payload[9] = (2560 >> 8) & 0xFF
        payload[10] = 1080 & 0xFF
        payload[11] = (1080 >> 8) & 0xFF
        payload[13] = 0xFF
        db = _build_displayid_data_block(0x01, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)
        assert parsed.display_params is not None
        assert parsed.display_params.aspect_ratio == "64:27"

    def test_display_params_aspect_ratio_21_9(self):
        """Aspect ratio for 3440x1440 -> 43:18."""
        payload = bytearray(15)
        payload[8] = 3440 & 0xFF
        payload[9] = (3440 >> 8) & 0xFF
        payload[10] = 1440 & 0xFF
        payload[11] = (1440 >> 8) & 0xFF
        payload[13] = 0xFF
        db = _build_displayid_data_block(0x01, 0x00, bytes(payload))
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)
        assert parsed.display_params is not None
        assert parsed.display_params.aspect_ratio == "43:18"

    def test_display_params_too_short(self):
        """Payload shorter than 15 bytes should produce warning and None."""
        payload = b"\x00" * 10  # only 10 bytes, need >= 15
        db = _build_displayid_data_block(0x01, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.display_params is None
        short_warnings = [w for w in parsed.parse_warnings if "too short" in w.lower()]
        assert len(short_warnings) == 1

    def test_display_params_with_product_identity(self):
        """Both product identity and display params in same block."""
        # Product identity
        pi_payload = bytearray(12)
        pi_payload[0] = 0x4C
        pi_payload[1] = 0x2D
        pi_payload[8] = 24
        pi_payload[9:12] = b"TV\x00"
        db_pi = _build_displayid_data_block(0x00, 0x00, bytes(pi_payload))

        # Display params
        dp_payload = bytearray(15)
        dp_payload[8] = 3840 & 0xFF
        dp_payload[9] = (3840 >> 8) & 0xFF
        dp_payload[10] = 2160 & 0xFF
        dp_payload[11] = (2160 >> 8) & 0xFF
        dp_payload[13] = 120  # gamma 2.2
        dp_payload[14] = 8
        db_dp = _build_displayid_data_block(0x01, 0x00, bytes(dp_payload))

        block = _build_displayid_block(data_blocks=[db_pi, db_dp])
        parsed = parse_displayid_block(block)

        assert parsed.product_identity is not None
        assert parsed.product_identity.manufacturer == "SAM"
        assert parsed.product_identity.model_string == "TV"
        assert parsed.display_params is not None
        assert parsed.display_params.aspect_ratio == "16:9"
        assert parsed.display_params.gamma == pytest.approx(2.2)
        assert len(parsed.parse_warnings) == 0


class TestDisplayIdInEdid:
    def test_displayid_coexists_with_cta(self):
        """EDID with both CTA and DisplayID extensions."""
        # Build base block
        base = bytearray(128)
        base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
        base[8] = 0x22  # manufacturer 'A'
        base[9] = 0x0D
        base[18] = 1  # EDID version
        base[19] = 3  # EDID revision
        base[126] = 2  # 2 extension blocks
        base[127] = compute_checksum(bytes(base))

        # Build CTA block
        cta = bytearray(128)
        cta[0] = 0x02
        cta[1] = 0x03
        cta[2] = 0x04  # dtd offset
        cta[127] = compute_checksum(bytes(cta))

        # Build DisplayID block
        did = _build_displayid_block(version=0x13)

        data = bytes(base) + bytes(cta) + did
        edid = parse_edid(data)

        assert edid.cta is not None
        assert edid.displayid is not None
        assert edid.displayid.version_major == 1
        assert edid.displayid.version_minor == 3
        assert len(edid.extra_blocks) == 0

    def test_displayid_in_edid_data(self, lg_g4):
        """LG G4 fixture has a DisplayID block that should be parsed."""
        assert lg_g4.displayid is not None
        assert lg_g4.displayid.raw[0] == 0x70

    def test_edid_with_displayid_round_trip(self):
        """serialize(parse_edid(data)) == data — raw bytes preserved."""
        base = bytearray(128)
        base[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
        base[8] = 0x22
        base[9] = 0x0D
        base[18] = 1
        base[19] = 3
        base[126] = 1  # 1 extension block
        base[127] = compute_checksum(bytes(base))

        did = _build_displayid_block()
        data = bytes(base) + did
        edid = parse_edid(data)

        # Round-trip: reconstruct from raw blocks
        reconstructed = edid.base.raw
        if edid.cta is not None:
            reconstructed += edid.cta.raw
        if edid.displayid is not None:
            reconstructed += edid.displayid.raw
        for eb in edid.extra_blocks:
            reconstructed += eb

        assert edid.displayid is not None
        assert edid.displayid.raw == did
        assert edid.raw == data

    def test_lg_g4_round_trip(self, lg_g4, lg_g4_raw):
        """LG G4 raw data is fully preserved after parsing."""
        assert lg_g4.raw == lg_g4_raw


# ---------------------------------------------------------------------------
# Interface Features (tag 0x05)
# ---------------------------------------------------------------------------

class TestDisplayIdInterfaceFeatures:
    def test_interface_features_displayport(self):
        """Interface Features block with DisplayPort, audio, 8-bit RGB."""
        # byte 0: interface=5 (DP), audio=1 -> 0x15
        # byte 1: RGB depth bits 6:4 = 7 (8-1=7) -> 0x70
        # byte 2: YCbCr444 depth bits 6:4 = 5 (6-1=5) -> 0x50
        # byte 3: YCbCr422 depth bits 6:4 = 3 (4-1=3) -> 0x30
        payload = bytes([0x15, 0x70, 0x50, 0x30])
        db = _build_displayid_data_block(0x05, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.interface_features is not None
        iface = parsed.interface_features
        assert iface.interface_type == "DisplayPort"
        assert iface.audio_support is True
        assert iface.color_depth_rgb == 8
        assert iface.color_depth_ycbcr444 == 6
        assert iface.color_depth_ycbcr422 == 4
        assert iface.raw_payload == payload

    def test_interface_features_hdmi_a_no_audio(self):
        """HDMI-a interface with no audio support."""
        # byte 0: interface=2 (HDMI-a), audio=0 -> 0x02
        # byte 1: RGB depth bits 6:4 = 7 (8-1=7) -> 0x70
        # byte 2: YCbCr444 depth = 0x70
        # byte 3: YCbCr422 depth = 0x70
        payload = bytes([0x02, 0x70, 0x70, 0x70])
        db = _build_displayid_data_block(0x05, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.interface_features is not None
        iface = parsed.interface_features
        assert iface.interface_type == "HDMI-a"
        assert iface.audio_support is False
        assert iface.color_depth_rgb == 8

    def test_interface_features_dvi(self):
        """DVI interface type."""
        payload = bytes([0x01, 0x70, 0x70, 0x70])
        db = _build_displayid_data_block(0x05, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.interface_features is not None
        assert parsed.interface_features.interface_type == "DVI"

    def test_interface_features_reserved_type(self):
        """Reserved interface type code maps to 'reserved'."""
        payload = bytes([0x0A, 0x70, 0x70, 0x70])  # code 10 = reserved
        db = _build_displayid_data_block(0x05, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.interface_features is not None
        assert parsed.interface_features.interface_type == "reserved"

    def test_interface_features_too_short(self):
        """Payload shorter than 4 bytes should produce warning and None."""
        payload = bytes([0x05, 0x70])  # only 2 bytes
        db = _build_displayid_data_block(0x05, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.interface_features is None
        short_warnings = [w for w in parsed.parse_warnings if "too short" in w.lower()]
        assert len(short_warnings) == 1


# ---------------------------------------------------------------------------
# EOTF / Transfer Characteristics (tag 0x0F)
# ---------------------------------------------------------------------------

class TestDisplayIdEotf:
    def test_eotf_basic(self):
        """EOTF block with 3 curves."""
        payload = bytes([0x03, 0xAA, 0xBB, 0xCC, 0xDD])
        db = _build_displayid_data_block(0x0F, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.eotf is not None
        assert parsed.eotf.eotf_count == 3
        assert parsed.eotf.raw_payload == payload

    def test_eotf_zero_curves(self):
        """EOTF block with 0 curves is valid."""
        payload = bytes([0x00])
        db = _build_displayid_data_block(0x0F, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.eotf is not None
        assert parsed.eotf.eotf_count == 0

    def test_eotf_too_short(self):
        """Empty payload should produce warning and None."""
        payload = b""
        db = _build_displayid_data_block(0x0F, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert parsed.eotf is None
        short_warnings = [w for w in parsed.parse_warnings if "too short" in w.lower()]
        assert len(short_warnings) == 1


# ---------------------------------------------------------------------------
# Type II Enumerated Timings (tag 0x07)
# ---------------------------------------------------------------------------

class TestDisplayIdTypeIITimings:
    def test_type_ii_known_timings(self):
        """Type II block with known DMT timing codes."""
        # 0x01 = 640x480@60, 0x3A = 1920x1080@60
        payload = bytes([0x01, 0x00, 0x3A, 0x00])
        db = _build_displayid_data_block(0x07, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 2
        t0 = parsed.enumerated_timings[0]
        assert t0.timing_type == "Type II"
        assert t0.h_active == 640
        assert t0.v_active == 480
        assert t0.refresh_rate == 60.0
        assert "640x480" in t0.description

        t1 = parsed.enumerated_timings[1]
        assert t1.h_active == 1920
        assert t1.v_active == 1080
        assert t1.refresh_rate == 60.0

    def test_type_ii_unknown_code(self):
        """Unknown DMT code produces entry with zero dimensions."""
        payload = bytes([0xFF, 0x00])
        db = _build_displayid_data_block(0x07, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1
        t = parsed.enumerated_timings[0]
        assert t.h_active == 0
        assert t.v_active == 0
        assert "unknown" in t.description.lower()

    def test_type_ii_all_known_codes(self):
        """All defined DMT codes parse correctly."""
        codes_and_expected = [
            (0x01, 640, 480),
            (0x04, 800, 600),
            (0x09, 1024, 768),
            (0x10, 1280, 1024),
            (0x17, 1280, 768),
            (0x23, 1920, 1200),
            (0x3A, 1920, 1080),
        ]
        payload = b""
        for code, _, _ in codes_and_expected:
            payload += bytes([code, 0x00])
        db = _build_displayid_data_block(0x07, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == len(codes_and_expected)
        for i, (_, h, v) in enumerate(codes_and_expected):
            assert parsed.enumerated_timings[i].h_active == h
            assert parsed.enumerated_timings[i].v_active == v

    def test_type_ii_odd_payload_length(self):
        """Odd-length payload: trailing byte is ignored."""
        # 3 bytes = 1 complete entry + 1 trailing byte
        payload = bytes([0x01, 0x00, 0xFF])
        db = _build_displayid_data_block(0x07, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1


# ---------------------------------------------------------------------------
# Type III / IV CVT Timings (tags 0x08 / 0x09)
# ---------------------------------------------------------------------------

class TestDisplayIdCvtTimings:
    def test_type_iii_16_9_1920x1080_at_60(self):
        """Type III CVT timing: 1920x1080@60 (16:9)."""
        # h_active = (b0 + 1) * 8 = 1920 -> b0 = 239
        # aspect 16:9 = code 3 -> b1 bits 7:4 = 3
        # refresh = 60 -> b1 bits 3:0 = 0, b2 = 60
        b0 = 239
        b1 = (3 << 4) | 0  # aspect 16:9, refresh high nibble = 0
        b2 = 60            # refresh low byte
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1
        t = parsed.enumerated_timings[0]
        assert t.timing_type == "Type III"
        assert t.h_active == 1920
        assert t.v_active == 1080
        assert t.refresh_rate == 60.0
        assert "CVT" in t.description

    def test_type_iii_16_10_1920x1200(self):
        """Type III CVT timing: 1920x1200@60 (16:10)."""
        b0 = 239  # (239+1)*8 = 1920
        b1 = (0 << 4) | 0  # aspect 16:10, refresh high = 0
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1
        t = parsed.enumerated_timings[0]
        assert t.h_active == 1920
        assert t.v_active == 1200  # 1920 * 10 / 16 = 1200

    def test_type_iii_4_3(self):
        """Type III CVT timing with 4:3 aspect ratio."""
        b0 = 127  # (127+1)*8 = 1024
        b1 = (1 << 4) | 0  # aspect 4:3
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        t = parsed.enumerated_timings[0]
        assert t.h_active == 1024
        assert t.v_active == 768  # 1024 * 3 / 4

    def test_type_iii_5_4(self):
        """Type III CVT timing with 5:4 aspect ratio."""
        b0 = 159  # (159+1)*8 = 1280
        b1 = (2 << 4) | 0  # aspect 5:4
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        t = parsed.enumerated_timings[0]
        assert t.h_active == 1280
        assert t.v_active == 1024  # 1280 * 4 / 5

    def test_type_iv_timing(self):
        """Type IV uses the same CVT format, different timing_type label."""
        b0 = 239
        b1 = (3 << 4) | 0
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x09, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1
        t = parsed.enumerated_timings[0]
        assert t.timing_type == "Type IV"
        assert t.h_active == 1920
        assert t.v_active == 1080

    def test_cvt_unknown_aspect_ratio(self):
        """Unknown aspect ratio code produces v_active=0."""
        b0 = 239
        b1 = (0x0F << 4) | 0  # aspect code 15 = unknown
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        t = parsed.enumerated_timings[0]
        assert t.v_active == 0
        assert "unknown" in t.description.lower()

    def test_cvt_multiple_entries(self):
        """Multiple CVT entries in one block."""
        entry1 = bytes([239, (3 << 4), 60])   # 1920x1080@60
        entry2 = bytes([127, (1 << 4), 75])   # 1024x768@75
        payload = entry1 + entry2
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 2
        assert parsed.enumerated_timings[0].h_active == 1920
        assert parsed.enumerated_timings[1].h_active == 1024
        assert parsed.enumerated_timings[1].refresh_rate == 75.0

    def test_cvt_trailing_bytes_ignored(self):
        """Trailing bytes that don't form a complete 3-byte entry are ignored."""
        entry = bytes([239, (3 << 4), 60])
        payload = entry + bytes([0xAA, 0xBB])  # 2 trailing
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        assert len(parsed.enumerated_timings) == 1

    def test_cvt_15_9_aspect(self):
        """Type III CVT timing with 15:9 aspect ratio."""
        b0 = 239  # (239+1)*8 = 1920
        b1 = (4 << 4) | 0  # aspect 15:9
        b2 = 60
        payload = bytes([b0, b1, b2])
        db = _build_displayid_data_block(0x08, 0x00, payload)
        block = _build_displayid_block(data_blocks=[db])
        parsed = parse_displayid_block(block)

        t = parsed.enumerated_timings[0]
        assert t.h_active == 1920
        assert t.v_active == 1152  # 1920 * 9 / 15
