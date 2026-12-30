"""Tests for DisplayID extension block parsing."""

import json

import pytest

from edid_wizard.format import format_displayid
from edid_wizard.parser import (
    compute_checksum,
    parse_displayid_block,
    parse_edid,
)
from tests.test_displayid_records import _document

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
        product_id_payload = b"SAM" + bytes(6) + b"\xff\x18\x01X"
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

    def test_parse_displayid_section_checksum_invalid_raises(self):
        """Corrupt DisplayID section checksum must raise ValueError (P3.4 strict)."""
        block = bytearray(_build_displayid_block())
        # Corrupt a byte in the section to break section checksum
        # but fix EDID checksum so the section error is what raises.
        block[5] ^= 0x01
        block[127] = compute_checksum(bytes(block))
        with pytest.raises(ValueError, match="DisplayID block checksum invalid"):
            parse_displayid_block(bytes(block))

    def test_parse_displayid_edid_checksum_invalid_raises(self):
        """Corrupt EDID extension checksum must raise ValueError (P3.4 strict)."""
        block = bytearray(_build_displayid_block())
        block[127] ^= 0xFF
        with pytest.raises(ValueError, match="DisplayID block checksum invalid"):
            parse_displayid_block(bytes(block))

    def test_parse_displayid_section_checksum_error_cites_expected_byte(self):
        """Error message must report the exact replacement checksum byte and sum mod 256."""
        block = bytearray(_build_displayid_block())
        block[5] ^= 0x01
        block[127] = compute_checksum(bytes(block))
        end = 5 + block[2]
        expected_byte = (256 - sum(block[1:end])) & 0xFF
        remainder = sum(block[1:end + 1]) & 0xFF
        with pytest.raises(ValueError) as exc_info:
            parse_displayid_block(bytes(block))
        msg = str(exc_info.value)
        assert f"stored=0x{block[end]:02X}" in msg
        assert f"expected=0x{expected_byte:02X}" in msg
        assert f"computed=0x{expected_byte:02X}" in msg
        assert f"sum mod 256 = {remainder}" in msg
        assert "expected 0 mod 256" in msg

    def test_parse_displayid_oversize_length_raises(self):
        """Section length > 121 must raise ValueError (corrupt extension)."""
        block = bytearray(_build_displayid_block())
        block[2] = 200  # impossible length
        block[127] = compute_checksum(bytes(block))
        with pytest.raises(ValueError, match="exceeds maximum 121"):
            parse_displayid_block(bytes(block))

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
        """Data block that extends beyond available space must fail framing validation."""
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
        with pytest.raises(ValueError, match="truncated"):
            parse_displayid_block(bytes(block))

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


def _record(tag, payload, revision=0, *, version=None):
    if version is None:
        version = 0x20 if 0x20 <= tag <= 0x2E else 0x13
    record = _build_displayid_data_block(tag, revision, payload)
    return parse_displayid_block(_build_displayid_block(version=version, data_blocks=[record]))


class TestDisplayIdProductIdentity:
    @pytest.mark.parametrize("manufacturer", [b"AAA", b"SAM", b"DEL", b"LGD", b"ZZZ"])
    def test_literal_three_letter_vendor(self, manufacturer):
        raw = manufacturer + bytes.fromhex("3412 78563412 36 18 07") + b"Panel  "
        product = _record(0, raw).product_identity
        assert product.manufacturer == manufacturer.decode("ascii")
        assert product.product_code == 0x1234 and product.serial_number == 0x12345678
        assert product.week == 54 and product.model_year == 2024 and not product.is_model_year
        assert product.model_string == "Panel  "

    def test_oui_and_model_year(self):
        raw = bytes.fromhex("001234 cdab 01020304 ff 19 04") + b"Test"
        product = _record(0x20, raw).product_identity
        assert product.manufacturer == "00-12-34"
        assert product.serial_number == 0x04030201 and product.product_code == 0xABCD
        assert product.is_model_year and product.model_year == 2025 and product.model_string == "Test"

    @pytest.mark.parametrize("size", [1, 8, 9, 10, 11])
    def test_truncated_identity_is_not_decoded(self, size):
        parsed = _record(0, b"DEL"[:size].ljust(size, b"\0"))
        assert parsed.product_identity is None and parsed.parse_warnings

    def test_minimum_identity(self):
        product = _record(0, b"DEL" + bytes(9)).product_identity
        assert product.model_string == "" and product.week == 0 and product.model_year == 2000

    def test_declared_length_not_null_termination(self):
        raw = b"DEL" + bytes(8) + b"\x03ABCignored"
        assert _record(0, raw).product_identity.model_string == "ABC"
        assert _record(0, raw[:14]).product_identity is None


class TestDisplayIdDisplayParams:
    @pytest.mark.parametrize("gamma,expected", [(0, 1.0), (120, 2.20), (254, 3.54), (255, None)])
    def test_size_counts_transfer_and_depth_are_independent(self, gamma, expected):
        data = bytes.fromhex("7017 2f0d 8007 3804 85") + bytes([gamma, 78, 0xB9])
        parsed = _record(1, data)
        params = parsed.display_params
        assert params.h_image_size_um == 600000 and params.v_image_size_um == 337500
        assert (params.h_pixel_count, params.v_pixel_count) == (1920, 1080)
        assert params.feature_bits == 0x85 and params.gamma == expected
        assert params.color_depth == 12 and params.native_color_depth == 10
        assert params.aspect_ratio == 1.78

    @pytest.mark.parametrize("ratio", [0, 33, 78, 133, 255])
    def test_aspect_is_an_encoded_decimal_not_inferred_from_pixels(self, ratio):
        data = bytes.fromhex("0000 0000 8007 3804 00 ff") + bytes([ratio, 0])
        assert _record(1, data).display_params.aspect_ratio == (100 + ratio) / 100

    @pytest.mark.parametrize("flags,unit", [(0, 100), (0x80, 1000), (0x81, 1000)])
    def test_v2_sizes_and_luminance(self, flags, unit):
        raw = bytes.fromhex("5802 5001 000f 7008 40") + bytes(12) + bytes.fromhex("4056 005c 0080 22 78")
        params = _record(0x21, raw, flags).display_params
        assert params.h_image_size_um == 600 * unit and params.v_image_size_um == 336 * unit
        assert params.h_pixel_count == 3840 and params.v_pixel_count == 2160
        assert params.gamma == 2.2 and params.aspect_ratio is None
        assert params.native_color_depth == 8 and params.technology == 2
        assert params.max_luminance == 100 and params.peak_luminance == 256 and params.min_luminance is None

    @pytest.mark.parametrize("tag,length", [(1, 11), (1, 13), (0x21, 28), (0x21, 30)])
    def test_wrong_length_is_not_decoded(self, tag, length):
        parsed = _record(tag, bytes(length))
        assert parsed.display_params is None and parsed.parse_warnings

    def test_parameters_coexist_with_product(self):
        parsed = parse_displayid_block(_build_displayid_block(data_blocks=[
            _build_displayid_data_block(0, 0, b"DEL" + bytes(9)), _build_displayid_data_block(1, 0, bytes(12)),
        ]))
        assert parsed.product_identity.manufacturer == "DEL"
        assert parsed.display_params.color_depth == 1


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


class TestDisplayIdInterface:
    @pytest.mark.parametrize("byte,name", [(0xA4, "DisplayPort"), (0x72, "HDMI-A"), (0x41, "DVI-D"), (0xC0, None)])
    def test_interface_tag_and_depth_masks(self, byte, name):
        raw = bytes([byte, 0x14, 0b110, 0b1010, 0b11]) + bytes(5)
        parsed = _record(0x0F, raw)
        interface = parsed.interface_features
        assert interface.interface_type == name and interface.links == byte & 15
        assert interface.interface_version == "1.4"
        assert interface.audio_support is None and parsed.eotf is None
        assert interface.rgb == (8, 10) and interface.color_depth_rgb == 10
        assert interface.ycbcr444 == (8, 12) and interface.ycbcr422 == (8, 10)

    def test_display_interface_features_v2(self):
        raw = bytes.fromhex("07 03 03 06 04 80 05 00 02 65 21")
        interface = _record(0x26, raw).interface_features
        assert interface.interface_type is None and interface.audio_support
        assert interface.ycbcr420 == (10, 12)
        assert interface.minimum_420_khz == 297000
        assert interface.color_combinations == (0x65, 0x21)

    @pytest.mark.parametrize("tag,raw", [(0x0F, bytes(8)), (0x26, bytes(8)), (0x26, bytes(8) + b"\x01")])
    def test_truncated_interface(self, tag, raw):
        block = _record(tag, raw)
        assert block.interface_features is None and block.parse_warnings


class TestDisplayIdEotf:
    def test_single_transfer_keeps_label_and_distinguishes_zero_from_implicit_white(self):
        for payload, message in (("80 02 00", "Sampled · 1 curve"), ("80 01", "No supported transfer data")):
            row = _build_displayid_data_block(0x0E, 0x11, bytes.fromhex(payload))
            fields = format_displayid(_document(_build_displayid_block(data_blocks=[row])))
            assert fields["DID Transfer Curves"] == f"Transfer ID 1 · {message} · Payload {payload}"

    def test_transfer_inspection_preserves_physical_order_and_opaque_rows(self, tmp_path, capsys):
        from edid_wizard import cli

        rows = [
            _build_displayid_data_block(0x0E, 0x11, bytes.fromhex("80 02 00")),
            _build_displayid_data_block(0x0B, 0, b"Panel"),
            _build_displayid_data_block(0x0E, 0x21, bytes.fromhex("80 01")),
            _build_displayid_data_block(0x0E, 0x32, bytes.fromhex("80 02 11")),
            _build_displayid_data_block(0x0E, 0x41, bytes.fromhex("a0 05 00 01 02 03 78")),
        ]
        source = _document(_build_displayid_block(data_blocks=rows))
        path = tmp_path / "transfer.bin"
        path.write_bytes(source.raw)
        expected = {
            0: "Transfer ID 1 · Sampled · 1 curve · Payload 80 02 00",
            2: "Transfer ID 2 · No supported transfer data · Payload 80 01",
            3: "Undecoded header 0x32 · No supported transfer data · Payload 80 02 11",
            4: "Transfer ID 4 · Parametric · 1 curve · Payload A0 05 00 01 02 03 78",
        }
        assert cli.main(["inspect", str(path)]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert [line.strip() for line in lines if line.strip().startswith("Transfer Curves")] == [
            f"Transfer Curves · Record {i}: {summary}" for i, summary in expected.items()
        ]
        assert cli.main(["inspect", str(path), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert [(key, value) for key, value in data["fields"].items() if key.startswith("DID Transfer Curves")] == [
            (f"DID Transfer Curves · Record {i}", summary) for i, summary in expected.items()
        ]
        ext, = data["extensions"]
        assert {r["index"]: r["summary"] for r in ext["records"] if r["tag"] == 0x0E} == expected
        decoded = ext["decoded"]
        assert [(item["record_index"], item["has_transfer_data"]) for item in decoded["eotfs"]] == [
            (0, True), (2, False), (4, True),
        ]
        assert decoded["eotf"] == decoded["eotfs"][-1]

    @pytest.mark.parametrize("payload,curves", [
        (b"\x00", ()), (b"\x80\x03\x22\x33", (b"\x22\x33",)),
        (b"\x40\x02\x41\x02\x42", (b"A", b"B")),
        (b"\x20\x05abcde", (b"abcde",)),
    ])
    def test_bounded_transfer_curve_count(self, payload, curves):
        result = _record(0x0E, payload, 0x31).eotf
        assert result.transfer_id == 3 and result.raw_payload == payload
        assert result.curves == curves and result.eotf_count == len(curves)

    @pytest.mark.parametrize("payload", [b"", b"\x00\x00", b"\x00\x05A", b"\x20\x04abcd"])
    def test_incomplete_curve_rejected(self, payload):
        result = _record(0x0E, payload, 1)
        assert result.eotf is None and result.parse_warnings


class TestDisplayIdTimings:
    def test_type_ii_is_an_eleven_byte_detailed_record(self):
        raw = bytes.fromhex("013a00 8c ef 44 a5 3704 2c 34")
        entry = _record(4, raw).enumerated_timings[0]
        assert entry.timing_type == "Type II" and entry.preferred
        assert (entry.h_active, entry.v_active) == (1920, 1080)
        assert entry.pixel_clock_khz == 148500
        assert entry.sync == (88, 48, 4, 5, 1, 1)

    @pytest.mark.parametrize("code,w,h", [
        (0, 1024, 1024), (1, 1280, 1024), (2, 1024, 768),
        (3, 1280, 768), (4, 1920, 1080), (5, 1920, 1200),
    ])
    def test_type_iii_short_formula(self, code, w, h):
        block = _record(5, bytes([0x90 | code, w // 8 - 1, 59]))
        entry = block.enumerated_timings[0]
        assert block.interface_features is None
        assert entry.preferred and entry.timing_type == "Type III"
        assert (entry.h_active, entry.v_active, entry.nominal_hz) == (w, h, 60)

    def test_type_iii_preserves_multiple_records(self):
        entries = _record(5, bytes.fromhex("04 ef 3b 05 ef 4a")).enumerated_timings
        assert [(t.v_active, t.nominal_hz) for t in entries] == [(1080, 60), (1200, 75)]

    def test_type_iv_uses_family_in_flags(self):
        timing = _record(6, b"\x10", 0x41).enumerated_timings[0]
        assert timing.timing_type == "Type IV" and timing.code == 16
        assert (timing.h_active, timing.v_active) == (1920, 1080)

    @pytest.mark.parametrize("tag,raw", [(4, bytes(10)), (5, bytes(2)), (5, bytes(4)), (5, b"\x0f\xef\x3b")])
    def test_invalid_or_incomplete_timing_is_not_invented(self, tag, raw):
        block = _record(tag, raw)
        assert not block.enumerated_timings and block.parse_warnings

    @pytest.mark.parametrize("tag,packet,slots", [
        (7, bytes.fromhex("08 80"), [(3, 4), (15, 16)]), (8, bytes.fromhex("01 80"), [(0, 1), (15, 16)]),
    ])
    def test_dmt_and_cta_bitmaps_are_lsb_first(self, tag, packet, slots):
        block = _record(tag, packet)
        assert [(t.slot, t.code) for t in block.enumerated_timings] == slots
        assert block.code_lists[0].codes == [code for _, code in slots]

    def test_range_tag_is_not_a_cvt_timing(self):
        block = _record(9, bytes.fromhex("000000 013a00 1e50 4000 3078 0a00 60"))
        limits = block.timing_ranges[0]
        assert not block.enumerated_timings
        assert limits.min_clock_khz == 10 and limits.max_clock_khz == 148500
        assert (limits.min_hz, limits.max_hz, limits.min_h_blank, limits.min_v_blank) == (48, 120, 64, 10)


class TestDisplayIdReadableDiagnostics:
    """D2.34: DisplayID diagnostics include record names, field names, and bounds."""

    def test_record_warnings_include_human_names(self):
        parsed = _record(0x26, bytes(4))
        assert any("Display interface features (DisplayID 0x26)" in w for w in parsed.parse_warnings)

        bad_tile = bytearray(22)
        bad_tile[0] = 0x80
        bad_tile[1] = 0x00  # 1x1
        bad_tile[2] = 0x10  # col=1, row=0 (outside 1x1)
        parsed_tile = _record(0x28, bytes(bad_tile))
        assert any("Tiled display (DisplayID 0x28)" in w and "(1, 0) outside grid (1×1)" in w
                   for w in parsed_tile.parse_warnings)

        bad_range = _record(0x25, bytes.fromhex("ff0000 000000 50 30 00"))
        assert any("Dynamic timing range (DisplayID 0x25)" in w and "kHz" in w and "Hz" in w
                   for w in bad_range.parse_warnings)

        bad_adaptive = _record(0x2B, bytes.fromhex("08 00 78 30 00 00"))
        assert any("reserved" in w.lower() and "0x08" in w for w in bad_adaptive.parse_warnings)

        bad_dp = _record(0x7E, bytes.fromhex("3a 02 92 01"))
        assert any("Vendor data (DisplayID 0x7E)" in w and "expected 5 or 7" in w
                   for w in bad_dp.parse_warnings)

    def test_color_issues_name_color_space_and_native_gamma(self):
        from edid_wizard.parser.displayid import displayid_color_issues

        section = _record(0x26, bytes.fromhex("00 00 00 00 00 00 00 00 01 67"))
        issues = list(displayid_color_issues((section,)))
        assert any("DisplayID EOTF 7 requires a native gamma" in issue and "BT.2020 / Native gamma" in issue
                   for issue in issues)
