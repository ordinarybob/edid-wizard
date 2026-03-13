"""Tests for CTA-861 extension block parsing (VSDBs, VRR, TMDS cross-check)."""


from edid_wizard.parser import (
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_VSDB,
    CtaBlock,
    compute_checksum,
    parse_cta_block,
    resolve_vic,
)
from edid_wizard.parser.cta import _VIC_TABLE


class TestCtaParsing:
    def test_cta_present(self, lg_g4):
        assert lg_g4.cta is not None

    def test_cta_revision(self, lg_g4):
        assert lg_g4.cta.revision == 3

    def test_hf_vsdb_present(self, lg_g4):
        assert lg_g4.cta.hf_vsdb is not None

    def test_hf_vsdb_version(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.version == 1

    def test_hf_vsdb_max_frl_rate(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.max_frl_rate == 5

    def test_hf_vsdb_vrr_min(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.vrr_min_hz == 40

    def test_hf_vsdb_vrr_max(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.vrr_max_hz == 144

    def test_hf_vsdb_dsc(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.dsc_1p2 is True

    def test_hf_vsdb_scdc(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.scdc_present is True

    def test_hf_vsdb_max_tmds_char_rate(self, lg_g4):
        assert lg_g4.cta.hf_vsdb.max_tmds_character_rate_mhz == 600

    def test_hdmi_vsdb_present(self, lg_g4):
        assert lg_g4.cta.hdmi_vsdb is not None

    def test_hdmi_vsdb_max_tmds(self, lg_g4):
        assert lg_g4.cta.hdmi_vsdb.max_tmds_clock_mhz == 340

    def test_extra_blocks(self, lg_g4):
        # Block 1 = block map (0xF0) -> 1 extra block
        # Block 3 = DisplayID (0x70) -> now parsed as displayid
        assert len(lg_g4.extra_blocks) == 1


class TestOtherVsdbs:
    def test_other_vsdbs_empty_by_default(self):
        cta = CtaBlock(raw=b"\x00" * 128, revision=3)
        assert cta.other_vsdbs == []

    def test_fixture_no_unrecognized_vsdbs(self, lg_g4):
        assert len(lg_g4.cta.other_vsdbs) == 0

    def test_unrecognized_vsdb_captured(self):
        block = bytearray(128)
        block[0] = 0x02  # CTA tag
        block[1] = 0x03  # revision
        block[2] = 0x0A  # DTD offset
        block[3] = 0x00  # native DTDs
        block[4] = 0x65  # VSDB header: tag=3, length=5
        block[5] = 0xAA  # fake OUI byte 0
        block[6] = 0xBB  # fake OUI byte 1
        block[7] = 0xCC  # fake OUI byte 2
        block[8] = 0xDD  # data byte 0
        block[9] = 0xEE  # data byte 1
        block[127] = compute_checksum(bytes(block))

        cta = parse_cta_block(bytes(block))

        assert len(cta.other_vsdbs) == 1
        assert cta.other_vsdbs[0] == bytes([0xAA, 0xBB, 0xCC, 0xDD, 0xEE])
        assert len(cta.parse_warnings) == 1
        assert "Unrecognized VSDB" in cta.parse_warnings[0]
        assert "aabbcc" in cta.parse_warnings[0]
        assert "5 bytes" in cta.parse_warnings[0]


# ---------------------------------------------------------------------------
# Helpers for building synthetic CTA blocks
# ---------------------------------------------------------------------------

def _build_hf_vsdb_payload(
    *,
    vrr_min_hz=0,
    vrr_max_hz=0,
    max_tmds_rate_mhz=0,
    max_frl_rate=0,
    version=1,
    scdc_present=False,
    vrr_enabled=False,
    dsc_1p2=False,
):
    """Build a 10-byte HF-VSDB payload (OUI + 7 data bytes)."""
    payload = bytearray(10)
    payload[0:3] = OUI_HF_VSDB
    payload[3] = version
    payload[4] = max_tmds_rate_mhz // 5
    payload[5] = 0x80 if scdc_present else 0x00
    payload[6] = (max_frl_rate & 0x0F) << 4
    payload[7] = 0x01 if vrr_enabled else 0x00
    vrr_max_high = (vrr_max_hz >> 8) & 0x03
    payload[8] = (vrr_min_hz & 0x3F) | (vrr_max_high << 6)
    payload[9] = vrr_max_hz & 0xFF
    return bytes(payload)


def _build_hdmi_vsdb_payload(*, max_tmds_clock_mhz=0, source_addr="0.0.0.0"):
    """Build a 7-byte HDMI VSDB payload (OUI + phys addr + flags + TMDS)."""
    payload = bytearray(7)
    payload[0:3] = OUI_HDMI
    parts = [int(x) for x in source_addr.split(".")]
    payload[3] = (parts[0] << 4) | parts[1]
    payload[4] = (parts[2] << 4) | parts[3]
    payload[6] = max_tmds_clock_mhz // 5
    return bytes(payload)


def _build_cta_block_with_hf_vsdb(hf_vsdb_payload, hdmi_vsdb_payload=None):
    """Build a 128-byte CTA block containing the given VSDB payloads."""
    block = bytearray(128)
    block[0] = 0x02
    block[1] = 0x03
    block[3] = 0x00
    pos = 4
    if hdmi_vsdb_payload is not None:
        length = len(hdmi_vsdb_payload)
        block[pos] = (TAG_VSDB << 5) | length
        block[pos + 1:pos + 1 + length] = hdmi_vsdb_payload
        pos += 1 + length
    length = len(hf_vsdb_payload)
    block[pos] = (TAG_VSDB << 5) | length
    block[pos + 1:pos + 1 + length] = hf_vsdb_payload
    pos += 1 + length
    block[2] = pos
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


class TestVrrValidation:
    def test_vrr_min_greater_than_max(self):
        payload = _build_hf_vsdb_payload(vrr_min_hz=50, vrr_max_hz=30)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        vrr_warnings = [w for w in cta.parse_warnings if "VRR range invalid" in w]
        assert len(vrr_warnings) == 1
        assert "min (50 Hz) > max (30 Hz)" in vrr_warnings[0]

    def test_vrr_min_below_recommended(self):
        payload = _build_hf_vsdb_payload(vrr_min_hz=10, vrr_max_hz=144)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        vrr_warnings = [w for w in cta.parse_warnings if "VRR min" in w]
        assert len(vrr_warnings) == 1
        assert "10 Hz" in vrr_warnings[0]

    def test_vrr_max_above_recommended(self):
        payload = _build_hf_vsdb_payload(vrr_min_hz=40, vrr_max_hz=500)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        vrr_warnings = [w for w in cta.parse_warnings if "VRR max" in w]
        assert len(vrr_warnings) == 1
        assert "500 Hz" in vrr_warnings[0]

    def test_vrr_valid_no_warnings(self, lg_g4):
        vrr_warnings = [w for w in lg_g4.cta.parse_warnings if "VRR" in w]
        assert len(vrr_warnings) == 0


class TestTmdsCrosscheck:
    def test_tmds_consistent(self, lg_g4):
        tmds_warnings = [w for w in lg_g4.cta.parse_warnings if "TMDS rate inconsistency" in w]
        assert len(tmds_warnings) == 0

    def test_tmds_inconsistent(self):
        hf_payload = _build_hf_vsdb_payload(vrr_min_hz=40, vrr_max_hz=144, max_tmds_rate_mhz=150)
        hdmi_payload = _build_hdmi_vsdb_payload(max_tmds_clock_mhz=340)
        block = _build_cta_block_with_hf_vsdb(hf_payload, hdmi_payload)
        cta = parse_cta_block(block)
        tmds_warnings = [w for w in cta.parse_warnings if "TMDS rate inconsistency" in w]
        assert len(tmds_warnings) == 1
        assert "150 MHz" in tmds_warnings[0]
        assert "340 MHz" in tmds_warnings[0]


# ---------------------------------------------------------------------------
# Helpers for building synthetic CTA blocks with new data block types
# ---------------------------------------------------------------------------

def _build_cta_block_with_data_blocks(*data_blocks):
    """Build a 128-byte CTA block from a list of (tag, payload) tuples.

    Each tuple is (tag, payload_bytes).  For extended tags, use tag=7
    and include the extended tag byte as first byte of payload.
    """
    block = bytearray(128)
    block[0] = 0x02  # CTA tag
    block[1] = 0x03  # revision
    block[3] = 0x00  # native DTDs
    pos = 4
    for tag, payload in data_blocks:
        length = len(payload)
        block[pos] = (tag << 5) | length
        block[pos + 1:pos + 1 + length] = payload
        pos += 1 + length
    block[2] = pos  # DTD offset
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


# ---------------------------------------------------------------------------
# Video Data Block tests
# ---------------------------------------------------------------------------

class TestVideoDataBlock:
    def test_fixture_has_video_data(self, lg_g4):
        assert len(lg_g4.cta.video_data_block) > 0

    def test_fixture_vic_count(self, lg_g4):
        assert len(lg_g4.cta.video_data_block) == 29

    def test_fixture_first_vic(self, lg_g4):
        assert lg_g4.cta.video_data_block[0].vic == 97

    def test_synthetic_vdb(self):
        # VICs: 16 (1080p60), 4 (720p60), 31 (1080p50)
        payload = bytes([16, 4, 31])
        block = _build_cta_block_with_data_blocks((2, payload))
        cta = parse_cta_block(block)
        assert len(cta.video_data_block) == 3
        assert cta.video_data_block[0].vic == 16
        assert cta.video_data_block[1].vic == 4
        assert cta.video_data_block[2].vic == 31

    def test_native_flag(self):
        # VIC 16 with native flag set = 0x90
        payload = bytes([0x90, 0x04])
        block = _build_cta_block_with_data_blocks((2, payload))
        cta = parse_cta_block(block)
        assert cta.video_data_block[0].vic == 16
        assert cta.video_data_block[0].native is True
        assert cta.video_data_block[1].vic == 4
        assert cta.video_data_block[1].native is False


# ---------------------------------------------------------------------------
# HDR Static Metadata tests
# ---------------------------------------------------------------------------

class TestHdrStaticMetadata:
    def test_fixture_hdr_present(self, lg_g4):
        assert lg_g4.cta.hdr_static is not None

    def test_fixture_eotf_pq(self, lg_g4):
        assert lg_g4.cta.hdr_static.eotf_pq is True

    def test_fixture_eotf_hlg(self, lg_g4):
        assert lg_g4.cta.hdr_static.eotf_hlg is True

    def test_fixture_eotf_sdr(self, lg_g4):
        assert lg_g4.cta.hdr_static.eotf_sdr is True

    def test_fixture_static_metadata_type1(self, lg_g4):
        assert lg_g4.cta.hdr_static.static_metadata_type1 is True

    def test_synthetic_hdr(self):
        # Extended tag 0x06, EOTF=0x05 (SDR + PQ), SMDT=0x01
        ext_payload = bytes([0x06, 0x05, 0x01])
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        assert cta.hdr_static is not None
        assert cta.hdr_static.eotf_sdr is True
        assert cta.hdr_static.eotf_hdr is False
        assert cta.hdr_static.eotf_pq is True
        assert cta.hdr_static.eotf_hlg is False
        assert cta.hdr_static.static_metadata_type1 is True
        assert cta.hdr_static.max_luminance is None


# ---------------------------------------------------------------------------
# Colorimetry Data tests
# ---------------------------------------------------------------------------

class TestColorimetryData:
    def test_fixture_colorimetry_present(self, lg_g4):
        assert lg_g4.cta.colorimetry is not None

    def test_fixture_bt2020_rgb(self, lg_g4):
        assert lg_g4.cta.colorimetry.bt2020_rgb is True

    def test_fixture_bt2020_ycc(self, lg_g4):
        assert lg_g4.cta.colorimetry.bt2020_ycc is True

    def test_synthetic_colorimetry(self):
        # Extended tag 0x05, byte0=0xC0 (BT2020RGB+BT2020YCC), byte1=0x80 (DCI-P3)
        ext_payload = bytes([0x05, 0xC0, 0x80])
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        assert cta.colorimetry is not None
        assert cta.colorimetry.bt2020_rgb is True
        assert cta.colorimetry.bt2020_ycc is True
        assert cta.colorimetry.dci_p3 is True


# ---------------------------------------------------------------------------
# Audio Data Block tests
# ---------------------------------------------------------------------------

class TestAudioDataBlock:
    def test_fixture_audio_present(self, lg_g4):
        assert len(lg_g4.cta.audio_data_block) > 0

    def test_fixture_audio_count(self, lg_g4):
        assert len(lg_g4.cta.audio_data_block) == 6

    def test_fixture_lpcm(self, lg_g4):
        lpcm = lg_g4.cta.audio_data_block[0]
        assert lpcm.format_code == 1
        assert lpcm.max_channels == 8
        assert 192 in lpcm.sample_rates_khz

    def test_synthetic_audio(self):
        # LPCM, 2ch, 48kHz only, 16-bit
        sad = bytes([0x09, 0x04, 0x01])  # format_code=1, channels=2, 48kHz
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        assert len(cta.audio_data_block) == 1
        assert cta.audio_data_block[0].format_code == 1
        assert cta.audio_data_block[0].max_channels == 2
        assert cta.audio_data_block[0].sample_rates_khz == [48]


# ---------------------------------------------------------------------------
# Speaker Allocation tests
# ---------------------------------------------------------------------------

class TestSpeakerAllocation:
    def test_fixture_speaker_present(self, lg_g4):
        assert lg_g4.cta.speaker_allocation is not None

    def test_fixture_fl_fr(self, lg_g4):
        assert lg_g4.cta.speaker_allocation.fl_fr is True

    def test_fixture_lfe(self, lg_g4):
        assert lg_g4.cta.speaker_allocation.lfe is True

    def test_fixture_fc(self, lg_g4):
        assert lg_g4.cta.speaker_allocation.fc is True


# ---------------------------------------------------------------------------
# Video Capability tests
# ---------------------------------------------------------------------------

class TestVideoCapability:
    def test_fixture_video_cap_present(self, lg_g4):
        assert lg_g4.cta.video_capability is not None

    def test_fixture_selectable_quantization(self, lg_g4):
        assert lg_g4.cta.video_capability.selectable_ycc_quantization is True
        assert lg_g4.cta.video_capability.selectable_rgb_quantization is True


# ---------------------------------------------------------------------------
# Y420 Capability Map tests
# ---------------------------------------------------------------------------

class TestY420CapabilityMap:
    def test_fixture_y420_present(self, lg_g4):
        assert lg_g4.cta.y420_capability_map is not None

    def test_fixture_y420_indices(self, lg_g4):
        assert lg_g4.cta.y420_capability_map.svd_indices == list(range(8))


# ---------------------------------------------------------------------------
# HDMI VSDB extended fields tests
# ---------------------------------------------------------------------------

class TestHdmiVsdbExtended:
    def test_fixture_source_address(self, lg_g4):
        assert lg_g4.cta.hdmi_vsdb.source_physical_address == "4.0.0.0"

    def test_fixture_dc_flags(self, lg_g4):
        assert lg_g4.cta.hdmi_vsdb.dc_36bit is True
        assert lg_g4.cta.hdmi_vsdb.dc_30bit is True
        assert lg_g4.cta.hdmi_vsdb.dc_y444 is True


# ---------------------------------------------------------------------------
# AMD VSDB tests
# ---------------------------------------------------------------------------

class TestAmdVsdb:
    def test_fixture_amd_present(self, lg_g4):
        assert lg_g4.cta.amd_vsdb is not None

    def test_fixture_amd_version(self, lg_g4):
        assert lg_g4.cta.amd_vsdb.version == 2

    def test_fixture_amd_refresh_range(self, lg_g4):
        assert lg_g4.cta.amd_vsdb.min_refresh_rate_hz == 40
        assert lg_g4.cta.amd_vsdb.max_refresh_rate_hz == 144


# ---------------------------------------------------------------------------
# Dolby Vision VSVDB tests
# ---------------------------------------------------------------------------

class TestDolbyVisionVsdb:
    def test_fixture_dolby_present(self, lg_g4):
        assert lg_g4.cta.dolby_vision_vsdb is not None

    def test_fixture_dolby_version(self, lg_g4):
        assert lg_g4.cta.dolby_vision_vsdb.version == 2


# ---------------------------------------------------------------------------
# Part 1: CTA DTD parsing tests
# ---------------------------------------------------------------------------

class TestCtaDtdParsing:
    def test_fixture_no_dtds(self, lg_g4):
        # LG G4 has dtd_offset=126, so no room for DTDs
        assert lg_g4.cta.detailed_timings == []

    def test_synthetic_dtd(self):
        """Build a CTA block with one DTD in the DTD area."""
        block = bytearray(128)
        block[0] = 0x02  # CTA tag
        block[1] = 0x03  # revision
        block[2] = 4     # DTD offset (no data blocks, DTDs start at byte 4)
        block[3] = 0x00  # native DTDs

        # Build a simple 18-byte DTD at offset 4
        # Pixel clock = 148500 kHz (1080p60) -> value / 10 = 14850 -> 0x3A02
        dtd = bytearray(18)
        pixel_val = 14850  # 148500 kHz / 10
        dtd[0] = pixel_val & 0xFF       # 0x02
        dtd[1] = (pixel_val >> 8) & 0xFF  # 0x3A
        dtd[2] = 0x80   # h_active low = 1920 & 0xFF = 0x80
        dtd[3] = 0x18   # h_blanking low = 280 & 0xFF = 0x18
        dtd[4] = 0x71   # h_active high(4) | h_blanking high(4) = (7<<4)|1
        dtd[5] = 0x38   # v_active low = 1080 & 0xFF = 0x38
        dtd[6] = 0x2D   # v_blanking low = 45 & 0xFF = 0x2D
        dtd[7] = 0x40   # v_active high(4) | v_blanking high(4) = (4<<4)|0
        dtd[8] = 0x58   # h_front_porch low = 88
        dtd[9] = 0x2C   # h_sync_width low = 44
        dtd[10] = 0x45  # v_front_porch(4) | v_sync_width(4) = (4<<4)|5
        dtd[11] = 0x00  # high bits
        dtd[12] = 0x09  # h_image_size_mm low
        dtd[13] = 0x25  # v_image_size_mm low
        dtd[14] = 0x21  # h_image high(4) | v_image high(4)
        dtd[15] = 0x00
        dtd[16] = 0x00
        dtd[17] = 0x06  # sync flags: v_sync_positive=True, h_sync_positive=True

        block[4:22] = dtd
        block[127] = compute_checksum(bytes(block))

        cta = parse_cta_block(bytes(block))
        assert len(cta.detailed_timings) == 1
        assert cta.detailed_timings[0].pixel_clock_khz == 148500
        assert cta.detailed_timings[0].h_active == 1920
        assert cta.detailed_timings[0].v_active == 1080

    def test_multiple_dtds(self):
        """Build a CTA block with two DTDs."""
        block = bytearray(128)
        block[0] = 0x02
        block[1] = 0x03
        block[2] = 4  # DTDs start at byte 4
        block[3] = 0x00

        # DTD 1: 1920x1080
        dtd1 = bytearray(18)
        pixel_val = 14850
        dtd1[0] = pixel_val & 0xFF
        dtd1[1] = (pixel_val >> 8) & 0xFF
        dtd1[2] = 0x80
        dtd1[3] = 0x18
        dtd1[4] = 0x71
        dtd1[5] = 0x38
        dtd1[6] = 0x2D
        dtd1[7] = 0x40
        dtd1[8] = 0x58
        dtd1[9] = 0x2C
        dtd1[10] = 0x45
        dtd1[11] = 0x00
        dtd1[12] = 0x09
        dtd1[13] = 0x25
        dtd1[14] = 0x21
        dtd1[15] = 0x00
        dtd1[16] = 0x00
        dtd1[17] = 0x06

        # DTD 2: 1280x720
        dtd2 = bytearray(18)
        pixel_val2 = 7425  # 74250 kHz / 10
        dtd2[0] = pixel_val2 & 0xFF
        dtd2[1] = (pixel_val2 >> 8) & 0xFF
        dtd2[2] = 0x00  # h_active low = 1280 & 0xFF = 0x00
        dtd2[3] = 0x72  # h_blanking low = 370 & 0xFF = 0x72
        dtd2[4] = 0x51  # h_active high(4) | h_blanking high(4) = (5<<4)|1
        dtd2[5] = 0xD0  # v_active low = 720 & 0xFF = 0xD0
        dtd2[6] = 0x1E  # v_blanking low = 30 & 0xFF = 0x1E
        dtd2[7] = 0x20  # v_active high(4) | v_blanking high(4) = (2<<4)|0
        dtd2[8] = 0x6E  # h_front_porch
        dtd2[9] = 0x28  # h_sync_width
        dtd2[10] = 0x55  # v_front_porch | v_sync_width
        dtd2[11] = 0x00
        dtd2[12] = 0x09
        dtd2[13] = 0x25
        dtd2[14] = 0x21
        dtd2[15] = 0x00
        dtd2[16] = 0x00
        dtd2[17] = 0x06

        block[4:22] = dtd1
        block[22:40] = dtd2
        block[127] = compute_checksum(bytes(block))

        cta = parse_cta_block(bytes(block))
        assert len(cta.detailed_timings) == 2
        assert cta.detailed_timings[0].h_active == 1920
        assert cta.detailed_timings[1].h_active == 1280
        assert cta.detailed_timings[1].v_active == 720

    def test_dtd_stops_at_zero_pixel_clock(self):
        """DTD parsing stops when pixel clock is zero."""
        block = bytearray(128)
        block[0] = 0x02
        block[1] = 0x03
        block[2] = 4
        block[3] = 0x00

        # One valid DTD
        dtd = bytearray(18)
        dtd[0] = 0x01
        dtd[1] = 0x01  # non-zero pixel clock
        dtd[2] = 0x80  # h_active
        dtd[4] = 0x70  # h_active high nibble
        dtd[5] = 0x38
        dtd[7] = 0x40
        block[4:22] = dtd

        # Next 18 bytes are all zeros -> stops
        block[127] = compute_checksum(bytes(block))

        cta = parse_cta_block(bytes(block))
        assert len(cta.detailed_timings) == 1


# ---------------------------------------------------------------------------
# Part 2: VIC resolution lookup tests
# ---------------------------------------------------------------------------

class TestVicResolution:
    def test_vic_1_640x480(self):
        r = resolve_vic(1)
        assert r is not None
        assert r.width == 640
        assert r.height == 480
        assert r.refresh_hz == 60.0
        assert r.interlaced is False

    def test_vic_5_1080i(self):
        r = resolve_vic(5)
        assert r is not None
        assert r.width == 1920
        assert r.height == 1080
        assert r.interlaced is True

    def test_vic_16_1080p60(self):
        r = resolve_vic(16)
        assert r is not None
        assert r.width == 1920
        assert r.height == 1080
        assert r.refresh_hz == 60.0
        assert r.interlaced is False

    def test_vic_97_4k60(self):
        r = resolve_vic(97)
        assert r is not None
        assert r.width == 3840
        assert r.height == 2160
        assert r.refresh_hz == 60.0

    def test_vic_219_4096x2160_120(self):
        r = resolve_vic(219)
        assert r is not None
        assert r.width == 4096
        assert r.height == 2160
        assert r.refresh_hz == 120.0

    def test_unknown_vic_returns_none(self):
        assert resolve_vic(0) is None
        assert resolve_vic(255) is None
        assert resolve_vic(999) is None

    def test_vic_32_1080p24(self):
        r = resolve_vic(32)
        assert r is not None
        assert r.refresh_hz == 24.0

    def test_vic_107_4k120(self):
        r = resolve_vic(107)
        assert r is not None
        assert r.width == 3840
        assert r.height == 2160
        assert r.refresh_hz == 120.0

    def test_resolve_returns_vic_code(self):
        r = resolve_vic(4)
        assert r is not None
        assert r.vic == 4


# ---------------------------------------------------------------------------
# Part 3: HDR Dynamic Metadata tests
# ---------------------------------------------------------------------------

class TestHdrDynamicMetadata:
    def test_synthetic_single_type(self):
        """Parse HDR Dynamic Metadata with one type descriptor."""
        # Extended tag 0x07, then payload:
        # Type descriptor: type_code=1 (bits 7:4), length=2 (bits 3:0), then 2 data bytes
        ext_payload = bytes([0x07, 0x12, 0xAA, 0xBB])
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        assert cta.hdr_dynamic is not None
        assert cta.hdr_dynamic.supported_types == [1]

    def test_synthetic_multiple_types(self):
        """Parse HDR Dynamic Metadata with multiple type descriptors."""
        # Type 1: type_code=1, length=0 (no extra data)
        # Type 4: type_code=4, length=1 (1 data byte)
        ext_payload = bytes([0x07, 0x10, 0x41, 0xFF])
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        assert cta.hdr_dynamic is not None
        assert cta.hdr_dynamic.supported_types == [1, 4]

    def test_synthetic_empty_payload(self):
        """HDR Dynamic with no type descriptors."""
        ext_payload = bytes([0x07])
        # Need length >= 2 for extended tag processing
        # Extended tag block: tag=7, payload = [ext_tag, ...rest]
        # length must be >= 2, so payload must be at least 2 bytes
        ext_payload = bytes([0x07, 0x00])  # ext_tag=0x07, one byte of data (0x00)
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        # The ext_payload to _parse_hdr_dynamic_metadata is [0x00] (1 byte)
        # That's type_code=0, length=0 -> one type
        assert cta.hdr_dynamic is not None
        assert cta.hdr_dynamic.supported_types == [0]

    def test_fixture_no_hdr_dynamic(self, lg_g4):
        # LG G4 fixture likely doesn't have HDR Dynamic Metadata
        # (no extended tag 0x07 in the CTA block)
        assert lg_g4.cta.hdr_dynamic is None

    def test_raw_payload_preserved(self):
        """Verify raw_payload is stored correctly."""
        ext_payload = bytes([0x07, 0x20, 0xCC])
        block = _build_cta_block_with_data_blocks((7, ext_payload))
        cta = parse_cta_block(block)
        assert cta.hdr_dynamic is not None
        assert cta.hdr_dynamic.raw_payload == bytes([0x20, 0xCC])


# ---------------------------------------------------------------------------
# Part 4: 3D Structure tests
# ---------------------------------------------------------------------------

def _build_hdmi_vsdb_with_3d(*, _3d_multi_present=1, struct_all=0x0000,
                              vic_data=b"", _3d_list=b"",
                              latency_present=False, i_latency_present=False):
    """Build an HDMI VSDB payload with 3D structure data."""
    payload = bytearray()
    payload.extend(OUI_HDMI)       # [0:3] OUI
    payload.extend([0x40, 0x00])   # [3:5] phys addr
    payload.append(0xB8)           # [5] deep color flags
    payload.append(0x44)           # [6] max TMDS = 340 MHz

    # [7] flags byte
    flags = 0x20  # HDMI_Video_present
    if latency_present:
        flags |= 0x80
    if i_latency_present:
        flags |= 0x40
    payload.append(flags)

    # Latency fields
    if latency_present:
        payload.extend([0x00, 0x00])
    if i_latency_present:
        payload.extend([0x00, 0x00])

    # HDMI_Video section
    # Byte 0: 3D_present=1, 3D_Multi_present, Image_Size=0
    video_byte0 = 0x80 | ((_3d_multi_present & 0x03) << 5)
    payload.append(video_byte0)

    # Byte 1: HDMI_VIC_Len | HDMI_3D_Len
    hdmi_vic_len = len(vic_data)
    _3d_data = bytearray()
    if _3d_multi_present in (1, 2):
        _3d_data.extend([(struct_all >> 8) & 0xFF, struct_all & 0xFF])
    if _3d_multi_present == 2:
        _3d_data.extend([0xFF, 0xFF])  # 3D_MASK = all
    _3d_data.extend(_3d_list)
    hdmi_3d_len = len(_3d_data)

    payload.append(((hdmi_vic_len & 0x07) << 5) | (hdmi_3d_len & 0x1F))
    payload.extend(vic_data)
    payload.extend(_3d_data)

    return bytes(payload)


class TestCta3dStructures:
    def test_fixture_no_3d(self, lg_g4):
        # LG G4 has HDMI_Video_present but 3D_present=0
        assert lg_g4.cta.cta_3d_structures == []

    def test_3d_structure_all_frame_packing(self):
        """3D_Structure_ALL with frame packing (bit 0) set."""
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=1,
            struct_all=0x0001,  # bit 0 = frame packing
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        assert len(cta.cta_3d_structures) == 1
        assert cta.cta_3d_structures[0].vic_index == -1
        assert cta.cta_3d_structures[0].structure_type == 0  # frame packing

    def test_3d_structure_all_multiple_types(self):
        """3D_Structure_ALL with frame packing + top-bottom + side-by-side."""
        # bit 0 = frame packing (type 0)
        # bit 6 = top-bottom (type 6)
        # bit 8 = side-by-side half (type 8)
        struct_all = (1 << 0) | (1 << 6) | (1 << 8)
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=1,
            struct_all=struct_all,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        assert len(cta.cta_3d_structures) == 3
        types = {s.structure_type for s in cta.cta_3d_structures}
        assert types == {0, 6, 8}

    def test_3d_per_vic_entry(self):
        """Per-VIC 3D structure list entries."""
        # Per-VIC entry: byte0 = vic_index(4) | structure_type(4)
        #                byte1 = detail(4) | reserved(4)
        # VIC index 2, structure type 8 (side-by-side), detail 1
        per_vic_entry = bytes([0x28, 0x10])
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=0,  # no 3D_Structure_ALL
            _3d_list=per_vic_entry,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        assert len(cta.cta_3d_structures) == 1
        assert cta.cta_3d_structures[0].vic_index == 2
        assert cta.cta_3d_structures[0].structure_type == 8
        assert cta.cta_3d_structures[0].detail == 1

    def test_3d_with_latency_fields(self):
        """3D parsing works when latency fields are present."""
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=1,
            struct_all=0x0001,
            latency_present=True,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        assert len(cta.cta_3d_structures) == 1
        assert cta.cta_3d_structures[0].structure_type == 0

    def test_3d_short_payload_graceful(self):
        """Short HDMI VSDB payload doesn't crash, just returns empty."""
        # HDMI VSDB with only 7 bytes (no flags byte for 3D)
        short_payload = _build_hdmi_vsdb_payload(max_tmds_clock_mhz=340)
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            short_payload,
        )
        cta = parse_cta_block(block)
        assert cta.cta_3d_structures == []

    def test_3d_multi_present_2_with_mask(self):
        """3D_Multi_present=2 includes a 3D_MASK field."""
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=2,
            struct_all=0x0041,  # frame packing + top-bottom
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        types = {s.structure_type for s in cta.cta_3d_structures}
        assert 0 in types  # frame packing
        assert 6 in types  # top-bottom


# ---------------------------------------------------------------------------
# Audio SAD byte 3 detail tests
# ---------------------------------------------------------------------------

class TestAudioSadByte3:
    def test_lpcm_bit_depths_16_20_24(self):
        """LPCM SAD with all three bit depths set."""
        # format_code=1, 2ch -> byte0 = (1<<3)|1 = 0x09
        # 48kHz -> byte1 = 0x04
        # bit depths: 16+20+24 -> byte2 = 0x07
        sad = bytes([0x09, 0x04, 0x07])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        assert len(cta.audio_data_block) == 1
        lpcm = cta.audio_data_block[0]
        assert lpcm.format_code == 1
        assert lpcm.bit_depths == [16, 20, 24]
        assert lpcm.max_bitrate_kbps is None

    def test_lpcm_bit_depths_16_only(self):
        """LPCM SAD with only 16-bit depth."""
        sad = bytes([0x09, 0x04, 0x01])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        lpcm = cta.audio_data_block[0]
        assert lpcm.bit_depths == [16]

    def test_lpcm_bit_depths_20_24(self):
        """LPCM SAD with 20-bit and 24-bit depths."""
        sad = bytes([0x09, 0x04, 0x06])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        lpcm = cta.audio_data_block[0]
        assert lpcm.bit_depths == [20, 24]

    def test_non_lpcm_max_bitrate(self):
        """AC-3 (format_code=2) should set max_bitrate_kbps = byte2 * 8."""
        # format_code=2, 6ch -> byte0 = (2<<3)|5 = 0x15
        # 48kHz -> byte1 = 0x04
        # byte2 = 80 -> 80*8 = 640 kbps
        sad = bytes([0x15, 0x04, 80])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        ac3 = cta.audio_data_block[0]
        assert ac3.format_code == 2
        assert ac3.max_bitrate_kbps == 640
        assert ac3.bit_depths == []

    def test_format_code_9_raw_value(self):
        """Format codes 9-13 store raw byte2 in max_bitrate_kbps."""
        # format_code=9, 2ch -> byte0 = (9<<3)|1 = 0x49
        sad = bytes([0x49, 0x04, 0xAB])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        desc = cta.audio_data_block[0]
        assert desc.format_code == 9
        assert desc.max_bitrate_kbps == 0xAB

    def test_fixture_lpcm_bit_depths(self, lg_g4):
        """LG G4 fixture LPCM SAD should have bit_depths populated."""
        lpcm = lg_g4.cta.audio_data_block[0]
        assert lpcm.format_code == 1
        assert len(lpcm.bit_depths) > 0
        # At minimum 16-bit should be supported
        assert 16 in lpcm.bit_depths or 20 in lpcm.bit_depths or 24 in lpcm.bit_depths


# ---------------------------------------------------------------------------
# HF-VSDB ALLM and FAPA flags tests
# ---------------------------------------------------------------------------

def _build_hf_vsdb_payload_extended(
    *,
    vrr_min_hz=0,
    vrr_max_hz=0,
    max_tmds_rate_mhz=0,
    max_frl_rate=0,
    version=1,
    scdc_present=False,
    allm=False,
    fapa=False,
    dsc_1p2=False,
    dsc_max_slices=0,
    dsc_max_chunk_bytes=0,
):
    """Build a 13-byte HF-VSDB payload with extended fields."""
    payload = bytearray(13)
    payload[0:3] = OUI_HF_VSDB
    payload[3] = version
    payload[4] = max_tmds_rate_mhz // 5
    payload[5] = 0x80 if scdc_present else 0x00
    payload[6] = (max_frl_rate & 0x0F) << 4
    byte7 = 0x00
    if allm:
        byte7 |= 0x02
    if fapa:
        byte7 |= 0x01
    payload[7] = byte7
    vrr_max_high = (vrr_max_hz >> 8) & 0x03
    payload[8] = (vrr_min_hz & 0x3F) | (vrr_max_high << 6)
    payload[9] = vrr_max_hz & 0xFF
    payload[10] = 0x80 if dsc_1p2 else 0x00
    payload[11] = dsc_max_slices & 0x0F
    payload[12] = dsc_max_chunk_bytes & 0xFF
    return bytes(payload)


class TestHfVsdbExtendedFlags:
    def test_allm_flag_set(self):
        payload = _build_hf_vsdb_payload_extended(allm=True, fapa=False)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.allm is True
        assert cta.hf_vsdb.fapa is False

    def test_fapa_flag_set(self):
        payload = _build_hf_vsdb_payload_extended(allm=False, fapa=True)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.allm is False
        assert cta.hf_vsdb.fapa is True

    def test_allm_and_fapa_both_set(self):
        payload = _build_hf_vsdb_payload_extended(allm=True, fapa=True)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.allm is True
        assert cta.hf_vsdb.fapa is True

    def test_dsc_max_slices(self):
        payload = _build_hf_vsdb_payload_extended(
            dsc_1p2=True, dsc_max_slices=8
        )
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.dsc_max_slices == 8

    def test_dsc_max_chunk_bytes(self):
        payload = _build_hf_vsdb_payload_extended(
            dsc_1p2=True, dsc_max_chunk_bytes=0x3C
        )
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.dsc_max_chunk_bytes == 0x3C

    def test_short_payload_defaults(self):
        """10-byte payload should default ALLM/FAPA from byte 7."""
        payload = _build_hf_vsdb_payload(vrr_min_hz=40, vrr_max_hz=144)
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.allm is False
        assert cta.hf_vsdb.fapa is False
        assert cta.hf_vsdb.dsc_max_slices == 0
        assert cta.hf_vsdb.dsc_max_chunk_bytes == 0


# ---------------------------------------------------------------------------
# VIC table expansion tests
# ---------------------------------------------------------------------------

class TestVicTableExpansion:
    def test_vic_table_has_50_plus_entries(self):
        assert len(_VIC_TABLE) >= 50

    def test_vic_6_1440x480i(self):
        r = resolve_vic(6)
        assert r is not None
        assert r.width == 1440
        assert r.height == 480
        assert r.interlaced is True

    def test_vic_7_1440x480i_16_9(self):
        r = resolve_vic(7)
        assert r is not None
        assert r.width == 1440
        assert r.height == 480
        assert r.interlaced is True

    def test_vic_14_1440x480(self):
        r = resolve_vic(14)
        assert r is not None
        assert r.width == 1440
        assert r.height == 480
        assert r.interlaced is False

    def test_vic_18_720x576_16_9(self):
        r = resolve_vic(18)
        assert r is not None
        assert r.width == 720
        assert r.height == 576
        assert r.refresh_hz == 50.0

    def test_vic_21_1440x576i(self):
        r = resolve_vic(21)
        assert r is not None
        assert r.width == 1440
        assert r.height == 576
        assert r.interlaced is True

    def test_vic_35_2880x480(self):
        r = resolve_vic(35)
        assert r is not None
        assert r.width == 2880
        assert r.height == 480

    def test_vic_60_720p24(self):
        r = resolve_vic(60)
        assert r is not None
        assert r.width == 1280
        assert r.height == 720
        assert r.refresh_hz == 24.0

    def test_vic_63_1080p120(self):
        r = resolve_vic(63)
        assert r is not None
        assert r.width == 1920
        assert r.height == 1080
        assert r.refresh_hz == 120.0

    def test_vic_64_1080p100(self):
        r = resolve_vic(64)
        assert r is not None
        assert r.width == 1920
        assert r.height == 1080
        assert r.refresh_hz == 100.0

    def test_vic_98_4096x2160_24(self):
        r = resolve_vic(98)
        assert r is not None
        assert r.width == 4096
        assert r.height == 2160
        assert r.refresh_hz == 24.0

    def test_vic_102_4096x2160_60(self):
        r = resolve_vic(102)
        assert r is not None
        assert r.width == 4096
        assert r.height == 2160
        assert r.refresh_hz == 60.0

    def test_vic_193_8k_24(self):
        r = resolve_vic(193)
        assert r is not None
        assert r.width == 7680
        assert r.height == 4320
        assert r.refresh_hz == 24.0

    def test_vic_200_8k_120(self):
        r = resolve_vic(200)
        assert r is not None
        assert r.width == 7680
        assert r.height == 4320
        assert r.refresh_hz == 120.0
