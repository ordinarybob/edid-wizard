"""CTA-861-I Table 2 timings and §7.5 data block decoding."""

import pytest

from edid_wizard.parser import (
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_VSDB,
    CtaBlock,
    compute_checksum,
    parse_cta_block,
    resolve_vic,
)
from edid_wizard.parser.cta import (
    _VIC_TABLE,
    _parse_dolby_vision_vsvdb,
    _parse_hdmi_vsdb,
    _parse_hf_vsdb,
    _parse_speaker_allocation,
)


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
        assert "CC-BB-AA" in cta.parse_warnings[0]
        assert "5 bytes" in cta.parse_warnings[0]

    def test_unrecognized_vsdb_oui_uses_big_endian_order(self):
        block = _build_cta_block_with_data_blocks((TAG_VSDB, bytes([0x01, 0x02, 0x03, 0x04])))
        cta = parse_cta_block(block)
        assert cta.parse_warnings == ["Unrecognized VSDB with OUI 03-02-01, 4 bytes (passthrough)"]

    def test_microsoft_display_usage_vsdb_emits_no_warning(self):
        payload = bytes.fromhex("5c 12 ca 03 44") + bytes(16)
        cta = parse_cta_block(_build_cta_block_with_data_blocks((TAG_VSDB, payload)))
        assert cta.other_vsdbs == [payload]
        assert cta.parse_warnings == []

    def test_oversized_amd_vsdb_warning_is_consistent(self):
        payload = bytes.fromhex("1a 00 00 03 01 30 90 00 00 00 00 00 00 90 00") + bytes(7)
        assert len(payload) == 22
        cta = parse_cta_block(_build_cta_block_with_data_blocks((TAG_VSDB, payload)))
        assert cta.amd_vsdb is not None
        issue = cta.amd_vsdb.issues[0]
        assert "Linux DRM ignores this 22-byte AMD VSDB (maximum 21 bytes)" in issue
        assert "EDID Wizard displays known fields from its prefix only." in issue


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

    @pytest.mark.parametrize(("low", "high"), [(1, 100), (10, 144), (40, 500), (48, 1023)])
    def test_vrr_valid_field_extremes(self, low, high):
        payload = _build_hf_vsdb_payload(vrr_min_hz=low, vrr_max_hz=high)
        cta = parse_cta_block(_build_cta_block_with_hf_vsdb(payload))
        assert cta.hf_vsdb.vrr_enabled
        assert not any("VRR" in warning for warning in cta.parse_warnings)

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

    def test_extended_vic_high_byte_no_crash(self):
        """Bytes 0xC1-0xFF decode without crashing (CTA-861-H ext SVD)."""
        # 0xC1 -> VIC 193 (4K 24Hz Y420), 0xDB -> VIC 219 (4096x2160@120)
        payload = bytes([0xC1, 0xDB])
        block = _build_cta_block_with_data_blocks((2, payload))
        cta = parse_cta_block(block)
        assert len(cta.video_data_block) == 2
        assert cta.video_data_block[0].vic == 193
        assert cta.video_data_block[0].native is False
        assert cta.video_data_block[1].vic == 219
        assert cta.video_data_block[1].native is False

    def test_extended_vic_needs_no_warning(self):
        """CTA-861-I Table 67 defines the full byte for VICs 193 through 219."""
        cta = parse_cta_block(_build_cta_block_with_data_blocks((2, bytes([0xDB]))))
        assert not cta.parse_warnings
        assert (cta.video_data_block[0].vic, cta.video_data_block[0].native) == (219, False)

    def test_native_flag_only_for_low_vics(self):
        """Native flag only applies when low-7-bits < 65 (VIC 1-64)."""
        # 0xC0 has low=0x40=64 -> still native flag region
        payload = bytes([0xC0])
        block = _build_cta_block_with_data_blocks((2, payload))
        cta = parse_cta_block(block)
        assert cta.video_data_block[0].vic == 64
        assert cta.video_data_block[0].native is True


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

    def test_vic_107_4k60(self):
        r = resolve_vic(107)
        assert r is not None
        assert r.width == 3840
        assert r.height == 2160
        assert r.refresh_hz == 60.0

    def test_resolve_returns_vic_code(self):
        r = resolve_vic(4)
        assert r is not None
        assert r.vic == 4


# ---------------------------------------------------------------------------
# Part 3: HDR Dynamic Metadata tests
# ---------------------------------------------------------------------------

class TestHdrDynamicMetadata:
    """CTA-861-I Table 99, length followed by a little-endian 16-bit type and optional data."""

    def test_synthetic_single_type(self):
        data = bytes.fromhex("07 03 01 00 01")
        cta = parse_cta_block(_build_cta_block_with_data_blocks((7, data)))
        assert cta.hdr_dynamic.supported_types == [1]
        assert cta.hdr_dynamic.entries == [(1, b"\1")]

    def test_synthetic_multiple_types(self):
        data = bytes.fromhex("07 03 01 00 01 03 04 00 01 02 03 00")
        cta = parse_cta_block(_build_cta_block_with_data_blocks((7, data)))
        assert cta.hdr_dynamic.supported_types == [1, 4, 3]

    @pytest.mark.parametrize("data", ["07", "07 00", "07 12 aa bb", "07 10 41 ff", "07 20 cc", "07 03 01 00"])
    def test_malformed_payload_preserves_raw_bytes(self, data):
        wire = bytes.fromhex(data)
        cta = parse_cta_block(_build_cta_block_with_data_blocks((7, wire)))
        assert cta.hdr_dynamic is None
        assert cta.parse_warnings and cta.records[0].error
        assert cta.records[0].payload == wire

    def test_fixture_no_hdr_dynamic(self, lg_g4):
        assert lg_g4.cta.hdr_dynamic is None

    def test_raw_payload_preserved(self):
        data = bytes.fromhex("07 03 00 01 01")
        cta = parse_cta_block(_build_cta_block_with_data_blocks((7, data)))
        assert cta.hdr_dynamic.raw_payload == data[1:]
        assert cta.hdr_dynamic.supported_types == [0x100]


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


class TestParse3dFromHdmiVsdbStride:
    """R-S25-NARROW-DISC Wave C.2 regression.

    HDMI 1.4b §H.4.2: each per-VIC 3D_Structure entry is variable length:
      * 3D_Structure_X < 8  -> 1 byte entry (no detail field)
      * 3D_Structure_X >= 8 -> 2 byte entry (detail follows)

    The pre-fix loop unconditionally read 2 bytes per entry, so a payload of
    N single-byte (structure<8) entries silently produced ceil(N/2)
    Cta3dStructure objects with every other entry dropped and the dropped
    byte's high nibble mis-interpreted as the detail of the surviving entry.
    """

    def test_four_single_byte_entries_all_decoded(self):
        """LITERAL audit repro: payload [0x10, 0x20, 0x30, 0x40] -> 4 entries.

        Each byte is a 1-byte per-VIC entry with structure<8:
          0x10 -> VIC=1, struct=0 (frame packing)
          0x20 -> VIC=2, struct=0
          0x30 -> VIC=3, struct=0
          0x40 -> VIC=4, struct=0

        Pre-fix: only 2 entries with VICs {1, 3} would surface; bytes 0x20 and
        0x40 would be silently consumed as detail-byte continuations of
        entries 0x10 and 0x30 respectively.
        """
        _3d_list = bytes([0x10, 0x20, 0x30, 0x40])
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=0,  # no 3D_Structure_ALL prefix
            _3d_list=_3d_list,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)

        assert len(cta.cta_3d_structures) == 4, (
            f"Expected 4 entries, got {len(cta.cta_3d_structures)}: "
            f"{cta.cta_3d_structures}"
        )
        vic_indices = [s.vic_index for s in cta.cta_3d_structures]
        assert vic_indices == [1, 2, 3, 4]
        # All structures are type 0 (frame packing) with no detail.
        for s in cta.cta_3d_structures:
            assert s.structure_type == 0
            assert s.detail == 0

    def test_mixed_stride_short_then_long(self):
        """Pin the mixed-stride case: 1-byte entry followed by 2-byte entry.

        Payload [0x10, 0x88, 0x00]:
          0x10            -> 1-byte entry: VIC=1, struct=0
          0x88, 0x00      -> 2-byte entry: VIC=8, struct=8 (side-by-side half),
                             detail=(0x00 >> 4) & 0x0F = 0

        Pre-fix: would read [0x10, 0x88] as one entry (VIC=1, struct=0, but
        because struct<8 detail nibble would be ignored — though stride was
        still 2), then [0x00, ???] — actually with pos+2 <= end it would
        terminate, leaving 0x00 unconsumed. Result: 1 entry instead of 2,
        with the genuine 2-byte struct=8 entry never seen.
        """
        _3d_list = bytes([0x10, 0x88, 0x00])
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=0,
            _3d_list=_3d_list,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)

        assert len(cta.cta_3d_structures) == 2, (
            f"Expected 2 entries, got {len(cta.cta_3d_structures)}: "
            f"{cta.cta_3d_structures}"
        )
        first, second = cta.cta_3d_structures
        assert first.vic_index == 1
        assert first.structure_type == 0
        assert first.detail == 0
        assert second.vic_index == 8
        assert second.structure_type == 8
        assert second.detail == 0

    def test_truncated_long_entry_does_not_silently_zero_detail(self):
        """A structure>=8 entry with no room for the detail byte must NOT be
        silently emitted with detail=0. The fix either drops the truncated
        entry or surfaces a warning — but it must not fabricate detail=0
        from a missing byte.
        """
        # Single byte 0x18: VIC=1, struct=8 (>=8 expects 2-byte entry)
        # but only 1 byte available — truncated.
        _3d_list = bytes([0x18])
        hdmi_payload = _build_hdmi_vsdb_with_3d(
            _3d_multi_present=0,
            _3d_list=_3d_list,
        )
        block = _build_cta_block_with_hf_vsdb(
            _build_hf_vsdb_payload(),
            hdmi_payload,
        )
        cta = parse_cta_block(block)
        # Truncated 2-byte entry must be rejected, not silently coerced.
        assert len(cta.cta_3d_structures) == 0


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
        """CTA-861-I Table 70 uses a codec-specific byte for format codes 9–13."""
        # format_code=9, 2ch -> byte0 = (9<<3)|1 = 0x49
        sad = bytes([0x49, 0x04, 0xAB])
        block = _build_cta_block_with_data_blocks((1, sad))
        cta = parse_cta_block(block)
        desc = cta.audio_data_block[0]
        assert desc.format_code == 9
        assert desc.max_bitrate_kbps is None
        assert desc.format_flags == 0xAB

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
            dsc_1p2=True, dsc_max_slices=4
        )
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.dsc_max_slices_code == 4
        assert cta.hf_vsdb.dsc_max_slices == 8

    def test_dsc_max_chunk_bytes(self):
        payload = _build_hf_vsdb_payload_extended(
            dsc_1p2=True, dsc_max_chunk_bytes=0x3C
        )
        block = _build_cta_block_with_hf_vsdb(payload)
        cta = parse_cta_block(block)
        assert cta.hf_vsdb.dsc_max_chunk_code == 0x3C
        assert cta.hf_vsdb.dsc_max_chunk_bytes == 61 * 1024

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

    def test_vic_193_5120x2160_120(self):
        r = resolve_vic(193)
        assert r is not None
        assert r.width == 5120
        assert r.height == 2160
        assert r.refresh_hz == 120.0

    def test_vic_200_8k_100(self):
        r = resolve_vic(200)
        assert r is not None
        assert r.width == 7680
        assert r.height == 4320
        assert r.refresh_hz == 100.0


# ---------------------------------------------------------------------------
# Dolby Vision VSVDB synthetic tests
# ---------------------------------------------------------------------------

_DOLBY_V0 = bytes.fromhex("46 d0 00 04 12 34 56 34 67 89 56 ab cd 78 10 20 9a 01 f0 42")
_DOLBY_V1 = bytes.fromhex("46 d0 00 28 15 06 01 80 70 88")
_DOLBY_V2 = bytes.fromhex("46 d0 00 4b 05 92 48 5a a8 6b")


def _build_dolby_vision_cta_block(payload):
    """Wrap a Dolby Vision VSVDB payload in a CTA block using extended tag 0x01."""
    ext_payload = bytes([0x01]) + payload  # ext_tag=0x01 for VSVDB
    return _build_cta_block_with_data_blocks((7, ext_payload))


class TestDolbyVisionVsvdbSynthetic:
    def test_via_cta_block_parsing(self):
        for version, payload in enumerate((_DOLBY_V0, _DOLBY_V1, _DOLBY_V2)):
            cta = parse_cta_block(_build_dolby_vision_cta_block(payload))
            assert cta.dolby_vision_vsdb.raw_payload == payload
            assert cta.dolby_vision_vsdb.version == version
            assert cta.dolby_vision_vsdb.profile.dm_version == 4
            assert cta.dolby_vision_vsdb.profile.supports_global_dimming

    def test_short_payloads_remain_raw(self):
        for payload in (_DOLBY_V0, _DOLBY_V1, _DOLBY_V2):
            shortened = payload[:-1]
            cta = parse_cta_block(_build_dolby_vision_cta_block(shortened))
            assert cta.dolby_vision_vsdb.raw_payload == shortened
            assert cta.dolby_vision_vsdb.profile is None
            assert cta.parse_warnings

    def test_v0_target_pq_boundary_values(self):
        raw = bytearray(_DOLBY_V0)
        raw[16:19] = bytes([0x0F, 0, 255])
        profile = _parse_dolby_vision_vsvdb(bytes(raw)).profile
        assert (profile.target_min_pq, profile.target_max_pq) == (0, 4095)
        assert (profile.target_min_nits, profile.target_max_nits) == (0, 10000)

    def test_v1_target_luminance_boundary_values(self):
        raw = bytearray(_DOLBY_V1)
        raw[4:6] = bytes([254, 255])
        profile = _parse_dolby_vision_vsvdb(bytes(raw)).profile
        assert (profile.target_min_nits, profile.target_max_nits) == (1, 6450)
        assert profile.supports_global_dimming is False
        assert profile.p3_d65 is True

    def test_v2_extra_bytes_retained(self):
        raw = _DOLBY_V2 + bytes([0xF4, 0x85])
        parsed = _parse_dolby_vision_vsvdb(raw)
        assert parsed.profile.target_max_pq == 3225
        assert parsed.raw_payload == raw

    def test_future_versions_preserved(self):
        for version in range(3, 8):
            payload = _DOLBY_V2[:3] + bytes([version << 5]) + _DOLBY_V2[4:]
            parsed = parse_cta_block(_build_dolby_vision_cta_block(payload)).dolby_vision_vsdb
            assert parsed.version == version
            assert parsed.raw_payload == payload
            assert parsed.profile is None


# ---------------------------------------------------------------------------
# HDMI VSDB synthetic tests
# ---------------------------------------------------------------------------

def _build_hdmi_vsdb_payload_extended(
    *,
    source_addr="0.0.0.0",
    dc_30bit=False,
    dc_36bit=False,
    dc_48bit=False,
    dc_y444=False,
    max_tmds_clock_mhz=0,
    latency_present=False,
    i_latency_present=False,
    hdmi_video_present=False,
    content_type_graphics=False,
    content_type_photo=False,
    content_type_cinema=False,
    content_type_game=False,
    video_latency=0,
    audio_latency=0,
    interlaced_video_latency=0,
    interlaced_audio_latency=0,
):
    """Build a full HDMI VSDB payload with all optional fields."""
    parts = [int(x) for x in source_addr.split(".")]
    payload = bytearray()
    payload.extend(OUI_HDMI)                         # [0:3] OUI
    payload.append((parts[0] << 4) | parts[1])       # [3] phys addr AB
    payload.append((parts[2] << 4) | parts[3])       # [4] phys addr CD

    # [5] deep color flags
    dc_byte = 0
    if dc_48bit:
        dc_byte |= 0x40
    if dc_36bit:
        dc_byte |= 0x20
    if dc_30bit:
        dc_byte |= 0x10
    if dc_y444:
        dc_byte |= 0x08
    payload.append(dc_byte)

    # [6] max TMDS clock
    payload.append(max_tmds_clock_mhz // 5)

    # [7] flags byte
    flags = 0
    if latency_present:
        flags |= 0x80
    if i_latency_present:
        flags |= 0x40
    if hdmi_video_present:
        flags |= 0x20
    payload.append(flags)

    # [7] low four bits carry the content types
    ct = 0
    if content_type_graphics:
        ct |= 0x01
    if content_type_photo:
        ct |= 0x02
    if content_type_cinema:
        ct |= 0x04
    if content_type_game:
        ct |= 0x08
    payload[7] |= ct

    # [9-10] latency fields
    if latency_present:
        payload.append(video_latency)
        payload.append(audio_latency)

    # [11-12] interlaced latency fields
    if i_latency_present:
        payload.append(interlaced_video_latency)
        payload.append(interlaced_audio_latency)

    return bytes(payload)


class TestHdmiVsdbSynthetic:
    def test_source_physical_address_nibbles(self):
        """Verify A.B.C.D nibble extraction for various address patterns."""
        for addr in ("1.2.3.4", "15.0.0.0", "0.15.0.0", "0.0.15.0", "0.0.0.15"):
            payload = _build_hdmi_vsdb_payload_extended(source_addr=addr)
            result = _parse_hdmi_vsdb(payload)
            assert result.source_physical_address == addr, f"addr={addr}"

    def test_deep_color_individual_bits(self):
        """Test each deep color bit individually to verify bit isolation."""
        # DC_30bit only (bit 4 of byte 5)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(dc_30bit=True)
        )
        assert result.dc_30bit is True
        assert result.dc_36bit is False
        assert result.dc_48bit is False
        assert result.dc_y444 is False

        # DC_36bit only (bit 5 of byte 5)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(dc_36bit=True)
        )
        assert result.dc_30bit is False
        assert result.dc_36bit is True
        assert result.dc_48bit is False
        assert result.dc_y444 is False

        # DC_48bit only (bit 6 of byte 5)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(dc_48bit=True)
        )
        assert result.dc_30bit is False
        assert result.dc_36bit is False
        assert result.dc_48bit is True
        assert result.dc_y444 is False

        # DC_Y444 only (bit 3 of byte 5)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(dc_y444=True)
        )
        assert result.dc_30bit is False
        assert result.dc_36bit is False
        assert result.dc_48bit is False
        assert result.dc_y444 is True

    def test_max_tmds_clock(self):
        """Verify max TMDS clock = byte[6] * 5."""
        for mhz in (0, 165, 340, 600):
            result = _parse_hdmi_vsdb(
                _build_hdmi_vsdb_payload_extended(max_tmds_clock_mhz=mhz)
            )
            assert result.max_tmds_clock_mhz == mhz, f"mhz={mhz}"

    def test_content_type_flags(self):
        """Test each content type flag individually."""
        # Graphics only (bit 0 of byte 7)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(content_type_graphics=True)
        )
        assert result.content_type_graphics is True
        assert result.content_type_photo is False
        assert result.content_type_cinema is False
        assert result.content_type_game is False

        # Photo only (bit 1 of byte 7)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(content_type_photo=True)
        )
        assert result.content_type_graphics is False
        assert result.content_type_photo is True
        assert result.content_type_cinema is False
        assert result.content_type_game is False

        # Cinema only (bit 2 of byte 7)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(content_type_cinema=True)
        )
        assert result.content_type_graphics is False
        assert result.content_type_photo is False
        assert result.content_type_cinema is True
        assert result.content_type_game is False

        # Game only (bit 3 of byte 7)
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(content_type_game=True)
        )
        assert result.content_type_graphics is False
        assert result.content_type_photo is False
        assert result.content_type_cinema is False
        assert result.content_type_game is True

    def test_latency_fields(self):
        """Verify video/audio latency ms = (value - 1) * 2."""
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                video_latency=51,   # (51-1)*2 = 100 ms
                audio_latency=26,   # (26-1)*2 = 50 ms
            )
        )
        assert result.video_latency_ms == 100
        assert result.audio_latency_ms == 50

    def test_interlaced_latency(self):
        """With both latency and i_latency present, verify interlaced fields."""
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                i_latency_present=True,
                video_latency=11,   # (11-1)*2 = 20 ms
                audio_latency=6,    # (6-1)*2 = 10 ms
                interlaced_video_latency=51,  # (51-1)*2 = 100 ms
                interlaced_audio_latency=26,  # (26-1)*2 = 50 ms
            )
        )
        assert result.video_latency_ms == 20
        assert result.audio_latency_ms == 10
        assert result.interlaced_video_latency_ms == 100
        assert result.interlaced_audio_latency_ms == 50

    def test_zero_latency_yields_none(self):
        """Latency value of 0 yields None (not a valid latency)."""
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                video_latency=0,
                audio_latency=0,
            )
        )
        assert result.video_latency_ms is None
        assert result.audio_latency_ms is None

    def test_short_payload_defaults(self):
        """Minimum payload with OUI and address has all optional fields absent."""
        payload = bytes(OUI_HDMI) + bytes(2)
        result = _parse_hdmi_vsdb(payload)
        assert result.source_physical_address == "0.0.0.0"
        assert result.dc_30bit is False
        assert result.dc_36bit is False
        assert result.dc_48bit is False
        assert result.dc_y444 is False
        assert result.max_tmds_clock_mhz == 0
        assert result.content_type_graphics is False
        assert result.content_type_photo is False
        assert result.content_type_cinema is False
        assert result.content_type_game is False
        assert result.video_latency_ms is None
        assert result.audio_latency_ms is None
        assert result.interlaced_video_latency_ms is None
        assert result.interlaced_audio_latency_ms is None

    def test_latency_value_1_yields_zero_ms(self):
        """Latency value of 1 yields (1-1)*2 = 0 ms (not None)."""
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                video_latency=1,
                audio_latency=1,
            )
        )
        assert result.video_latency_ms == 0
        assert result.audio_latency_ms == 0


# ---------------------------------------------------------------------------
# Speaker Allocation synthetic tests
# ---------------------------------------------------------------------------

class TestSpeakerAllocationSynthetic:
    """Test each speaker allocation bit independently."""

    # Mapping: (bit_position, field_name)
    _SPEAKER_BITS = [
        (0, "fl_fr"),
        (1, "lfe"),
        (2, "fc"),
        (3, "bl_br"),
        (4, "bc"),
        (5, "flc_frc"),
        (6, "rlc_rrc"),
    ]

    def test_individual_bits(self):
        """Test each speaker bit independently to verify bit isolation."""
        for bit_pos, field_name in self._SPEAKER_BITS:
            byte_val = 1 << bit_pos
            payload = bytes([byte_val])
            result = _parse_speaker_allocation(payload)
            # The targeted bit should be True
            assert getattr(result, field_name) is True, (
                f"bit {bit_pos} ({field_name}) should be True for byte=0x{byte_val:02X}"
            )
            # All other bits should be False
            for other_pos, other_name in self._SPEAKER_BITS:
                if other_pos != bit_pos:
                    assert getattr(result, other_name) is False, (
                        f"{other_name} should be False when only bit {bit_pos} is set"
                    )

    def test_all_speakers_on(self):
        """byte=0x7F: all 7 speaker flags True."""
        result = _parse_speaker_allocation(bytes([0x7F]))
        for _, field_name in self._SPEAKER_BITS:
            assert getattr(result, field_name) is True, f"{field_name} should be True"

    def test_all_speakers_off(self):
        """byte=0x00: all 7 speaker flags False."""
        result = _parse_speaker_allocation(bytes([0x00]))
        for _, field_name in self._SPEAKER_BITS:
            assert getattr(result, field_name) is False, f"{field_name} should be False"

    def test_bit_isolation(self):
        """Verify that setting one bit doesn't affect others (complement check)."""
        for bit_pos, field_name in self._SPEAKER_BITS:
            # Set all bits EXCEPT the target one
            byte_val = 0x7F ^ (1 << bit_pos)
            result = _parse_speaker_allocation(bytes([byte_val]))
            assert getattr(result, field_name) is False, (
                f"{field_name} should be False when its bit is cleared"
            )
            for other_pos, other_name in self._SPEAKER_BITS:
                if other_pos != bit_pos:
                    assert getattr(result, other_name) is True, (
                        f"{other_name} should be True when only bit {bit_pos} is cleared"
                    )

    def test_via_cta_block_parsing(self):
        """End-to-end: speaker allocation parsed through CTA block pipeline."""
        # Tag 4 = speaker allocation, payload = 3 bytes (CTA spec)
        block = _build_cta_block_with_data_blocks((4, bytes([0x2B, 0x00, 0x00])))
        cta = parse_cta_block(block)
        assert cta.speaker_allocation is not None
        # 0x2B = 0b00101011 -> fl_fr=1, lfe=1, fc=0, bl_br=1, bc=0, flc_frc=1, rlc_rrc=0
        assert cta.speaker_allocation.fl_fr is True
        assert cta.speaker_allocation.lfe is True
        assert cta.speaker_allocation.fc is False
        assert cta.speaker_allocation.bl_br is True
        assert cta.speaker_allocation.bc is False
        assert cta.speaker_allocation.flc_frc is True
        assert cta.speaker_allocation.rlc_rrc is False


# ---------------------------------------------------------------------------
# T4.A.3 regression tests: S19 audit CTA spec-compliance fixes
# ---------------------------------------------------------------------------

class TestT4A3SpecRegressions:
    """Regression coverage for the S19 parser-spec audit (CTA subset).

    One test per genuine bug closed by T4.A.3.  Items the audit cited but
    found to be already correct are NOT re-asserted here — see commit
    message for the per-item disposition.
    """

    # -- Issue 1: VIC table off-by-one ---------------------------------

    def test_vic_59_height_is_480_not_481(self):
        """VIC 59 (720x480 240Hz 16:9) must report height 480, not 481.

        The table previously contained a typo `(1440, 481, 240.0, True)`
        for VIC 59; CTA-861-H VIC 59 is 1440x480i 240Hz (480 active lines).
        """
        r = resolve_vic(59)
        assert r is not None
        assert r.height == 480, (
            f"VIC 59 height regressed to {r.height} (expected 480, was 481 typo)"
        )
        assert r.width == 1440
        assert r.refresh_hz == 240.0
        assert r.interlaced is True

    # -- Issue 3: Latency 0xFF "not supported" sentinel ----------------

    def test_latency_0xff_sentinel_returns_none_not_508ms(self):
        """0xFF in latency bytes is the spec sentinel for "not supported".

        The pre-fix parser computed `(0xFF - 1) * 2 = 508 ms`, falsely
        reporting half-a-second of latency for displays that explicitly
        declared no latency data.  Per HDMI 1.4b §8.2.3.2, 0xFF must
        yield None.  Also verifies the orthogonal 0x00 ("not present")
        sentinel still yields None.
        """
        result = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                i_latency_present=True,
                video_latency=0xFF,
                audio_latency=0xFF,
                interlaced_video_latency=0xFF,
                interlaced_audio_latency=0xFF,
            )
        )
        assert result.video_latency_ms is None, (
            f"0xFF video latency must be None, got {result.video_latency_ms} "
            f"(regression to 508ms bug)"
        )
        assert result.audio_latency_ms is None
        assert result.interlaced_video_latency_ms is None
        assert result.interlaced_audio_latency_ms is None

        # A non-sentinel value still decodes normally.
        normal = _parse_hdmi_vsdb(
            _build_hdmi_vsdb_payload_extended(
                latency_present=True,
                video_latency=51,   # (51-1)*2 = 100 ms
                audio_latency=26,   # (26-1)*2 = 50 ms
            )
        )
        assert normal.video_latency_ms == 100
        assert normal.audio_latency_ms == 50

    # -- Issue 4: FAPA / VRR bit-0 collision ---------------------------

    def test_fapa_bit0_does_not_force_vrr_enabled(self):
        """vrr_enabled must NOT be derived from byte-7 bit 0.

        Byte 7 bit 0 of the HF-VSDB is `FAPA_start_location`, not a VRR
        flag.  The pre-fix parser read `vrr_enabled = bool(payload[7] &
        0x01)` which conflated the two.  After the fix, vrr_enabled is
        derived from the actual VRR_Max range and is independent of FAPA.
        """
        # FAPA set, VRR range zero -> vrr_enabled MUST be False.
        fapa_only = _build_hf_vsdb_payload_extended(
            fapa=True, vrr_min_hz=0, vrr_max_hz=0,
        )
        result_fapa = _parse_hf_vsdb(fapa_only)
        assert result_fapa.fapa is True
        assert result_fapa.vrr_enabled is False, (
            "FAPA bit must not turn on vrr_enabled (pre-fix bit-0 collision)"
        )

        # VRR range > 0, FAPA clear -> vrr_enabled True, fapa False.
        vrr_only = _build_hf_vsdb_payload_extended(
            fapa=False, vrr_min_hz=40, vrr_max_hz=144,
        )
        result_vrr = _parse_hf_vsdb(vrr_only)
        assert result_vrr.fapa is False
        assert result_vrr.vrr_enabled is True

        # Both flags isolated independently.
        both = _build_hf_vsdb_payload_extended(
            fapa=True, allm=True, vrr_min_hz=40, vrr_max_hz=144,
        )
        result_both = _parse_hf_vsdb(both)
        assert result_both.fapa is True
        assert result_both.allm is True
        assert result_both.vrr_enabled is True

    # -- Issue 5: Dolby Vision version-specific layouts ---------------

    def test_dolby_vision_v2_uses_separate_pq_layout(self):
        v0 = _parse_dolby_vision_vsvdb(_DOLBY_V0).profile
        v1 = _parse_dolby_vision_vsvdb(_DOLBY_V1).profile
        v2 = _parse_dolby_vision_vsvdb(_DOLBY_V2).profile
        assert (v0.target_min_pq, v0.target_max_pq) == (25, 3850)
        assert (v1.target_min_pq, v1.target_max_pq) == (None, None)
        assert (v2.target_min_pq, v2.target_max_pq) == (0, 3225)


# ---------------------------------------------------------------------------
# KILL5.A: targeted kills of cosmic-ray survivors in _VIC_TABLE entries.
# Each test pins the EXACT (width, height, refresh_hz, interlaced) tuple
# for a specific VIC code so NumberReplacer mutants on either the dict
# key or any field of the tuple are caught.
# ---------------------------------------------------------------------------


class TestVicTableSurvivorsKILL5A:
    """Pin per-VIC tuples for entries that had surviving NumberReplacer mutants."""

    def _assert_vic(self, vic, width, height, refresh, interlaced):
        r = resolve_vic(vic)
        assert r is not None, f"VIC {vic} unexpectedly missing"
        assert r.vic == vic, f"VIC {vic} returned wrong code {r.vic}"
        assert r.width == width, f"VIC {vic} width: expected {width}, got {r.width}"
        assert r.height == height, f"VIC {vic} height: expected {height}, got {r.height}"
        assert r.refresh_hz == refresh, (
            f"VIC {vic} refresh: expected {refresh}, got {r.refresh_hz}"
        )
        assert r.interlaced is interlaced, (
            f"VIC {vic} interlaced: expected {interlaced}, got {r.interlaced}"
        )

    # L60 — VIC 2: (720, 480, 60.0, False)
    def test_vic_2_exact(self):
        self._assert_vic(2, 720, 480, 60.0, False)

    # L73 — VIC 15: (1440, 480, 60.0, False) (3 mutants: 1440/480/60.0)
    def test_vic_15_exact(self):
        self._assert_vic(15, 1440, 480, 60.0, False)

    # L81 — VIC 23: (1440, 288, 50.0, False)
    def test_vic_23_exact(self):
        self._assert_vic(23, 1440, 288, 50.0, False)

    # L82 — VIC 24: (1440, 288, 50.0, False)
    def test_vic_24_exact(self):
        self._assert_vic(24, 1440, 288, 50.0, False)

    # L86 — VIC 28 (key): (2880, 288, 50.0, False)
    def test_vic_28_exact(self):
        self._assert_vic(28, 2880, 288, 50.0, False)

    # L95 — VIC 37: (2880, 576, 50.0, False) (height + refresh mutants)
    def test_vic_37_exact(self):
        self._assert_vic(37, 2880, 576, 50.0, False)

    # L97 — VIC 39 (key): (1920, 1080, 50.0, True)
    def test_vic_39_exact(self):
        self._assert_vic(39, 1920, 1080, 50.0, True)

    # L98 — VIC 40: (1920, 1080, 100.0, True) — ReplaceTrueWithFalse on interlaced
    def test_vic_40_interlaced_true(self):
        self._assert_vic(40, 1920, 1080, 100.0, True)

    # L104 — VIC 46: (1920, 1080, 120.0, True) — ReplaceTrueWithFalse
    def test_vic_46_interlaced_true(self):
        self._assert_vic(46, 1920, 1080, 120.0, True)

    # L112 — VIC 54 (key): (1440, 576, 200.0, True)
    def test_vic_54_exact(self):
        self._assert_vic(54, 1440, 576, 200.0, True)

    # L114 — VIC 56: (720, 480, 240.0, False)
    def test_vic_56_exact(self):
        self._assert_vic(56, 720, 480, 240.0, False)

    # L115 — VIC 57: (720, 480, 240.0, False)
    def test_vic_57_exact(self):
        self._assert_vic(57, 720, 480, 240.0, False)

    # L119 — VIC 61: (1280, 720, 25.0, False) (3 mutants: 1280/720/False)
    def test_vic_61_exact(self):
        self._assert_vic(61, 1280, 720, 25.0, False)

    # L120 — VIC 62: (1280, 720, 30.0, False) (2 mutants)
    def test_vic_62_exact(self):
        self._assert_vic(62, 1280, 720, 30.0, False)

    # L124 — VIC 66: (1280, 720, 25.0, False)
    def test_vic_66_exact(self):
        self._assert_vic(66, 1280, 720, 25.0, False)

    # L130 — VIC 72: (1920, 1080, 24.0, False)
    def test_vic_72_exact(self):
        self._assert_vic(72, 1920, 1080, 24.0, False)

    # L131 — VIC 73: (1920, 1080, 25.0, False)
    def test_vic_73_exact(self):
        self._assert_vic(73, 1920, 1080, 25.0, False)

    # L139 — VIC 81 (key): (1680, 720, 30.0, False)
    def test_vic_81_exact(self):
        self._assert_vic(81, 1680, 720, 30.0, False)

    # L140 — VIC 82: (1680, 720, 50.0, False)
    def test_vic_82_exact(self):
        self._assert_vic(82, 1680, 720, 50.0, False)

    # L144 — VIC 86 (key): (2560, 1080, 24.0, False)
    def test_vic_86_exact(self):
        self._assert_vic(86, 2560, 1080, 24.0, False)

    # L157 — VIC 99: (4096, 2160, 25.0, False)
    def test_vic_99_exact(self):
        self._assert_vic(99, 4096, 2160, 25.0, False)

    # L162 — VIC 104: (3840, 2160, 25.0, False)
    def test_vic_104_exact(self):
        self._assert_vic(104, 3840, 2160, 25.0, False)

    # L168 — VIC 110 (key): (1680, 720, 48.0, False)
    def test_vic_110_exact(self):
        self._assert_vic(110, 1680, 720, 48.0, False)

    # L169 — VIC 111: (1920, 1080, 48.0, False)
    def test_vic_111_exact(self):
        self._assert_vic(111, 1920, 1080, 48.0, False)

    # L171 — VIC 113: (2560, 1080, 48.0, False)
    def test_vic_113_exact(self):
        self._assert_vic(113, 2560, 1080, 48.0, False)

    # L172 — VIC 114: (3840, 2160, 48.0, False)
    def test_vic_114_exact(self):
        self._assert_vic(114, 3840, 2160, 48.0, False)

    # L182 — VIC 124: (5120, 2160, 48.0, False)
    def test_vic_124_exact(self):
        self._assert_vic(124, 5120, 2160, 48.0, False)

    # L184 — VIC 126 (key): (5120, 2160, 60.0, False)
    def test_vic_126_exact(self):
        self._assert_vic(126, 5120, 2160, 60.0, False)

    # L188 — VIC 194: (7680, 4320, 24.0, False)
    def test_vic_194_exact(self):
        self._assert_vic(194, 7680, 4320, 24.0, False)

    # L191 — VIC 197: (7680, 4320, 48.0, False)
    def test_vic_197_exact(self):
        self._assert_vic(197, 7680, 4320, 48.0, False)

    # L197 — VIC 203 (key): (7680, 4320, 25.0, False)
    def test_vic_203_exact(self):
        self._assert_vic(203, 7680, 4320, 25.0, False)

    # L203 — VIC 209: (7680, 4320, 120.0, False)
    def test_vic_209_exact(self):
        self._assert_vic(209, 7680, 4320, 120.0, False)

    # L206 — VIC 212 (key): (10240, 4320, 30.0, False)
    def test_vic_212_exact(self):
        self._assert_vic(212, 10240, 4320, 30.0, False)

    def test_vic_keys_present_in_table(self):
        """NumberReplacer mutants targeted dict KEYS for several entries.

        Mutating the key value moves the entry under a different code and
        leaves the original VIC absent. Pin that every targeted key is
        actually present in _VIC_TABLE.
        """
        for vic_key in (28, 39, 54, 81, 86, 110, 126, 203, 212):
            assert vic_key in _VIC_TABLE, f"VIC {vic_key} key missing from table"


class TestCtaDisplayIdAndDiagnostics:
    """D2.12 and D2.35: resilient CTA DisplayID decoding and readable CTA diagnostics."""

    def test_cta_type_x_keeps_valid_slot_when_sibling_slot_is_reserved(self):
        # Slot 0: valid CVT-RB3 (1920x1080@120); slot 1: reserved formula code 4.
        valid_rb3 = bytes.fromhex("03 7f 07 37 04 77")
        reserved_formula = bytes.fromhex("04 7f 07 37 04 3b")
        payload = bytes([0x2A, 0x00]) + valid_rb3 + reserved_formula
        cta = parse_cta_block(_build_cta_block_with_data_blocks((7, payload)))
        assert len(cta.displayid_enumerated_timings) == 1
        timing = cta.displayid_enumerated_timings[0]
        assert (timing.h_active, timing.v_active, timing.method) == (1920, 1080, "cvt-rb3")
        assert any("Unsupported DisplayID timing formula" in w for w in cta.parse_warnings)

    def test_cta_type_viii_ycbcr420_requires_revision_1(self):
        rev0 = parse_cta_block(_build_cta_block_with_data_blocks((7, bytes([0x23, 0x20, 0x52]))))
        assert len(rev0.displayid_enumerated_timings) == 1
        assert rev0.displayid_enumerated_timings[0].ycbcr420 is False

        rev1 = parse_cta_block(_build_cta_block_with_data_blocks((7, bytes([0x23, 0x21, 0x52]))))
        assert len(rev1.displayid_enumerated_timings) == 1
        assert rev1.displayid_enumerated_timings[0].ycbcr420 is True

    def test_dynamic_hdr_hdmi_forum_latency_and_embedded_diagnostics(self):
        from edid_wizard.parser.cta import _parse_hdr_dynamic_metadata, dynamic_hdr_issues

        bad_hdr = _parse_hdr_dynamic_metadata(bytes.fromhex("03 00 01 10"))
        issues = list(dynamic_hdr_issues(bad_hdr))
        assert any("0x0100 (Graphics Overlay Flag)" in issue for issue in issues)
        with pytest.raises(ValueError, match=r"0x0100 \(Graphics Overlay Flag\)"):
            _parse_hdr_dynamic_metadata(bytes.fromhex("02 00 01"))

        hf = _parse_hf_vsdb(bytes.fromhex("d8 5d c4 01 78 00 60 00 00 00 00 65 05"))
        assert any("enable SCDC present" in issue and "48 Gbit/s" in issue for issue in hf.issues)
        assert any("DSC chunk code 5 (6 KiB per line) requires DSC 1.2" in issue for issue in hf.issues)
        assert any("8 slices at 400 MHz" in issue for issue in hf.issues)

        hdmi = _parse_hdmi_vsdb(bytes.fromhex("03 0c 00 10 00 00 44 80 fd 00"))
        assert any("latency code 253" in issue and "1–251 for 0–500 ms" in issue for issue in hdmi.issues)

        from edid_wizard.parser.displayid import parse_displayid_block
        from tests.test_parser_displayid import _build_displayid_block, _build_displayid_data_block

        embedded = _build_displayid_block(
            version=0x20,
            data_blocks=[_build_displayid_data_block(0x81, 0x00, bytes.fromhex("62 03 0c"))],
        )
        parsed = parse_displayid_block(embedded)
        assert any(
            "Vendor-Specific Data Block" in w and "record #1" in w and "embedded DisplayID CTA data blocks (0x81)" in w
            for w in parsed.parse_warnings
        )
