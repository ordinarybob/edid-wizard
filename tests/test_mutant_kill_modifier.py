"""Mutation-killing tests for edid_wizard.modifier.

Targets survived mutants across:
- _encode_dtd byte packing (64 mutants)
- set_displayid_timing field encoding (67 mutants)
- set_speaker_allocation bit flags (41 mutants)
- set_display_range_limits boundaries (34 mutants)
- add_audio_format SAD encoding (33 mutants)
- set_base_features byte writes (31 mutants)
- set_hdr_static EOTF bits (27 mutants)
- set_displayid_product_identity fields (26 mutants)
- set_colorimetry bit flags (24 mutants)
- set_chromaticity 10-bit encoding (24 mutants)
- set_video_capability bit fields (23 mutants)
- remove_audio_format deletion (23 mutants)
- add_video_mode VIC encoding (23 mutants)
- set_hdmi_latency encoding (22 mutants)
- _remove_dtd_cta shifting (20 mutants)
- set_hdmi_deep_color bit flags (17 mutants)
- _add_dtd_cta insertion (17 mutants)
- remove_video_mode deletion (16 mutants)
- set_detailed_timing (14 mutants)
- set_hdmi_content_types bit flags (11 mutants)
- set_vrr_range encoding (10 mutants)
- set_allm flag (9 mutants)
- Various DSC/TMDS/FAPA/check functions
- _encode_manufacturer_id (1 mutant)
- set_established_timings (2 mutants)
- validate_frl_rate (2 mutants)
- set_standard_timings (7 mutants)
- add_detailed_timing/add_resolution_preset defaults (5-6 each)
"""

import pytest

from edid_wizard.modifier import (
    add_audio_format,
    add_detailed_timing,
    add_resolution_preset,
    add_video_mode,
    insert_cta_block,
    remove_audio_format,
    remove_detailed_timing,
    remove_video_mode,
    set_allm,
    set_base_features,
    set_chromaticity,
    set_colorimetry,
    set_detailed_timing,
    set_display_range_limits,
    set_displayid_product_identity,
    set_displayid_timing,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_established_timings,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_speaker_allocation,
    set_standard_timings,
    set_video_capability,
    set_vrr_range,
    validate_frl_rate,
)
from edid_wizard.modifier._common import can_fit_in_cta as _can_fit_legacy
from edid_wizard.modifier._common import (
    find_cta_block_index,
    find_cta_data_block,
    find_hdmi_vsdb_header_offset,
    find_hf_vsdb_header_offset,
    rebuild_cta_edid,
    recalculate_checksum,
)
from edid_wizard.modifier.base import (
    _ASPECT_RATIO_TO_CODE,
    _encode_manufacturer_id,
)
from edid_wizard.modifier.dtd import (
    _DESC_SIZE,
    _check_6bit,
    _check_10bit,
    _check_12bit,
    _count_base_dtds,
    _encode_dtd,
)
from edid_wizard.modifier.dtd import remove_detailed_timing as _remove_dtd_base_fn
from edid_wizard.parser import parse_edid, validate_checksum
from edid_wizard.parser._common import (
    BLOCK_SIZE,
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_AUDIO,
    TAG_EXTENDED,
    TAG_SPEAKER,
    TAG_VIDEO,
    TAG_VSDB,
    compute_checksum,
)

# ═══════════════════════════════════════════════════════════════════════════════
# 1. _encode_dtd: exact byte-level verification (kills 64 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestEncodeDtd:
    """Verify every byte of the 18-byte DTD encoding."""

    DTD_PARAMS = dict(
        pixel_clock_khz=148500 * 10 // 10,  # 148500 kHz → 14850 as pc_val
        h_active=1920,
        h_blanking=280,
        h_front_porch=88,
        h_sync_width=44,
        v_active=1080,
        v_blanking=45,
        v_front_porch=4,
        v_sync_width=5,
        h_sync_positive=True,
        v_sync_positive=True,
        interlaced=False,
        h_image_size_mm=600,
        v_image_size_mm=340,
    )

    def test_full_1080p_encoding(self):
        """1920x1080@60 with known parameters → exact 18 bytes."""
        dtd = _encode_dtd(**self.DTD_PARAMS)
        assert len(dtd) == 18

        # Bytes 0-1: pixel clock = 148500 kHz → 14850 in LE
        pc_val = 148500 // 10
        assert dtd[0] == pc_val & 0xFF
        assert dtd[1] == (pc_val >> 8) & 0xFF

        # Bytes 2-4: h_active=1920, h_blanking=280
        assert dtd[2] == 1920 & 0xFF  # 0x80
        assert dtd[3] == 280 & 0xFF   # 0x18
        assert dtd[4] == (((1920 >> 8) & 0x0F) << 4) | ((280 >> 8) & 0x0F)  # 0x71

        # Bytes 5-7: v_active=1080, v_blanking=45
        assert dtd[5] == 1080 & 0xFF  # 0x38
        assert dtd[6] == 45 & 0xFF    # 0x2D
        assert dtd[7] == (((1080 >> 8) & 0x0F) << 4) | ((45 >> 8) & 0x0F)  # 0x40

        # Bytes 8-9: h_front_porch=88 lower 8, h_sync_width=44 lower 8
        assert dtd[8] == 88
        assert dtd[9] == 44

        # Byte 10: v_front_porch lower 4 in high nibble, v_sync_width lower 4 in low nibble
        assert dtd[10] == ((4 & 0x0F) << 4) | (5 & 0x0F)  # 0x45

        # Byte 11: upper bits of h_fp(2), h_sync(2), v_fp(2), v_sync(2)
        assert dtd[11] == (
            (((88 >> 8) & 0x03) << 6)
            | (((44 >> 8) & 0x03) << 4)
            | (((4 >> 4) & 0x03) << 2)
            | ((5 >> 4) & 0x03)
        )

        # Bytes 12-14: image size
        assert dtd[12] == 600 & 0xFF
        assert dtd[13] == 340 & 0xFF
        assert dtd[14] == (((600 >> 8) & 0x0F) << 4) | ((340 >> 8) & 0x0F)

        # Bytes 15-16: borders = 0
        assert dtd[15] == 0
        assert dtd[16] == 0

        # Byte 17: flags
        expected_flags = 0x18  # digital separate
        expected_flags |= 0x04  # v_sync_positive
        expected_flags |= 0x02  # h_sync_positive
        assert dtd[17] == expected_flags

    def test_interlaced_flag(self):
        """Interlaced sets bit 7 of byte 17."""
        params = dict(self.DTD_PARAMS, interlaced=True)
        dtd = _encode_dtd(**params)
        assert dtd[17] & 0x80 == 0x80

    def test_not_interlaced_flag(self):
        """Non-interlaced clears bit 7 of byte 17."""
        dtd = _encode_dtd(**self.DTD_PARAMS)
        assert dtd[17] & 0x80 == 0x00

    def test_h_sync_negative(self):
        """h_sync_positive=False clears bit 1 of byte 17."""
        params = dict(self.DTD_PARAMS, h_sync_positive=False)
        dtd = _encode_dtd(**params)
        assert dtd[17] & 0x02 == 0x00

    def test_v_sync_negative(self):
        """v_sync_positive=False clears bit 2 of byte 17."""
        params = dict(self.DTD_PARAMS, v_sync_positive=False)
        dtd = _encode_dtd(**params)
        assert dtd[17] & 0x04 == 0x00

    def test_default_image_size_zero(self):
        """Default image size is 0 → bytes 12-14 all zero."""
        params = {k: v for k, v in self.DTD_PARAMS.items()
                  if k not in ("h_image_size_mm", "v_image_size_mm")}
        dtd = _encode_dtd(**params)
        assert dtd[12] == 0
        assert dtd[13] == 0
        assert dtd[14] == 0

    def test_pixel_clock_minimum(self):
        """Minimum valid pixel clock: 10 kHz."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=1, h_blanking=1,
            h_front_porch=1, h_sync_width=1,
            v_active=1, v_blanking=1,
            v_front_porch=1, v_sync_width=1,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[0] == 1  # 10 / 10 = 1
        assert dtd[1] == 0

    def test_pixel_clock_zero_rejected(self):
        with pytest.raises(ValueError, match="pixel_clock_khz"):
            _encode_dtd(
                pixel_clock_khz=0, h_active=1, h_blanking=1,
                h_front_porch=1, h_sync_width=1,
                v_active=1, v_blanking=1,
                v_front_porch=1, v_sync_width=1,
                h_sync_positive=False, v_sync_positive=False, interlaced=False,
            )

    def test_pixel_clock_not_multiple_of_10(self):
        with pytest.raises(ValueError, match="pixel_clock_khz"):
            _encode_dtd(
                pixel_clock_khz=15, h_active=1, h_blanking=1,
                h_front_porch=1, h_sync_width=1,
                v_active=1, v_blanking=1,
                v_front_porch=1, v_sync_width=1,
                h_sync_positive=False, v_sync_positive=False, interlaced=False,
            )

    def test_pixel_clock_max(self):
        """Max pixel clock: 655350 kHz → pc_val = 0xFFFF."""
        dtd = _encode_dtd(
            pixel_clock_khz=655350, h_active=1, h_blanking=1,
            h_front_porch=1, h_sync_width=1,
            v_active=1, v_blanking=1,
            v_front_porch=1, v_sync_width=1,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[0] == 0xFF
        assert dtd[1] == 0xFF

    def test_pixel_clock_exceeds_max(self):
        with pytest.raises(ValueError, match="655350"):
            _encode_dtd(
                pixel_clock_khz=655360, h_active=1, h_blanking=1,
                h_front_porch=1, h_sync_width=1,
                v_active=1, v_blanking=1,
                v_front_porch=1, v_sync_width=1,
                h_sync_positive=False, v_sync_positive=False, interlaced=False,
            )

    def test_large_h_active_upper_nibble(self):
        """h_active=4095 uses all 12 bits → upper nibble in byte 4."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=4095, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[2] == 0xFF
        assert (dtd[4] >> 4) & 0x0F == 0x0F

    def test_large_h_blanking_upper_nibble(self):
        """h_blanking=4095 uses all 12 bits → lower nibble of byte 4."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=4095,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[3] == 0xFF
        assert dtd[4] & 0x0F == 0x0F

    def test_h_front_porch_10bit_max(self):
        """h_front_porch=1023 → byte 8 = 0xFF, byte 11 bits 7:6 = 0x03."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=0,
            h_front_porch=1023, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[8] == 0xFF
        assert (dtd[11] >> 6) & 0x03 == 0x03

    def test_h_sync_width_10bit_max(self):
        """h_sync_width=1023 → byte 9 = 0xFF, byte 11 bits 5:4 = 0x03."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=1023,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[9] == 0xFF
        assert (dtd[11] >> 4) & 0x03 == 0x03

    def test_v_front_porch_6bit_max(self):
        """v_front_porch=63 → byte 10 high nibble = 0xF, byte 11 bits 3:2 = 0x03."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=63, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert (dtd[10] >> 4) & 0x0F == 0x0F
        assert (dtd[11] >> 2) & 0x03 == 0x03

    def test_v_sync_width_6bit_max(self):
        """v_sync_width=63 → byte 10 low nibble = 0xF, byte 11 bits 1:0 = 0x03."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=63,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd[10] & 0x0F == 0x0F
        assert dtd[11] & 0x03 == 0x03

    def test_all_zeros_encoding(self):
        """All dimension params at 0 → bytes 2-14 and 15-16 all zero."""
        dtd = _encode_dtd(
            pixel_clock_khz=10, h_active=0, h_blanking=0,
            h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0,
            v_front_porch=0, v_sync_width=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        for i in range(2, 17):
            assert dtd[i] == 0, f"byte {i} should be 0"
        # Byte 17: digital separate (0x18) only
        assert dtd[17] == 0x18


# ═══════════════════════════════════════════════════════════════════════════════
# 2. _check_Xbit boundary tests (kills ~13 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestCheckBitBoundaries:
    """Kill boundary condition mutations in _check_6bit, _check_10bit, _check_12bit."""

    # _check_12bit
    def test_12bit_accepts_0(self):
        _check_12bit("test", 0)  # no exception

    def test_12bit_accepts_4095(self):
        _check_12bit("test", 4095)  # no exception

    def test_12bit_rejects_neg1(self):
        with pytest.raises(ValueError, match="test"):
            _check_12bit("test", -1)

    def test_12bit_rejects_4096(self):
        with pytest.raises(ValueError, match="test"):
            _check_12bit("test", 4096)

    # _check_10bit
    def test_10bit_accepts_0(self):
        _check_10bit("test", 0)

    def test_10bit_accepts_1023(self):
        _check_10bit("test", 1023)

    def test_10bit_rejects_neg1(self):
        with pytest.raises(ValueError, match="test"):
            _check_10bit("test", -1)

    def test_10bit_rejects_1024(self):
        with pytest.raises(ValueError, match="test"):
            _check_10bit("test", 1024)

    # _check_6bit
    def test_6bit_accepts_0(self):
        _check_6bit("test", 0)

    def test_6bit_accepts_63(self):
        _check_6bit("test", 63)

    def test_6bit_rejects_neg1(self):
        with pytest.raises(ValueError, match="test"):
            _check_6bit("test", -1)

    def test_6bit_rejects_64(self):
        with pytest.raises(ValueError, match="test"):
            _check_6bit("test", 64)

    # Error messages contain the parameter name (kills string mutants)
    def test_6bit_error_contains_name(self):
        with pytest.raises(ValueError, match="my_param"):
            _check_6bit("my_param", 99)

    def test_10bit_error_contains_name(self):
        with pytest.raises(ValueError, match="my_param"):
            _check_10bit("my_param", 2000)

    def test_12bit_error_contains_name(self):
        with pytest.raises(ValueError, match="my_param"):
            _check_12bit("my_param", 5000)


# ═══════════════════════════════════════════════════════════════════════════════
# 3. _encode_manufacturer_id (kills 1 mutant)
# ═══════════════════════════════════════════════════════════════════════════════

class TestEncodeManufacturerId:
    def test_known_encoding(self):
        """'GSM' (LG) → known 2-byte encoding."""
        b0, b1 = _encode_manufacturer_id("GSM")
        # G=7, S=19, M=13 → (7<<10)|(19<<5)|13 = 7168+608+13 = 7789
        assert (b0 << 8) | b1 == 7789

    def test_aaa(self):
        """'AAA' → (1<<10)|(1<<5)|1 = 1057."""
        b0, b1 = _encode_manufacturer_id("AAA")
        assert (b0 << 8) | b1 == 1057

    def test_zzz(self):
        """'ZZZ' → (26<<10)|(26<<5)|26 = 27482."""
        b0, b1 = _encode_manufacturer_id("ZZZ")
        assert (b0 << 8) | b1 == (26 << 10) | (26 << 5) | 26


# ═══════════════════════════════════════════════════════════════════════════════
# 4. Speaker allocation bit flags (kills 41 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestSpeakerAllocation:
    """Each speaker channel maps to a specific bit position."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_speaker_byte(self, edid):
        """Extract the raw speaker allocation byte."""
        from edid_wizard.modifier._common import TAG_SPEAKER, find_cta_data_block
        cta = edid.cta.raw
        loc = find_cta_data_block(cta, TAG_SPEAKER)
        assert loc is not None
        _, payload_offset = loc
        return cta[payload_offset]

    def test_fl_fr_bit0(self, edid):
        result = set_speaker_allocation(edid, fl_fr=True)
        assert self._get_speaker_byte(result) & 0x01 == 0x01
        result = set_speaker_allocation(edid, fl_fr=False)
        assert self._get_speaker_byte(result) & 0x01 == 0x00

    def test_lfe_bit1(self, edid):
        result = set_speaker_allocation(edid, lfe=True)
        assert self._get_speaker_byte(result) & 0x02 == 0x02
        result = set_speaker_allocation(edid, lfe=False)
        assert self._get_speaker_byte(result) & 0x02 == 0x00

    def test_fc_bit2(self, edid):
        result = set_speaker_allocation(edid, fc=True)
        assert self._get_speaker_byte(result) & 0x04 == 0x04
        result = set_speaker_allocation(edid, fc=False)
        assert self._get_speaker_byte(result) & 0x04 == 0x00

    def test_bl_br_bit3(self, edid):
        result = set_speaker_allocation(edid, bl_br=True)
        assert self._get_speaker_byte(result) & 0x08 == 0x08
        result = set_speaker_allocation(edid, bl_br=False)
        assert self._get_speaker_byte(result) & 0x08 == 0x00

    def test_bc_bit4(self, edid):
        result = set_speaker_allocation(edid, bc=True)
        assert self._get_speaker_byte(result) & 0x10 == 0x10
        result = set_speaker_allocation(edid, bc=False)
        assert self._get_speaker_byte(result) & 0x10 == 0x00

    def test_flc_frc_bit5(self, edid):
        result = set_speaker_allocation(edid, flc_frc=True)
        assert self._get_speaker_byte(result) & 0x20 == 0x20
        result = set_speaker_allocation(edid, flc_frc=False)
        assert self._get_speaker_byte(result) & 0x20 == 0x00

    def test_rlc_rrc_bit6(self, edid):
        result = set_speaker_allocation(edid, rlc_rrc=True)
        assert self._get_speaker_byte(result) & 0x40 == 0x40
        result = set_speaker_allocation(edid, rlc_rrc=False)
        assert self._get_speaker_byte(result) & 0x40 == 0x00

    def test_none_preserves_value(self, edid):
        """Passing no kwargs preserves the existing byte."""
        original = self._get_speaker_byte(edid)
        result = set_speaker_allocation(edid)
        assert self._get_speaker_byte(result) == original

    def test_error_no_cta(self, lg_g4_raw):
        """Error message mentions CTA."""
        # Construct an EDID without CTA
        base_only = parse_edid(lg_g4_raw[:128] + b'\x00' * 128)
        # This won't have a valid CTA, so it depends on parse behavior.
        # If it has no CTA, it should raise.
        if base_only.cta is None:
            with pytest.raises(ValueError, match="CTA"):
                set_speaker_allocation(base_only, fl_fr=True)


# ═══════════════════════════════════════════════════════════════════════════════
# 5. HDR static EOTF bits (kills 27 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestHdrStatic:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_eotf_byte(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
        cta = edid.cta.raw
        loc = find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x06)
        assert loc is not None
        _, payload_offset = loc
        return cta[payload_offset + 1]

    def test_eotf_sdr_bit0(self, edid):
        result = set_hdr_static(edid, eotf_sdr=True)
        assert self._get_eotf_byte(result) & 0x01 == 0x01
        result = set_hdr_static(edid, eotf_sdr=False)
        assert self._get_eotf_byte(result) & 0x01 == 0x00

    def test_eotf_hdr_bit1(self, edid):
        result = set_hdr_static(edid, eotf_hdr=True)
        assert self._get_eotf_byte(result) & 0x02 == 0x02
        result = set_hdr_static(edid, eotf_hdr=False)
        assert self._get_eotf_byte(result) & 0x02 == 0x00

    def test_eotf_pq_bit2(self, edid):
        result = set_hdr_static(edid, eotf_pq=True)
        assert self._get_eotf_byte(result) & 0x04 == 0x04
        result = set_hdr_static(edid, eotf_pq=False)
        assert self._get_eotf_byte(result) & 0x04 == 0x00

    def test_eotf_hlg_bit3(self, edid):
        result = set_hdr_static(edid, eotf_hlg=True)
        assert self._get_eotf_byte(result) & 0x08 == 0x08
        result = set_hdr_static(edid, eotf_hlg=False)
        assert self._get_eotf_byte(result) & 0x08 == 0x00

    def test_none_preserves_eotf(self, edid):
        original = self._get_eotf_byte(edid)
        result = set_hdr_static(edid)
        assert self._get_eotf_byte(result) == original

    def test_missing_hdr_block_is_inserted_in_an_available_cta(self):
        empty = parse_edid(_make_base_block() + _make_cta_block())
        assert empty.cta.hdr_static is None
        result = set_hdr_static(empty, eotf_pq=True)
        assert result.cta.raw[4:8] == bytes.fromhex("e3 06 04 00")
        assert result.cta.hdr_static.eotf_pq
        assert validate_checksum(result.cta.raw)

    def test_no_cta_block_cannot_receive_hdr_metadata(self):
        base = bytearray(_make_base_block())
        base[126] = 0
        base[127] = compute_checksum(base)
        with pytest.raises(ValueError, match="No CTA-861"):
            set_hdr_static(parse_edid(bytes(base)), eotf_pq=True)


# ═══════════════════════════════════════════════════════════════════════════════
# 6. Colorimetry bit flags (kills 24 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestColorimetry:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_colorimetry_bytes(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
        cta = edid.cta.raw
        loc = find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x05)
        assert loc is not None
        _, payload_offset = loc
        return cta[payload_offset + 1], cta[payload_offset + 2]

    def test_bt2020_rgb_bit7_byte0(self, edid):
        result = set_colorimetry(edid, bt2020_rgb=True)
        b0, _ = self._get_colorimetry_bytes(result)
        assert b0 & 0x80 == 0x80
        result = set_colorimetry(edid, bt2020_rgb=False)
        b0, _ = self._get_colorimetry_bytes(result)
        assert b0 & 0x80 == 0x00

    def test_bt2020_ycc_bit6_byte0(self, edid):
        result = set_colorimetry(edid, bt2020_ycc=True)
        b0, _ = self._get_colorimetry_bytes(result)
        assert b0 & 0x40 == 0x40
        result = set_colorimetry(edid, bt2020_ycc=False)
        b0, _ = self._get_colorimetry_bytes(result)
        assert b0 & 0x40 == 0x00

    def test_dci_p3_bit7_byte1(self, edid):
        result = set_colorimetry(edid, dci_p3=True)
        _, b1 = self._get_colorimetry_bytes(result)
        assert b1 & 0x80 == 0x80
        result = set_colorimetry(edid, dci_p3=False)
        _, b1 = self._get_colorimetry_bytes(result)
        assert b1 & 0x80 == 0x00

    def test_none_preserves(self, edid):
        orig = self._get_colorimetry_bytes(edid)
        result = set_colorimetry(edid)
        assert self._get_colorimetry_bytes(result) == orig


# ═══════════════════════════════════════════════════════════════════════════════
# 7. Video capability bit fields (kills 23 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestVideoCapability:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_vcdb_byte(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
        cta = edid.cta.raw
        loc = find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x00)
        assert loc is not None
        _, payload_offset = loc
        return cta[payload_offset + 1]

    def test_ce_overunderscan_bits_01(self, edid):
        for val in [0, 1, 2, 3]:
            result = set_video_capability(edid, ce_overunderscan=val)
            assert self._get_vcdb_byte(result) & 0x03 == val

    def test_it_overunderscan_bits_23(self, edid):
        for val in [0, 1, 2, 3]:
            result = set_video_capability(edid, it_overunderscan=val)
            assert (self._get_vcdb_byte(result) >> 2) & 0x03 == val

    def test_pt_overunderscan_bits_45(self, edid):
        for val in [0, 1, 2, 3]:
            result = set_video_capability(edid, pt_overunderscan=val)
            assert (self._get_vcdb_byte(result) >> 4) & 0x03 == val

    def test_qs_bit6(self, edid):
        result = set_video_capability(edid, qs=True)
        assert self._get_vcdb_byte(result) & 0x40 == 0x40
        result = set_video_capability(edid, qs=False)
        assert self._get_vcdb_byte(result) & 0x40 == 0x00

    def test_qy_bit7(self, edid):
        result = set_video_capability(edid, qy=True)
        assert self._get_vcdb_byte(result) & 0x80 == 0x80
        result = set_video_capability(edid, qy=False)
        assert self._get_vcdb_byte(result) & 0x80 == 0x00

    def test_boundary_ce_rejects_4(self, edid):
        with pytest.raises(ValueError, match="ce_overunderscan"):
            set_video_capability(edid, ce_overunderscan=4)

    def test_boundary_it_rejects_neg1(self, edid):
        with pytest.raises(ValueError, match="it_overunderscan"):
            set_video_capability(edid, it_overunderscan=-1)

    def test_boundary_pt_rejects_4(self, edid):
        with pytest.raises(ValueError, match="pt_overunderscan"):
            set_video_capability(edid, pt_overunderscan=4)


# ═══════════════════════════════════════════════════════════════════════════════
# 8. HDMI deep color bit flags (kills 17 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestHdmiDeepColor:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_dc_byte(self, edid):
        from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
        cta = edid.cta.raw
        offset = find_hdmi_vsdb_header_offset(cta)
        assert offset is not None
        return cta[offset + 1 + 5]

    def test_dc_30bit_bit4(self, edid):
        result = set_hdmi_deep_color(edid, dc_30bit=True)
        assert self._get_dc_byte(result) & 0x10 == 0x10
        result = set_hdmi_deep_color(edid, dc_30bit=False)
        assert self._get_dc_byte(result) & 0x10 == 0x00

    def test_dc_36bit_bit5(self, edid):
        result = set_hdmi_deep_color(edid, dc_36bit=True)
        assert self._get_dc_byte(result) & 0x20 == 0x20
        result = set_hdmi_deep_color(edid, dc_36bit=False)
        assert self._get_dc_byte(result) & 0x20 == 0x00

    def test_dc_48bit_bit6(self, edid):
        result = set_hdmi_deep_color(edid, dc_48bit=True)
        assert self._get_dc_byte(result) & 0x40 == 0x40
        result = set_hdmi_deep_color(edid, dc_48bit=False)
        assert self._get_dc_byte(result) & 0x40 == 0x00

    def test_dc_y444_bit3(self, edid):
        result = set_hdmi_deep_color(edid, dc_y444=True)
        assert self._get_dc_byte(result) & 0x08 == 0x08
        result = set_hdmi_deep_color(edid, dc_y444=False)
        assert self._get_dc_byte(result) & 0x08 == 0x00


# ═══════════════════════════════════════════════════════════════════════════════
# 9. HDMI content types (kills 11 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestHdmiContentTypes:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_ct_byte(self, edid):
        from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
        cta = edid.cta.raw
        offset = find_hdmi_vsdb_header_offset(cta)
        assert offset is not None
        return cta[offset + 1 + 7]

    def test_graphics_bit0(self, edid):
        result = set_hdmi_content_types(edid, graphics=True)
        assert self._get_ct_byte(result) & 0x01 == 0x01
        result = set_hdmi_content_types(edid, graphics=False)
        assert self._get_ct_byte(result) & 0x01 == 0x00

    def test_photo_bit1(self, edid):
        result = set_hdmi_content_types(edid, photo=True)
        assert self._get_ct_byte(result) & 0x02 == 0x02
        result = set_hdmi_content_types(edid, photo=False)
        assert self._get_ct_byte(result) & 0x02 == 0x00

    def test_cinema_bit2(self, edid):
        result = set_hdmi_content_types(edid, cinema=True)
        assert self._get_ct_byte(result) & 0x04 == 0x04
        result = set_hdmi_content_types(edid, cinema=False)
        assert self._get_ct_byte(result) & 0x04 == 0x00

    def test_game_bit3(self, edid):
        result = set_hdmi_content_types(edid, game=True)
        assert self._get_ct_byte(result) & 0x08 == 0x08
        result = set_hdmi_content_types(edid, game=False)
        assert self._get_ct_byte(result) & 0x08 == 0x00


# ═══════════════════════════════════════════════════════════════════════════════
# 10. VRR range encoding (kills 10 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestVrrRange:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_vrr_bytes(self, edid):
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = edid.cta.raw
        offset = find_hf_vsdb_header_offset(cta)
        assert offset is not None
        byte8 = cta[offset + 1 + 8]
        byte9 = cta[offset + 1 + 9]
        return byte8, byte9

    def test_min_max_encoding(self, edid):
        result = set_vrr_range(edid, min_hz=40, max_hz=120)
        b8, b9 = self._get_vrr_bytes(result)
        assert b8 & 0x3F == 40  # min in lower 6 bits
        assert b9 == 120  # max lower 8 bits
        assert (b8 >> 6) & 0x03 == 0  # max high bits

    def test_max_hz_large_value(self, edid):
        """max_hz=1023 uses all 10 bits."""
        result = set_vrr_range(edid, min_hz=1, max_hz=1023)
        b8, b9 = self._get_vrr_bytes(result)
        assert b9 == 0xFF
        assert (b8 >> 6) & 0x03 == 0x03

    def test_boundary_min_48(self, edid):
        result = set_vrr_range(edid, min_hz=48, max_hz=120)
        b8, _ = self._get_vrr_bytes(result)
        assert b8 & 0x3F == 48

    def test_boundary_min_0(self, edid):
        result = set_vrr_range(edid, min_hz=0, max_hz=0)
        b8, b9 = self._get_vrr_bytes(result)
        assert b8 & 0x3F == 0
        assert b9 == 0

    def test_reject_min_64(self, edid):
        with pytest.raises(ValueError, match="min"):
            set_vrr_range(edid, min_hz=64, max_hz=120)

    def test_reject_max_1024(self, edid):
        with pytest.raises(ValueError, match="max"):
            set_vrr_range(edid, min_hz=0, max_hz=1024)

    def test_reject_min_exceeds_max(self, edid):
        with pytest.raises(ValueError, match="min.*max"):
            set_vrr_range(edid, min_hz=50, max_hz=30)


# ═══════════════════════════════════════════════════════════════════════════════
# 11. ALLM flag (kills 9 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAllm:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_allm_byte(self, edid):
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = edid.cta.raw
        offset = find_hf_vsdb_header_offset(cta)
        assert offset is not None
        return cta[offset + 1 + 7]

    def test_allm_enabled_bit1(self, edid):
        result = set_allm(edid, True)
        assert self._get_allm_byte(result) & 0x02 == 0x02

    def test_allm_disabled_bit1(self, edid):
        result = set_allm(edid, False)
        assert self._get_allm_byte(result) & 0x02 == 0x00

    def test_error_no_cta(self):
        """Error message mentions 'CTA'."""
        # Build a valid 128-byte EDID with no extension blocks
        base = bytearray(128)
        base[0:8] = b'\x00\xFF\xFF\xFF\xFF\xFF\xFF\x00'
        base[18] = 0x01
        base[19] = 0x04
        from edid_wizard.modifier._common import compute_checksum
        base[127] = compute_checksum(bytes(base))
        base_only = parse_edid(bytes(base))
        if base_only.cta is None:
            with pytest.raises(ValueError, match="CTA"):
                set_allm(base_only, True)

    def test_error_no_hf_vsdb(self):
        """Error message mentions 'HF-VSDB'."""
        # We need a CTA block but no HF-VSDB. Construct minimal CTA.
        base = bytearray(128)
        base[0:8] = b'\x00\xFF\xFF\xFF\xFF\xFF\xFF\x00'
        base[18] = 0x01  # EDID version 1
        base[19] = 0x04  # revision 4
        base[126] = 1  # 1 extension
        from edid_wizard.modifier._common import compute_checksum
        base[127] = compute_checksum(bytes(base))
        cta = bytearray(128)
        cta[0] = 0x02  # CTA tag
        cta[1] = 0x03  # revision 3
        cta[2] = 0x04  # dtd offset
        cta[127] = compute_checksum(bytes(cta))
        edid = parse_edid(bytes(base) + bytes(cta))
        if edid.cta is not None and edid.cta.hf_vsdb is None:
            with pytest.raises(ValueError, match="HF-VSDB"):
                set_allm(edid, True)


# ═══════════════════════════════════════════════════════════════════════════════
# 12. FAPA flag (kills 6 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestFapa:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_fapa_byte(self, edid):
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = edid.cta.raw
        offset = find_hf_vsdb_header_offset(cta)
        assert offset is not None
        return cta[offset + 1 + 7]

    def test_fapa_enabled_bit0(self, edid):
        result = set_fapa(edid, True)
        assert self._get_fapa_byte(result) & 0x01 == 0x01

    def test_fapa_disabled_bit0(self, edid):
        result = set_fapa(edid, False)
        assert self._get_fapa_byte(result) & 0x01 == 0x00


# ═══════════════════════════════════════════════════════════════════════════════
# 13. DSC functions (kills ~21 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDsc:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_hf_byte(self, edid, offset):
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = edid.cta.raw
        hf_off = find_hf_vsdb_header_offset(cta)
        assert hf_off is not None
        return cta[hf_off + 1 + offset]

    def test_dsc_1p2_enable_bit7_byte10(self, edid):
        result = set_dsc_1p2(edid, True)
        assert self._get_hf_byte(result, 10) & 0x80 == 0x80

    def test_dsc_1p2_disable_bit7_byte10(self, edid):
        result = set_dsc_1p2(edid, False)
        assert self._get_hf_byte(result, 10) & 0x80 == 0x00

    def test_dsc_max_slices_range(self, edid):
        for s in [0, 3, 7]:
            result = set_dsc_max_slices(edid, s)
            assert self._get_hf_byte(result, 11) & 0x0F == s

    def test_dsc_max_slices_boundary(self, edid):
        with pytest.raises(ValueError, match="0-7"):
            set_dsc_max_slices(edid, 8)
        with pytest.raises(ValueError, match="0-7"):
            set_dsc_max_slices(edid, -1)

    def test_dsc_max_chunk_bytes_range(self, edid):
        result = set_dsc_max_chunk_bytes(edid, 0)
        assert self._get_hf_byte(result, 12) == 0
        result = set_dsc_max_chunk_bytes(edid, 64)
        assert self._get_hf_byte(result, 12) == 63

    def test_dsc_max_chunk_bytes_boundary(self, edid):
        with pytest.raises(ValueError, match="0-64"):
            set_dsc_max_chunk_bytes(edid, 65)

    def test_dsc_frl_rate_encoding(self, edid):
        for r in [0, 3, 6]:
            result = set_dsc_frl_rate(edid, r)
            assert (self._get_hf_byte(result, 11) >> 4) & 0x0F == r

    def test_dsc_frl_rate_boundary(self, edid):
        for rate in [-1, *range(10, 16)]:
            with pytest.raises(ValueError, match="0-9"):
                set_dsc_frl_rate(edid, rate)


# ═══════════════════════════════════════════════════════════════════════════════
# 14. TMDS clock / character rate (kills ~10 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestTmds:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_max_tmds_character_rate_encoding(self, edid):
        result = set_max_tmds_character_rate(edid, 600)
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = result.cta.raw
        off = find_hf_vsdb_header_offset(cta)
        assert cta[off + 1 + 4] == 120  # 600 / 5

    def test_max_tmds_character_rate_zero(self, edid):
        result = set_max_tmds_character_rate(edid, 0)
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = result.cta.raw
        off = find_hf_vsdb_header_offset(cta)
        assert cta[off + 1 + 4] == 0

    def test_max_tmds_character_rate_boundary(self, edid):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_max_tmds_character_rate(edid, 601)
        with pytest.raises(ValueError, match="0-600"):
            set_max_tmds_character_rate(edid, 1280)

    def test_hdmi_tmds_clock_encoding(self, edid):
        result = set_hdmi_tmds_clock(edid, 340)
        from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
        cta = result.cta.raw
        off = find_hdmi_vsdb_header_offset(cta)
        assert cta[off + 1 + 6] == 68  # 340 / 5

    def test_hdmi_tmds_clock_boundary(self, edid):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_hdmi_tmds_clock(edid, 341)
        with pytest.raises(ValueError, match="0-340"):
            set_hdmi_tmds_clock(edid, 1280)


# ═══════════════════════════════════════════════════════════════════════════════
# 15. Display range limits (kills 34 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDisplayRangeLimits:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_fd_bytes(self, edid):
        """Return bytes 5-9 of the range limits descriptor."""
        base = edid.base.raw
        for i in range(4):
            offset = 54 + i * 18
            if base[offset] == 0 and base[offset + 1] == 0 and base[offset + 3] == 0xFD:
                return base[offset + 5:offset + 10]
        pytest.fail("No range limits descriptor found")

    def test_min_v_rate_hz(self, edid):
        result = set_display_range_limits(edid, min_v_rate_hz=48)
        assert self._get_fd_bytes(result)[0] == 48

    def test_max_v_rate_hz(self, edid):
        result = set_display_range_limits(edid, max_v_rate_hz=144)
        assert self._get_fd_bytes(result)[1] == 144

    def test_min_h_rate_khz(self, edid):
        result = set_display_range_limits(edid, min_h_rate_khz=30)
        assert self._get_fd_bytes(result)[2] == 30

    def test_max_h_rate_khz(self, edid):
        result = set_display_range_limits(edid, max_h_rate_khz=150)
        assert self._get_fd_bytes(result)[3] == 150

    def test_max_pixel_clock_mhz(self, edid):
        result = set_display_range_limits(edid, max_pixel_clock_mhz=600)
        assert self._get_fd_bytes(result)[4] == 60  # 600 / 10

    def test_boundary_v_rate_1(self, edid):
        result = set_display_range_limits(edid, min_v_rate_hz=1)
        assert self._get_fd_bytes(result)[0] == 1

    def test_boundary_v_rate_255(self, edid):
        result = set_display_range_limits(edid, max_v_rate_hz=255)
        assert self._get_fd_bytes(result)[1] == 255

    def test_reject_v_rate_0(self, edid):
        with pytest.raises(ValueError, match="min_v_rate_hz"):
            set_display_range_limits(edid, min_v_rate_hz=0)

    def test_reject_v_rate_256(self, edid):
        with pytest.raises(ValueError, match="max_v_rate_hz"):
            set_display_range_limits(edid, max_v_rate_hz=256)

    def test_reject_h_rate_0(self, edid):
        with pytest.raises(ValueError, match="min_h_rate_khz"):
            set_display_range_limits(edid, min_h_rate_khz=0)

    def test_reject_h_rate_256(self, edid):
        with pytest.raises(ValueError, match="max_h_rate_khz"):
            set_display_range_limits(edid, max_h_rate_khz=256)

    def test_reject_pixel_clock_too_low(self, edid):
        with pytest.raises(ValueError, match="max_pixel_clock_mhz"):
            set_display_range_limits(edid, max_pixel_clock_mhz=0)

    def test_reject_pixel_clock_too_high(self, edid):
        with pytest.raises(ValueError, match="max_pixel_clock_mhz"):
            set_display_range_limits(edid, max_pixel_clock_mhz=2560)

    def test_reject_pixel_clock_not_multiple_10(self, edid):
        with pytest.raises(ValueError, match="multiple of 10"):
            set_display_range_limits(edid, max_pixel_clock_mhz=15)

    def test_none_preserves(self, edid):
        original = self._get_fd_bytes(edid)
        result = set_display_range_limits(edid)
        assert self._get_fd_bytes(result) == original


# ═══════════════════════════════════════════════════════════════════════════════
# 16. add_audio_format SAD encoding (kills 33 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAddAudioFormat:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _make_room(self, edid):
        """Remove audio entries to make room in the CTA block."""
        result = edid
        while len(result.cta.audio_data_block) > 0:
            result = remove_audio_format(result, 0)
        return result

    def test_lpcm_2ch_48khz_16bit(self, edid):
        """LPCM format_code=1, 2 channels, 48 kHz, 16-bit."""
        edid = self._make_room(edid)
        orig_count = len(edid.cta.audio_data_block)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        assert len(result.cta.audio_data_block) == orig_count + 1

    def test_sad_byte0_encoding(self, edid):
        """SAD byte 0: format_code in bits 6:3, (channels-1) in bits 2:0."""
        edid = self._make_room(edid)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        last_af = result.cta.audio_data_block[-1]
        assert last_af.format_code == 1
        assert last_af.max_channels == 2

    def test_sad_byte1_sample_rate_bitmask(self, edid):
        """Multiple sample rates produce correct bitmask."""
        edid = self._make_room(edid)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[32, 48, 96], bit_depths=[16],
        )
        last_af = result.cta.audio_data_block[-1]
        assert 32 in last_af.sample_rates_khz
        assert 48 in last_af.sample_rates_khz
        assert 96 in last_af.sample_rates_khz

    def test_lpcm_bit_depth_flags(self, edid):
        """LPCM bit depths: 16=0x01, 20=0x02, 24=0x04."""
        edid = self._make_room(edid)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16, 20, 24],
        )
        last_af = result.cta.audio_data_block[-1]
        assert 16 in last_af.bit_depths
        assert 20 in last_af.bit_depths
        assert 24 in last_af.bit_depths

    def test_compressed_max_bitrate(self, edid):
        """Compressed format: max_bitrate_kbps // 8 stored in SAD byte 2."""
        edid = self._make_room(edid)
        result = add_audio_format(
            edid, format_code=2, channels=2,
            sample_rates_khz=[48], max_bitrate_kbps=640,
        )
        last_af = result.cta.audio_data_block[-1]
        assert last_af.max_bitrate_kbps == 640

    def test_format_code_boundary(self, edid):
        with pytest.raises(ValueError, match="format_code"):
            add_audio_format(edid, format_code=0, channels=1, sample_rates_khz=[48])
        with pytest.raises(ValueError, match="format_code"):
            add_audio_format(edid, format_code=16, channels=1, sample_rates_khz=[48])

    def test_channels_boundary(self, edid):
        with pytest.raises(ValueError, match="channels"):
            add_audio_format(edid, format_code=1, channels=0, sample_rates_khz=[48])
        with pytest.raises(ValueError, match="channels"):
            add_audio_format(edid, format_code=1, channels=9, sample_rates_khz=[48])

    def test_unsupported_sample_rate(self, edid):
        with pytest.raises(ValueError, match="sample rate"):
            add_audio_format(edid, format_code=1, channels=2, sample_rates_khz=[99])

    def test_invalid_bit_depth(self, edid):
        with pytest.raises(ValueError, match="bit depth"):
            add_audio_format(
                edid, format_code=1, channels=2,
                sample_rates_khz=[48], bit_depths=[32],
            )

    def test_compressed_default_sad2_zero(self, edid):
        """Compressed format without max_bitrate_kbps defaults to 0."""
        edid = self._make_room(edid)
        result = add_audio_format(
            edid, format_code=2, channels=2, sample_rates_khz=[48],
        )
        last_af = result.cta.audio_data_block[-1]
        assert last_af.max_bitrate_kbps == 0

    def test_format_code_boundary_valid(self, edid):
        """format_code=1 and format_code=15 are valid."""
        edid = self._make_room(edid)
        add_audio_format(edid, format_code=1, channels=1, sample_rates_khz=[48], bit_depths=[16])
        add_audio_format(edid, format_code=15, channels=1, sample_rates_khz=[48], format_code_extension=7)

    def test_channels_boundary_valid(self, edid):
        """channels=1 and channels=8 are valid."""
        edid = self._make_room(edid)
        add_audio_format(edid, format_code=1, channels=1, sample_rates_khz=[48], bit_depths=[16])
        add_audio_format(edid, format_code=1, channels=8, sample_rates_khz=[48], bit_depths=[16])


# ═══════════════════════════════════════════════════════════════════════════════
# 17. remove_audio_format (kills 23 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestRemoveAudioFormat:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_remove_first_sad(self, edid):
        orig_count = len(edid.cta.audio_data_block)
        if orig_count > 0:
            result = remove_audio_format(edid, 0)
            assert len(result.cta.audio_data_block) == orig_count - 1

    def test_remove_last_sad(self, edid):
        orig_count = len(edid.cta.audio_data_block)
        if orig_count > 1:
            result = remove_audio_format(edid, orig_count - 1)
            assert len(result.cta.audio_data_block) == orig_count - 1

    def test_remove_out_of_range_neg(self, edid):
        with pytest.raises(ValueError, match="index"):
            remove_audio_format(edid, -1)

    def test_remove_out_of_range_high(self, edid):
        count = len(edid.cta.audio_data_block)
        with pytest.raises(ValueError, match="index"):
            remove_audio_format(edid, count)

    def test_remove_all_sads_removes_block(self, edid):
        """Removing the only SAD removes the entire ADB."""
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        count = len(edid.cta.audio_data_block)
        result = edid
        for _ in range(count):
            result = remove_audio_format(result, 0)
        # Now there should be no audio block
        cta = result.cta.raw
        assert find_cta_data_block(cta, TAG_AUDIO) is None


# ═══════════════════════════════════════════════════════════════════════════════
# 18. add_video_mode / remove_video_mode (kills 23+16 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestVideoMode:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _make_room(self, edid):
        """Remove a video mode to make room."""
        if len(edid.cta.video_data_block) > 1:
            vic = edid.cta.video_data_block[-1].vic
            return remove_video_mode(edid, vic)
        return edid

    def test_add_vic_basic(self, edid):
        edid = self._make_room(edid)
        existing_vics = {vdb.vic for vdb in edid.cta.video_data_block}
        new_vic = 1
        for v in range(1, 256):
            if v not in existing_vics:
                new_vic = v
                break
        result = add_video_mode(edid, new_vic)
        new_vics = {vdb.vic for vdb in result.cta.video_data_block}
        assert new_vic in new_vics

    def test_add_vic_native_flag(self, edid):
        """native=True sets bit 7 of VIC byte."""
        edid = self._make_room(edid)
        existing_vics = {vdb.vic for vdb in edid.cta.video_data_block}
        new_vic = 1
        for v in range(1, 256):
            if v not in existing_vics:
                new_vic = v
                break
        result = add_video_mode(edid, new_vic, native=True)
        found = [vdb for vdb in result.cta.video_data_block if vdb.vic == new_vic]
        assert len(found) == 1
        assert found[0].native is True

    def test_add_duplicate_vic_rejected(self, edid):
        existing = edid.cta.video_data_block[0].vic
        with pytest.raises(ValueError, match="already present"):
            add_video_mode(edid, existing)

    def test_vic_boundary(self, edid):
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(edid, 0)
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(edid, 256)

    def test_remove_vic(self, edid):
        vic_to_remove = edid.cta.video_data_block[0].vic
        result = remove_video_mode(edid, vic_to_remove)
        remaining_vics = {vdb.vic for vdb in result.cta.video_data_block}
        assert vic_to_remove not in remaining_vics

    def test_remove_nonexistent_vic(self, edid):
        existing_vics = {vdb.vic for vdb in edid.cta.video_data_block}
        missing_vic = 1
        for v in range(1, 256):
            if v not in existing_vics:
                missing_vic = v
                break
        with pytest.raises(ValueError, match="not found"):
            remove_video_mode(edid, missing_vic)

    def test_remove_vic_boundary(self, edid):
        with pytest.raises(ValueError, match="VIC must be a defined"):
            remove_video_mode(edid, 0)
        with pytest.raises(ValueError, match="VIC must be a defined"):
            remove_video_mode(edid, 256)


# ═══════════════════════════════════════════════════════════════════════════════
# 19. set_base_features (kills 31 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestBaseFeatures:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_screen_width_cm(self, edid):
        result = set_base_features(edid, screen_width_cm=120)
        assert result.base.raw[21] == 120

    def test_screen_height_cm(self, edid):
        result = set_base_features(edid, screen_height_cm=68)
        assert result.base.raw[22] == 68

    def test_gamma(self, edid):
        result = set_base_features(edid, gamma=2.2)
        assert result.base.raw[23] == round(2.2 * 100 - 100)

    def test_dpms_standby_on(self, edid):
        result = set_base_features(edid, dpms_standby=True)
        assert result.base.raw[24] & 0x80 == 0x80

    def test_dpms_standby_off(self, edid):
        result = set_base_features(edid, dpms_standby=False)
        assert result.base.raw[24] & 0x80 == 0x00

    def test_dpms_suspend_on(self, edid):
        result = set_base_features(edid, dpms_suspend=True)
        assert result.base.raw[24] & 0x40 == 0x40

    def test_dpms_suspend_off(self, edid):
        result = set_base_features(edid, dpms_suspend=False)
        assert result.base.raw[24] & 0x40 == 0x00

    def test_dpms_active_off_on(self, edid):
        result = set_base_features(edid, dpms_active_off=True)
        assert result.base.raw[24] & 0x20 == 0x20

    def test_dpms_active_off_off(self, edid):
        result = set_base_features(edid, dpms_active_off=False)
        assert result.base.raw[24] & 0x20 == 0x00

    def test_screen_width_boundary(self, edid):
        result = set_base_features(edid, screen_width_cm=0)
        assert result.base.raw[21] == 0
        result = set_base_features(edid, screen_width_cm=255)
        assert result.base.raw[21] == 255
        with pytest.raises(ValueError, match="screen_width_cm"):
            set_base_features(edid, screen_width_cm=-1)
        with pytest.raises(ValueError, match="screen_width_cm"):
            set_base_features(edid, screen_width_cm=256)

    def test_screen_height_boundary(self, edid):
        with pytest.raises(ValueError, match="screen_height_cm"):
            set_base_features(edid, screen_height_cm=-1)
        with pytest.raises(ValueError, match="screen_height_cm"):
            set_base_features(edid, screen_height_cm=256)

    def test_gamma_boundary(self, edid):
        result = set_base_features(edid, gamma=1.0)
        assert result.base.raw[23] == 0
        result = set_base_features(edid, gamma=3.54)
        assert result.base.raw[23] == 254
        with pytest.raises(ValueError, match="gamma"):
            set_base_features(edid, gamma=0.9)
        with pytest.raises(ValueError, match="gamma"):
            set_base_features(edid, gamma=3.55)

    # ---- W7.A: digital_bit_depth byte-write mutation killers ----------------
    #
    # Target formula:
    #     ba[20] = (ba[20] & 0x8F) | ((digital_bit_depth & 0x07) << 4)
    # Mutants killed:
    #   - 0x8F -> any other mask (e.g. 0x7F, 0xFF, 0x0F) drops bit 7 or
    #     fails to clear bits 4-6.
    #   - 0x07 -> 0 / 0x0F / etc. changes the masked width.
    #   - shift << 4 -> << 3 / << 5 / 0 places bits in the wrong nibble.
    #   - & -> | / ^ corrupts preservation.

    @pytest.fixture
    def digital14(self, edid):
        from edid_wizard.layout import checksum_block
        from edid_wizard.parser import parse_edid

        data = bytearray(edid.raw)
        data[19] = 4
        data[20] = 0x85  # Digital DisplayPort
        data[:128] = checksum_block(bytes(data[:128]))
        return parse_edid(bytes(data))

    def test_digital_bit_depth_clears_existing_bits_before_write(self, digital14):
        """0x8F mask must clear bits 4-6 even if previously set."""
        # First set bits 4-6 to a non-zero value, then overwrite with 0.
        seeded = set_base_features(digital14, digital_bit_depth=6)
        assert (seeded.raw[20] >> 4) & 0x07 == 6
        # Now write 0 — would fail if mask kept the old bits via OR.
        cleared = set_base_features(seeded, digital_bit_depth=0)
        assert (cleared.raw[20] >> 4) & 0x07 == 0

    def test_digital_bit_depth_preserves_bit_7_digital_flag(self, digital14):
        """0x8F mask retains bit 7 (digital flag must remain 1)."""
        for value in range(7):
            result = set_base_features(digital14, digital_bit_depth=value)
            assert result.raw[20] & 0x80 == 0x80, (
                f"bit 7 cleared for digital_bit_depth={value}"
            )

    def test_digital_bit_depth_preserves_low_nibble_interface(self, digital14):
        """0x8F mask retains bits 0-3 (digital interface code)."""
        original_low = digital14.raw[20] & 0x0F
        for value in range(7):
            result = set_base_features(digital14, digital_bit_depth=value)
            assert result.raw[20] & 0x0F == original_low

    def test_digital_bit_depth_shift_lands_in_bits_4_to_6(self, digital14):
        """Shift count 4 places value in bits 4-6, not bits 3-5 or 5-7."""
        # Value 1 -> 0b001_0000 = 0x10 in the masked region.
        result = set_base_features(digital14, digital_bit_depth=1)
        bits_4_to_6 = (result.raw[20] >> 4) & 0x07
        assert bits_4_to_6 == 1
        # Verify bit 3 (would be set if shift was 3) is unchanged
        assert result.raw[20] & 0x08 == digital14.raw[20] & 0x08
        # Verify bit 7 (would be touched if shift was 5 with value=4) preserved
        assert result.raw[20] & 0x80 == digital14.raw[20] & 0x80

    def test_digital_bit_depth_rejects_reserved_and_overflow(self, digital14):
        for value in (7, 8, 15):
            with pytest.raises(ValueError, match="digital_bit_depth"):
                set_base_features(digital14, digital_bit_depth=value)
        assert digital14.raw[20] == 0x85
        result = set_base_features(digital14, digital_bit_depth=6)
        assert result.raw[20] == 0xE5

class TestChromaticity:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _read_chromaticity_10bit(self, edid, index):
        """Read one of the 8 chromaticity 10-bit values."""
        base = edid.base.raw
        low1 = base[25]
        low2 = base[26]
        if index < 4:
            return (base[27 + index] << 2) | ((low1 >> (6 - 2 * index)) & 0x03)
        else:
            return (base[27 + index] << 2) | ((low2 >> (6 - 2 * (index - 4))) & 0x03)

    def test_red_x_encoding(self, edid):
        result = set_chromaticity(edid, red_x=0.640)
        val = self._read_chromaticity_10bit(result, 0)
        assert val == round(0.640 * 1024)

    def test_red_y_encoding(self, edid):
        result = set_chromaticity(edid, red_y=0.330)
        val = self._read_chromaticity_10bit(result, 1)
        assert val == round(0.330 * 1024)

    def test_green_x_encoding(self, edid):
        result = set_chromaticity(edid, green_x=0.300)
        val = self._read_chromaticity_10bit(result, 2)
        assert val == round(0.300 * 1024)

    def test_blue_x_encoding(self, edid):
        result = set_chromaticity(edid, blue_x=0.150)
        val = self._read_chromaticity_10bit(result, 4)
        assert val == round(0.150 * 1024)

    def test_white_x_encoding(self, edid):
        result = set_chromaticity(edid, white_x=0.3127)
        val = self._read_chromaticity_10bit(result, 6)
        assert val == round(0.3127 * 1024)

    def test_white_y_encoding(self, edid):
        result = set_chromaticity(edid, white_y=0.329)
        val = self._read_chromaticity_10bit(result, 7)
        assert val == round(0.329 * 1024)

    def test_boundary_0(self, edid):
        result = set_chromaticity(edid, red_x=0.0)
        assert self._read_chromaticity_10bit(result, 0) == 0

    def test_boundary_1(self, edid):
        result = set_chromaticity(edid, red_x=1.0)
        val = self._read_chromaticity_10bit(result, 0)
        assert val == 1023  # clamped

    def test_out_of_range(self, edid):
        with pytest.raises(ValueError, match="0.0-1.0"):
            set_chromaticity(edid, red_x=-0.1)
        with pytest.raises(ValueError, match="0.0-1.0"):
            set_chromaticity(edid, red_x=1.1)

    def test_none_preserves(self, edid):
        original = [self._read_chromaticity_10bit(edid, i) for i in range(8)]
        result = set_chromaticity(edid)
        for i in range(8):
            assert self._read_chromaticity_10bit(result, i) == original[i]


# ═══════════════════════════════════════════════════════════════════════════════
# 21. set_hdmi_latency encoding (kills 22 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestHdmiLatency:
    @pytest.fixture
    def edid(self, lg_g4):
        from tests.hdmi_lab import room_for_latency

        return room_for_latency(lg_g4)

    def _get_hdmi_payload_byte(self, edid, offset):
        from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
        cta = edid.cta.raw
        off = find_hdmi_vsdb_header_offset(cta)
        assert off is not None
        return cta[off + 1 + offset]

    def test_video_latency_encoding(self, edid):
        """Latency encoding: (ms // 2) + 1."""
        result = set_hdmi_latency(edid, video_ms=100)
        assert self._get_hdmi_payload_byte(result, 8) == 51  # (100/2)+1

    def test_audio_latency_encoding(self, edid):
        result = set_hdmi_latency(edid, audio_ms=200)
        assert self._get_hdmi_payload_byte(result, 9) == 101  # (200/2)+1

    def test_latency_zero(self, edid):
        result = set_hdmi_latency(edid, video_ms=0)
        assert self._get_hdmi_payload_byte(result, 8) == 1  # (0/2)+1

    def test_latency_max_500(self, edid):
        result = set_hdmi_latency(edid, video_ms=500)
        assert self._get_hdmi_payload_byte(result, 8) == 251  # (500/2)+1

    def test_latency_present_flag_set(self, edid):
        """Setting progressive latency sets Latency_Fields_Present (byte 7, bit 7)."""
        result = set_hdmi_latency(edid, video_ms=100)
        assert self._get_hdmi_payload_byte(result, 7) & 0x80 == 0x80

    def test_interlaced_latency_flags(self, edid):
        """Setting interlaced latency sets both latency present flags."""
        result = set_hdmi_latency(edid, interlaced_video_ms=100)
        byte7 = self._get_hdmi_payload_byte(result, 7)
        assert byte7 & 0x80 == 0x80  # Latency_Fields_Present
        assert byte7 & 0x40 == 0x40  # I_Latency_Fields_Present

    def test_interlaced_video_encoding(self, edid):
        result = set_hdmi_latency(edid, interlaced_video_ms=50)
        assert self._get_hdmi_payload_byte(result, 10) == 26  # (50/2)+1

    def test_interlaced_audio_encoding(self, edid):
        result = set_hdmi_latency(edid, interlaced_audio_ms=60)
        assert self._get_hdmi_payload_byte(result, 11) == 31  # (60/2)+1

    def test_boundary_reject_501(self, edid):
        with pytest.raises(ValueError, match="video_ms"):
            set_hdmi_latency(edid, video_ms=501)

    def test_boundary_reject_odd(self, edid):
        with pytest.raises(ValueError, match="video_ms"):
            set_hdmi_latency(edid, video_ms=3)

    def test_no_args_returns_same(self, edid):
        """No latency args → return edid unchanged."""
        result = set_hdmi_latency(edid)
        assert result.raw == edid.raw


# ═══════════════════════════════════════════════════════════════════════════════
# 22. set_max_frl_rate (kills FRL mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestMaxFrlRate:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _get_frl_byte(self, edid):
        from edid_wizard.modifier._common import find_hf_vsdb_header_offset
        cta = edid.cta.raw
        off = find_hf_vsdb_header_offset(cta)
        return cta[off + 1 + 6]

    def test_frl_rate_encoding(self, edid):
        for rate in [0, 1, 3, 6]:
            result = set_max_frl_rate(edid, rate)
            assert (self._get_frl_byte(result) >> 4) & 0x0F == rate

    def test_frl_rate_boundary(self, edid):
        for rate in [-1, 10, 15]:
            with pytest.raises(ValueError, match="0-9"):
                set_max_frl_rate(edid, rate)


# ═══════════════════════════════════════════════════════════════════════════════
# 23. validate_frl_rate (kills 2 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestValidateFrlRate:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_warning_when_exceeds_current(self, edid):
        if edid.cta and edid.cta.hf_vsdb:
            current = edid.cta.hf_vsdb.max_frl_rate
            warnings = validate_frl_rate(edid, current + 1)
            assert len(warnings) >= 1
            assert "exceeds" in warnings[0].lower() or "Proposed" in warnings[0]

    def test_no_warning_at_current(self, edid):
        if edid.cta and edid.cta.hf_vsdb:
            current = edid.cta.hf_vsdb.max_frl_rate
            warnings = validate_frl_rate(edid, current)
            # Should have no warning about exceeding
            assert not any("exceeds" in w.lower() for w in warnings)


# ═══════════════════════════════════════════════════════════════════════════════
# 24. set_standard_timings encoding (kills 7 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestStandardTimings:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_encoding_h_active(self, edid):
        result = set_standard_timings(edid, [(1024, "4:3", 60)])
        # byte 0 = (h_active - 248) // 8 = (1024-248)//8 = 97
        assert result.base.raw[38] == 97

    def test_encoding_aspect_refresh(self, edid):
        result = set_standard_timings(edid, [(1024, "4:3", 75)])
        # byte 1 = (aspect_code << 6) | (refresh - 60) = (1 << 6) | 15 = 79
        assert result.base.raw[39] == 79

    def test_unused_slots_padded(self, edid):
        result = set_standard_timings(edid, [(1024, "4:3", 60)])
        # Slots 1-7 should be 0x01 0x01
        for i in range(1, 8):
            offset = 38 + i * 2
            assert result.base.raw[offset] == 0x01
            assert result.base.raw[offset + 1] == 0x01

    def test_max_8_entries(self, edid):
        with pytest.raises(ValueError, match="8"):
            timings = [(256, "4:3", 60)] * 9
            set_standard_timings(edid, timings)

    def test_invalid_aspect_ratio(self, edid):
        with pytest.raises(ValueError, match="aspect_ratio"):
            set_standard_timings(edid, [(1024, "3:2", 60)])

    def test_h_active_boundary(self, edid):
        # Valid: 256
        set_standard_timings(edid, [(256, "4:3", 60)])
        # Valid: 2288
        set_standard_timings(edid, [(2288, "4:3", 60)])
        # Invalid
        with pytest.raises(ValueError, match="h_active"):
            set_standard_timings(edid, [(248, "4:3", 60)])

    def test_refresh_rate_boundary(self, edid):
        set_standard_timings(edid, [(1024, "4:3", 60)])
        set_standard_timings(edid, [(1024, "4:3", 123)])
        with pytest.raises(ValueError, match="refresh_rate"):
            set_standard_timings(edid, [(1024, "4:3", 59)])
        with pytest.raises(ValueError, match="refresh_rate"):
            set_standard_timings(edid, [(1024, "4:3", 124)])

    def test_all_aspect_ratios(self, edid):
        """Verify each aspect ratio code maps correctly."""
        for ratio, code in _ASPECT_RATIO_TO_CODE.items():
            result = set_standard_timings(edid, [(1024, ratio, 60)])
            assert (result.base.raw[39] >> 6) & 0x03 == code


# ═══════════════════════════════════════════════════════════════════════════════
# 25. set_established_timings (kills 2 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestEstablishedTimings:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_set_single_timing(self, edid):
        result = set_established_timings(edid, ["640x480@60"])
        # 640x480@60 is byte 35, bit 5
        assert result.base.raw[35] & (1 << 5) != 0
        # All other bits should be 0
        assert result.base.raw[35] & ~(1 << 5) == 0
        assert result.base.raw[36] == 0
        assert result.base.raw[37] == 0

    def test_set_multiple_timings(self, edid):
        result = set_established_timings(edid, ["640x480@60", "1024x768@60"])
        assert result.base.raw[35] & (1 << 5) != 0  # 640x480@60
        assert result.base.raw[36] & (1 << 3) != 0  # 1024x768@60

    def test_clear_all_timings(self, edid):
        result = set_established_timings(edid, [])
        assert result.base.raw[35] == 0
        assert result.base.raw[36] == 0
        assert result.base.raw[37] == 0

    def test_invalid_timing_label(self, edid):
        with pytest.raises(ValueError, match="Unknown"):
            set_established_timings(edid, ["9999x9999@999"])


# ═══════════════════════════════════════════════════════════════════════════════
# 26. DisplayID timing (kills 67 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDisplayIdTiming:
    """Check the parsed field and the first Type I timing in the LG fixture."""

    @pytest.fixture
    def edid(self, lg_g4):
        assert lg_g4.displayid is not None
        assert len(lg_g4.displayid.timings) == 3
        return lg_g4

    @staticmethod
    def _timing(result):
        assert result.displayid is not None
        # The first timing starts at byte 8 of the fourth 128-byte block.
        block = result.raw[3 * BLOCK_SIZE:4 * BLOCK_SIZE]
        assert block[:8] == bytes.fromhex("70 12 79 00 00 03 01 3c")
        return block[8:28]

    def test_set_pixel_clock(self, edid):
        result = set_displayid_timing(edid, 0, pixel_clock_khz=594000)
        assert int.from_bytes(self._timing(result)[:3], "little") == 59399
        assert result.displayid.timings[0].pixel_clock_khz == 594000

    @pytest.mark.parametrize("width", [3824, 3840])
    def test_set_h_active(self, edid, width):
        result = set_displayid_timing(edid, 0, h_active=width)
        assert int.from_bytes(self._timing(result)[4:6], "little") == width - 1
        assert result.displayid.timings[0].h_active == width

    @pytest.mark.parametrize("height", [2144, 2160])
    def test_set_v_active(self, edid, height):
        result = set_displayid_timing(edid, 0, v_active=height)
        assert int.from_bytes(self._timing(result)[12:14], "little") == height - 1
        assert result.displayid.timings[0].v_active == height

    def test_set_interlaced(self, edid):
        result = set_displayid_timing(edid, 0, interlaced=True)
        assert self._timing(result)[3] & 0x10
        assert result.displayid.timings[0].interlaced is True

    def test_set_not_interlaced(self, edid):
        interlaced = set_displayid_timing(edid, 0, interlaced=True)
        result = set_displayid_timing(interlaced, 0, interlaced=False)
        assert self._timing(result)[3] & 0x10 == 0
        assert result.displayid.timings[0].interlaced is False
        assert result.raw == edid.raw

    def test_set_h_sync_positive(self, edid):
        negative = set_displayid_timing(edid, 0, h_sync_positive=False)
        assert self._timing(negative)[9] & 0x80 == 0
        result = set_displayid_timing(negative, 0, h_sync_positive=True)
        assert self._timing(result)[9] & 0x80
        assert result.displayid.timings[0].h_sync_positive is True
        assert result.raw == edid.raw

    def test_set_v_sync_positive(self, edid):
        result = set_displayid_timing(edid, 0, v_sync_positive=True)
        assert self._timing(result)[17] & 0x80
        assert result.displayid.timings[0].v_sync_positive is True

    def test_index_out_of_range(self, edid):
        with pytest.raises(ValueError, match="index"):
            set_displayid_timing(edid, 999)

    def test_index_negative(self, edid):
        with pytest.raises(ValueError, match="index"):
            set_displayid_timing(edid, -1)

    def test_none_preserves_all(self, edid):
        assert set_displayid_timing(edid, 0).raw == edid.raw

    @pytest.mark.parametrize(
        "field, value, offset",
        [
            ("h_blank", 100, 6),
            ("v_blank", 50, 14),
            ("h_front_porch", 88, 8),
            ("h_sync_width", 44, 10),
            ("v_front_porch", 4, 16),
            ("v_sync_width", 5, 18),
            ("v_sync_width", 6, 18),
        ],
    )
    def test_timing_field_bytes(self, edid, field, value, offset):
        changes = {field: value}
        if field.endswith("_front_porch"):
            changes[field[0] + "_sync_positive"] = False
        result = set_displayid_timing(edid, 0, **changes)
        encoded = self._timing(result)[offset:offset + 2]
        assert int.from_bytes(encoded, "little") == value - 1
        assert getattr(result.displayid.timings[0], field) == value


# ═══════════════════════════════════════════════════════════════════════════════
# 27. DisplayID product identity (kills 26 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDisplayIdProductIdentity:
    """Test DisplayID product identity using a synthetic EDID with product ID block."""

    @pytest.fixture
    def edid_with_pid(self, lg_g4):
        """Build an EDID from the LG G4 but inject a product identity block (tag 0x00)
        into the DisplayID extension, replacing unused space."""
        from edid_wizard.layout import displayid_records, pack_displayid
        from edid_wizard.modifier.displayid import _rebuild_displayid_edid

        source = lg_g4.displayid.raw
        payload = b"GSM" + bytes.fromhex("0100 00000000 00 18 04") + b"Test"
        rows = [bytes([0x00, 0x00, len(payload)]) + payload]
        rows.extend(r.wire for r in displayid_records(source))
        return _rebuild_displayid_edid(lg_g4, lg_g4.displayid_index, pack_displayid(source, rows))

    def test_set_product_code(self, edid_with_pid):
        result = set_displayid_product_identity(edid_with_pid, product_code=0x1234)
        from edid_wizard.modifier.displayid import _find_displayid_block_index, _find_displayid_data_block
        bi = _find_displayid_block_index(result)
        block = result.raw[bi * 128:(bi + 1) * 128]
        loc = _find_displayid_data_block(block, 0x00)
        _, po, _ = loc
        assert block[po + 3] == 0x34  # low byte
        assert block[po + 4] == 0x12  # high byte

    def test_set_serial_number(self, edid_with_pid):
        result = set_displayid_product_identity(edid_with_pid, serial_number=0xDEADBEEF)
        from edid_wizard.modifier.displayid import _find_displayid_block_index, _find_displayid_data_block
        bi = _find_displayid_block_index(result)
        block = result.raw[bi * 128:(bi + 1) * 128]
        loc = _find_displayid_data_block(block, 0x00)
        _, po, _ = loc
        serial = block[po + 5] | (block[po + 6] << 8) | (block[po + 7] << 16) | (block[po + 8] << 24)
        assert serial == 0xDEADBEEF

    def test_set_model_year(self, edid_with_pid):
        result = set_displayid_product_identity(edid_with_pid, model_year=2024)
        from edid_wizard.modifier.displayid import _find_displayid_block_index, _find_displayid_data_block
        bi = _find_displayid_block_index(result)
        block = result.raw[bi * 128:(bi + 1) * 128]
        loc = _find_displayid_data_block(block, 0x00)
        _, po, _ = loc
        assert block[po + 10] == 24  # 2024 - 2000

    def test_set_manufacturer(self, edid_with_pid):
        result = set_displayid_product_identity(edid_with_pid, manufacturer="ABC")
        assert result.displayid.product_identity.manufacturer == "ABC"
        assert result.displayid.data_blocks[0].payload[:3] == b"ABC"

    def test_set_model_string(self, edid_with_pid):
        result = set_displayid_product_identity(edid_with_pid, model_string="Hi")
        from edid_wizard.modifier.displayid import _find_displayid_block_index, _find_displayid_data_block
        bi = _find_displayid_block_index(result)
        block = result.raw[bi * 128:(bi + 1) * 128]
        loc = _find_displayid_data_block(block, 0x00)
        _, po, _ = loc
        assert block[po + 11] == 2
        model_start = po + 12
        assert block[model_start:model_start + 2] == b"Hi"

    def test_product_code_boundary(self, edid_with_pid):
        with pytest.raises(ValueError, match="product_code"):
            set_displayid_product_identity(edid_with_pid, product_code=-1)
        with pytest.raises(ValueError, match="product_code"):
            set_displayid_product_identity(edid_with_pid, product_code=0x10000)

    def test_serial_number_boundary(self, edid_with_pid):
        with pytest.raises(ValueError, match="serial_number"):
            set_displayid_product_identity(edid_with_pid, serial_number=-1)
        with pytest.raises(ValueError, match="serial_number"):
            set_displayid_product_identity(edid_with_pid, serial_number=0x100000000)

    def test_model_year_boundary(self, edid_with_pid):
        set_displayid_product_identity(edid_with_pid, model_year=2000)  # valid min
        set_displayid_product_identity(edid_with_pid, model_year=2255)  # valid max
        with pytest.raises(ValueError, match="model_year"):
            set_displayid_product_identity(edid_with_pid, model_year=1999)

    def test_manufacturer_invalid(self, edid_with_pid):
        with pytest.raises(ValueError, match="[Mm]anufacturer"):
            set_displayid_product_identity(edid_with_pid, manufacturer="ab")
        with pytest.raises(ValueError, match="[Mm]anufacturer"):
            set_displayid_product_identity(edid_with_pid, manufacturer="abc")  # lowercase

    def test_none_preserves_all(self, edid_with_pid):
        """Passing all None preserves existing bytes."""
        from edid_wizard.modifier.displayid import _find_displayid_block_index, _find_displayid_data_block
        bi = _find_displayid_block_index(edid_with_pid)
        orig_block = edid_with_pid.raw[bi * 128:(bi + 1) * 128]
        result = set_displayid_product_identity(edid_with_pid)
        new_block = result.raw[bi * 128:(bi + 1) * 128]
        loc = _find_displayid_data_block(orig_block, 0x00)
        _, po, pl = loc
        assert orig_block[po:po + pl] == new_block[po:po + pl]


# ═══════════════════════════════════════════════════════════════════════════════
# 28. DTD add/remove CTA (kills ~37 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDtdAddRemoveCta:
    @pytest.fixture
    def timing(self):
        return {key: value for key, value in TestEncodeDtd.DTD_PARAMS.items() if not key.endswith("_image_size_mm")}

    def test_add_dtd_cta(self, lg_g4, timing):
        with pytest.raises(ValueError, match="No room for another DTD in CTA"):
            add_detailed_timing(lg_g4, target="cta", **timing)
        empty = parse_edid(_make_base_block() + _make_cta_block())
        result = add_detailed_timing(empty, target="cta", **timing)
        assert result.base.raw == empty.base.raw
        (added,) = result.cta.detailed_timings
        assert {key: getattr(added, key) for key in timing} == timing

    def test_add_dtd_base(self, lg_g4, timing):
        with pytest.raises(ValueError, match="No empty descriptor slot"):
            add_detailed_timing(lg_g4, **timing)
        available = remove_detailed_timing(lg_g4, 0, target="base")
        result = add_detailed_timing(available, **timing)
        assert result.raw[BLOCK_SIZE:] == available.raw[BLOCK_SIZE:]
        assert result.base.detailed_timings[:-1] == available.base.detailed_timings
        added = result.base.detailed_timings[-1]
        assert {key: getattr(added, key) for key in timing} == timing

    def test_add_dtd_invalid_target(self, lg_g4, timing):
        with pytest.raises(ValueError, match="'base', 'cta' or 'vtb'"):
            add_detailed_timing(lg_g4, target="invalid", **timing)

    def test_remove_dtd_cta(self, lg_g4, timing):
        with pytest.raises(ValueError, match="DTD index 0 out of range"):
            remove_detailed_timing(lg_g4, 0, target="cta")
        empty = parse_edid(_make_base_block() + _make_cta_block())
        populated = add_detailed_timing(empty, target="cta", **timing)
        assert remove_detailed_timing(populated, 0, target="cta").raw == empty.raw

    def test_remove_dtd_invalid_target(self, lg_g4):
        with pytest.raises(ValueError, match="'base', 'cta' or 'vtb'"):
            remove_detailed_timing(lg_g4, 0, target="invalid")

    def test_default_target_is_base(self, lg_g4):
        result = remove_detailed_timing(lg_g4, 0)
        assert result.base.detailed_timings == lg_g4.base.detailed_timings[1:]
        # This removes the sole native DTD. Only the global CTA count and its checksum change outside the base.
        expected = bytearray(lg_g4.raw)
        assert expected[259] == 0xF1
        expected[259] = 0xF0
        expected[383] = (expected[383] + 1) % 256
        assert result.raw[BLOCK_SIZE:] == expected[BLOCK_SIZE:]


# ═══════════════════════════════════════════════════════════════════════════════
# 29. set_detailed_timing (kills 14 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetDetailedTiming:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_replace_first_dtd(self, edid):
        result = set_detailed_timing(
            edid, 0,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
        )
        # Verify the DTD was written at offset 54
        dtd = result.base.raw[54:72]
        pc_val = dtd[0] | (dtd[1] << 8)
        assert pc_val == 148500 // 10

    def test_out_of_range_index(self, edid):
        with pytest.raises(ValueError, match="index"):
            set_detailed_timing(
                edid, 99,
                pixel_clock_khz=148500,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
            )

    def test_none_image_size_preserves(self, edid):
        """None image sizes preserve existing values."""
        old_base = edid.base.raw
        old_h_img = old_base[54 + 12] + ((old_base[54 + 14] >> 4) << 8)
        result = set_detailed_timing(
            edid, 0,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            h_image_size_mm=None,
        )
        new_base = result.base.raw
        new_h_img = new_base[54 + 12] + ((new_base[54 + 14] >> 4) << 8)
        assert new_h_img == old_h_img


# ═══════════════════════════════════════════════════════════════════════════════
# 30. HDMI physical address (quick coverage)
# ═══════════════════════════════════════════════════════════════════════════════

class TestHdmiPhysicalAddress:
    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_set_address(self, edid):
        result = set_hdmi_physical_address(edid, "1.2.3.4")
        from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
        cta = result.cta.raw
        off = find_hdmi_vsdb_header_offset(cta)
        assert cta[off + 1 + 3] == 0x12  # (1<<4)|2
        assert cta[off + 1 + 4] == 0x34  # (3<<4)|4

    def test_invalid_format(self, edid):
        with pytest.raises(ValueError, match="X.Y.Z.W"):
            set_hdmi_physical_address(edid, "1.2.3")

    def test_component_out_of_range(self, edid):
        with pytest.raises(ValueError, match="0-15"):
            set_hdmi_physical_address(edid, "1.2.3.16")


# ═══════════════════════════════════════════════════════════════════════════════
# 31. add_resolution_preset defaults (kills 5-6 mutants)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAddResolutionPreset:
    def test_basic_call(self, lg_g4):
        with pytest.raises(ValueError, match="No empty descriptor slot"):
            add_resolution_preset(lg_g4, 1920, 1080, 60.0)
        available = remove_detailed_timing(lg_g4, 0)
        result = add_resolution_preset(available, 1920, 1080, 60.0)
        explicit = add_resolution_preset(available, 1920, 1080, 60.0, method="cvt-rb2", target="base")
        assert result.raw == explicit.raw
        assert result.raw[BLOCK_SIZE:] == available.raw[BLOCK_SIZE:]
        assert result.base.detailed_timings[:-1] == available.base.detailed_timings
        added = result.base.detailed_timings[-1]
        assert (added.h_active, added.v_active, added.pixel_clock_khz) == (1920, 1080, 133320)

    def test_cta_target(self, lg_g4):
        with pytest.raises(ValueError, match="No room for another DTD in CTA"):
            add_resolution_preset(lg_g4, 1920, 1080, 60.0, target="cta")
        empty = parse_edid(_make_base_block() + _make_cta_block())
        result = add_resolution_preset(empty, 1920, 1080, 60.0, target="cta")
        assert result.base.raw == empty.base.raw
        (added,) = result.cta.detailed_timings
        assert (added.h_active, added.v_active, added.pixel_clock_khz) == (1920, 1080, 133320)

    def test_interlaced_default_false(self, lg_g4):
        available = remove_detailed_timing(lg_g4, 0)
        result = add_resolution_preset(available, 1920, 1080, 60.0)
        added = result.base.detailed_timings[-1]
        assert added.interlaced is False
        assert added.v_active == 1080
        assert result.base.raw[89] & 0x80 == 0


# ═══════════════════════════════════════════════════════════════════════════════
# 32. Additional error message string mutation killers
# ═══════════════════════════════════════════════════════════════════════════════

class TestErrorMessages:
    """Verify error messages contain specific parameter/context names."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_encode_dtd_h_active_in_message(self):
        with pytest.raises(ValueError, match="h_active"):
            _check_12bit("h_active", 5000)

    def test_encode_dtd_v_active_in_message(self):
        with pytest.raises(ValueError, match="v_active"):
            _check_12bit("v_active", 5000)

    def test_encode_dtd_h_blanking_in_message(self):
        with pytest.raises(ValueError, match="h_blanking"):
            _check_12bit("h_blanking", 5000)

    def test_encode_dtd_v_blanking_in_message(self):
        with pytest.raises(ValueError, match="v_blanking"):
            _check_12bit("v_blanking", 5000)

    def test_encode_dtd_h_front_porch_in_message(self):
        with pytest.raises(ValueError, match="h_front_porch"):
            _check_10bit("h_front_porch", 2000)

    def test_encode_dtd_h_sync_width_in_message(self):
        with pytest.raises(ValueError, match="h_sync_width"):
            _check_10bit("h_sync_width", 2000)

    def test_encode_dtd_v_front_porch_in_message(self):
        with pytest.raises(ValueError, match="v_front_porch"):
            _check_6bit("v_front_porch", 100)

    def test_encode_dtd_v_sync_width_in_message(self):
        with pytest.raises(ValueError, match="v_sync_width"):
            _check_6bit("v_sync_width", 100)

    def test_encode_dtd_h_image_size_mm_in_message(self):
        with pytest.raises(ValueError, match="h_image_size_mm"):
            _check_12bit("h_image_size_mm", 5000)

    def test_encode_dtd_v_image_size_mm_in_message(self):
        with pytest.raises(ValueError, match="v_image_size_mm"):
            _check_12bit("v_image_size_mm", 5000)

    def test_model_code_in_message(self, edid):
        with pytest.raises(ValueError, match="[Mm]odel code"):
            set_model_code(edid, -1)

    def test_serial_number_in_message(self, edid):
        with pytest.raises(ValueError, match="[Ss]erial"):
            set_serial_number(edid, -1)

    def test_monitor_name_length(self, edid):
        with pytest.raises(ValueError, match="1-13"):
            set_monitor_name(edid, "")
        with pytest.raises(ValueError, match="1-13"):
            set_monitor_name(edid, "A" * 14)

    def test_monitor_name_ascii(self, edid):
        with pytest.raises(ValueError, match="ASCII"):
            set_monitor_name(edid, "\x01bad")

    def test_manufacturer_id_format(self, edid):
        with pytest.raises(ValueError, match="[Mm]anufacturer"):
            set_manufacturer_id(edid, "ab")


# ═══════════════════════════════════════════════════════════════════════════════
# M1.C — Byte-level mutation kill tests for modifier/cta.py
#
# These tests target mutation survivors in setter/add/remove functions by
# verifying EXACT byte positions and values written to the CTA block.  They
# kill NumberReplacer (e.g. mask 0x01 → 0x02), ReplaceBitOr_BitXor (e.g.
# old | mask → old ^ mask), ReplaceBitOr_BitAnd (e.g. old | mask → old & mask),
# and ReplaceFalseWithTrue (e.g. native=False default flipped) mutations.
# ═══════════════════════════════════════════════════════════════════════════════


def _find_loc(edid, tag, *, ext_tag=None):
    """Locate a CTA data block and return (header_offset, payload_offset)."""
    from edid_wizard.modifier._common import find_cta_data_block
    loc = find_cta_data_block(edid.cta.raw, tag, ext_tag=ext_tag)
    assert loc is not None, f"data block tag={tag} ext_tag={ext_tag} not found"
    return loc


# ── Speaker Allocation: full byte-level coverage (kills NumberReplacer on
#    every mask 0x01/0x02/0x04/0x08/0x10/0x20/0x40 plus BitOr_BitXor flips)
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetSpeakerAllocationByteLevel:
    """Each speaker flag occupies exactly one bit of payload byte 0.

    Verifies BOTH the bit being set AND that no other bits are perturbed.
    Also verifies that the trailing 2 payload bytes (bytes 1 and 2 of SAB
    payload) are not modified — a NumberReplacer mutation on the byte index
    would write to the wrong byte, which these guards catch.
    """

    SPEAKER_BITS = [
        ("fl_fr", 0x01),
        ("lfe", 0x02),
        ("fc", 0x04),
        ("bl_br", 0x08),
        ("bc", 0x10),
        ("flc_frc", 0x20),
        ("rlc_rrc", 0x40),
    ]

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _payload(self, edid):
        from edid_wizard.modifier._common import TAG_SPEAKER
        _, payload_offset = _find_loc(edid, TAG_SPEAKER)
        return payload_offset, edid.cta.raw

    @pytest.mark.parametrize("name,mask", SPEAKER_BITS)
    def test_setting_true_sets_exact_bit(self, edid, name, mask):
        """Setting flag True ORs in exactly the documented mask."""
        result = set_speaker_allocation(edid, **{name: True})
        payload_offset, raw_before = self._payload(edid)
        _, raw_after = self._payload(result)
        old = raw_before[payload_offset]
        new = raw_after[payload_offset]
        # The bit must be set, and only this bit may change.
        assert new & mask == mask
        assert new == old | mask

    @pytest.mark.parametrize("name,mask", SPEAKER_BITS)
    def test_setting_false_clears_exact_bit(self, edid, name, mask):
        """Setting flag False ANDs out exactly the documented mask."""
        result = set_speaker_allocation(edid, **{name: False})
        payload_offset, raw_before = self._payload(edid)
        _, raw_after = self._payload(result)
        old = raw_before[payload_offset]
        new = raw_after[payload_offset]
        assert new & mask == 0
        assert new == old & ~mask

    def test_unchanged_payload_bytes_preserved(self, edid):
        """Bytes 1 and 2 of speaker allocation payload (reserved) unchanged."""
        from edid_wizard.modifier._common import TAG_SPEAKER
        _, payload_offset = _find_loc(edid, TAG_SPEAKER)
        before = edid.cta.raw[payload_offset + 1:payload_offset + 3]
        result = set_speaker_allocation(edid, fl_fr=False, bc=True)
        after = result.cta.raw[payload_offset + 1:payload_offset + 3]
        assert before == after

    def test_bit7_never_touched(self, edid):
        """Bit 7 of speaker byte is reserved; never set by any flag."""
        # Iterate every flag, toggling to True, and verify bit 7 stays at
        # its original value.
        from edid_wizard.modifier._common import TAG_SPEAKER
        _, payload_offset = _find_loc(edid, TAG_SPEAKER)
        original_bit7 = edid.cta.raw[payload_offset] & 0x80
        for name, _ in self.SPEAKER_BITS:
            result = set_speaker_allocation(edid, **{name: True})
            assert result.cta.raw[payload_offset] & 0x80 == original_bit7
            result = set_speaker_allocation(edid, **{name: False})
            assert result.cta.raw[payload_offset] & 0x80 == original_bit7

    def test_combined_flags_compute_exact_byte(self, edid):
        """Setting fl_fr+lfe+fc (mask 0x07) overlays exactly those bits."""
        from edid_wizard.modifier._common import TAG_SPEAKER
        _, payload_offset = _find_loc(edid, TAG_SPEAKER)
        old = edid.cta.raw[payload_offset]
        result = set_speaker_allocation(edid, fl_fr=True, lfe=True, fc=True)
        new = result.cta.raw[payload_offset]
        # All three bits set; other bits inherited from old byte.
        assert new & 0x07 == 0x07
        assert new & 0xF8 == old & 0xF8


# ── HDR Static: bit positions + untouched bytes
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetHdrStaticByteLevel:
    """HDR Static Metadata: only EOTF byte (payload+1) bits 0..3 are touched.

    Pin: SMDT byte (payload+2) and luminance bytes (payload+3..+5) MUST NOT
    change.  Also verify bits 4..7 of EOTF byte (reserved) are preserved.
    """

    EOTF_BITS = [
        ("eotf_sdr", 0x01),
        ("eotf_hdr", 0x02),
        ("eotf_pq", 0x04),
        ("eotf_hlg", 0x08),
    ]

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _payload(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED
        _, payload_offset = _find_loc(edid, TAG_EXTENDED, ext_tag=0x06)
        return payload_offset, edid.cta.raw

    @pytest.mark.parametrize("name,mask", EOTF_BITS)
    def test_setting_true_or_in_exact_mask(self, edid, name, mask):
        result = set_hdr_static(edid, **{name: True})
        payload_offset, raw_before = self._payload(edid)
        _, raw_after = self._payload(result)
        old = raw_before[payload_offset + 1]
        new = raw_after[payload_offset + 1]
        assert new & mask == mask
        assert new == old | mask

    @pytest.mark.parametrize("name,mask", EOTF_BITS)
    def test_setting_false_and_out_exact_mask(self, edid, name, mask):
        result = set_hdr_static(edid, **{name: False})
        payload_offset, raw_before = self._payload(edid)
        _, raw_after = self._payload(result)
        old = raw_before[payload_offset + 1]
        new = raw_after[payload_offset + 1]
        assert new & mask == 0
        assert new == old & ~mask

    def test_eotf_reserved_bits_preserved(self, edid):
        """Bits 4..7 of EOTF byte (reserved) MUST be preserved across mutation."""
        payload_offset, raw_before = self._payload(edid)
        old_reserved = raw_before[payload_offset + 1] & 0xF0
        result = set_hdr_static(edid, eotf_sdr=True, eotf_hdr=True, eotf_pq=True, eotf_hlg=True)
        _, raw_after = self._payload(result)
        assert raw_after[payload_offset + 1] & 0xF0 == old_reserved
        result = set_hdr_static(edid, eotf_sdr=False, eotf_hdr=False, eotf_pq=False, eotf_hlg=False)
        _, raw_after = self._payload(result)
        assert raw_after[payload_offset + 1] & 0xF0 == old_reserved

    def test_smdt_byte_unchanged(self, edid):
        """Static metadata descriptor type byte (payload+2) MUST NOT change."""
        payload_offset, raw_before = self._payload(edid)
        old_smdt = raw_before[payload_offset + 2]
        result = set_hdr_static(edid, eotf_sdr=False, eotf_hlg=False)
        _, raw_after = self._payload(result)
        assert raw_after[payload_offset + 2] == old_smdt

    def test_luminance_bytes_unchanged(self, edid):
        """Max/avg/min luminance bytes (payload+3..+5) MUST NOT change."""
        payload_offset, raw_before = self._payload(edid)
        # Length depends on actual block — read whatever is present.
        from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
        loc = find_cta_data_block(raw_before, TAG_EXTENDED, ext_tag=0x06)
        header_offset, _ = loc
        length = raw_before[header_offset] & 0x1F
        end = payload_offset + length  # payload spans payload_offset..header_offset+length
        original_tail = raw_before[payload_offset + 2:end]
        result = set_hdr_static(edid, eotf_pq=False, eotf_hlg=False)
        _, raw_after = self._payload(result)
        assert raw_after[payload_offset + 2:end] == original_tail

    def test_extended_tag_byte_unchanged(self, edid):
        """The 0x06 extended tag byte at payload_offset MUST NOT change."""
        payload_offset, raw_before = self._payload(edid)
        assert raw_before[payload_offset] == 0x06
        result = set_hdr_static(edid, eotf_sdr=False, eotf_hdr=True)
        _, raw_after = self._payload(result)
        assert raw_after[payload_offset] == 0x06

    def test_payload_offset_plus_one_is_target(self, edid):
        """Confirm the modifier writes to payload+1 (NOT payload+0) — kills
        a NumberReplacer mutation on the offset arithmetic."""
        payload_offset, raw_before = self._payload(edid)
        original_at_zero = raw_before[payload_offset]
        # Flip an EOTF bit and check the byte at payload_offset is unchanged.
        result = set_hdr_static(edid, eotf_sdr=not edid.cta.hdr_static.eotf_sdr)
        assert result.cta.raw[payload_offset] == original_at_zero


# ── HDR Static W7.B: metadata_type1 bit + luminance encoding + length growth
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetHdrStaticW7BMutationKill:
    """Mutation-killers for W7.B extensions: SMDT bit-0 toggling, luminance
    encoding, and dynamic block-length growth (length nibble + dtd_offset).
    """

    @pytest.fixture
    def edid_with_room(self, lg_g4):
        # LG G4 CTA has only 1 byte of slack; drop a SAD to free space.
        from edid_wizard.modifier import remove_audio_format
        return remove_audio_format(lg_g4, 0)

    def _hdr_loc(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED, find_cta_data_block
        loc = find_cta_data_block(edid.cta.raw, TAG_EXTENDED, ext_tag=0x06)
        assert loc is not None
        return loc

    # ── 1. metadata_type1 writes byte 3 bit 0, exact mask ────────────────
    def test_metadata_type1_true_exact_or_mask(self, edid_with_room):
        """metadata_type1=True must OR exactly 0x01 into byte 3, no other bits."""
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        old_smdt = edid_with_room.cta.raw[payload_offset + 2]
        result = set_hdr_static(edid_with_room, metadata_type1=True)
        new_smdt = result.cta.raw[payload_offset + 2]
        assert new_smdt & 0x01 == 0x01
        assert new_smdt == old_smdt | 0x01

    def test_metadata_type1_false_exact_and_not_mask(self, edid_with_room):
        """metadata_type1=False must AND ~0x01 into byte 3, no other bits."""
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        old_smdt = edid_with_room.cta.raw[payload_offset + 2]
        result = set_hdr_static(edid_with_room, metadata_type1=False)
        new_smdt = result.cta.raw[payload_offset + 2]
        assert new_smdt & 0x01 == 0
        assert new_smdt == old_smdt & ~0x01

    def test_metadata_type1_reserved_bits_preserved(self, edid_with_room):
        """Bits 1..7 of SMDT byte (reserved) MUST be preserved when toggling."""
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        # Observe stability of reserved bits across a toggle (the LG G4
        # fixture has SMDT == 0x01, so reserved bits are all zero).
        old_reserved = edid_with_room.cta.raw[payload_offset + 2] & 0xFE
        for flag in (True, False):
            result = set_hdr_static(edid_with_room, metadata_type1=flag)
            new_reserved = result.cta.raw[payload_offset + 2] & 0xFE
            assert new_reserved == old_reserved

    # ── 2. Luminance encoding formulas ──────────────────────────────────
    def test_encode_max_lum_canonical_values(self):
        """Spot-check _encode_max_lum at canonical CTA-861-H input points."""
        from edid_wizard.modifier.cta import _encode_max_lum
        # 50 cd/m² → CV = 0 → clamped to 1
        assert _encode_max_lum(50.0) == 1
        # 1000 cd/m² → round(32*log2(20)) = round(138.30) = 138
        assert _encode_max_lum(1000.0) == 138
        # 4000 cd/m² → round(32*log2(80)) = round(202.30) = 202
        assert _encode_max_lum(4000.0) == 202
        # 10000 cd/m² → round(32*log2(200)) = round(244.61) = 245
        assert _encode_max_lum(10000.0) == 245

    def test_encode_max_lum_clamps_to_byte_range(self):
        """Even with absurdly large inputs the encoder caps at 255."""
        from edid_wizard.modifier.cta import _encode_max_lum
        assert _encode_max_lum(1_000_000.0) == 255

    def test_encode_min_lum_canonical_values(self):
        """Spot-check _encode_min_lum at canonical input points.

        CTA-861-H §7.5.13: CV = round(255 · sqrt(min · 100 / max)).
        """
        from edid_wizard.modifier.cta import _encode_min_lum
        # max/100 cd/m² → CV = 255 (top of range) for any max.
        assert _encode_min_lum(10.0, 1000.0) == 255
        # 1.0 cd/m² with max=1000 → round(255*sqrt(0.1)) = round(80.63) = 81
        assert _encode_min_lum(1.0, 1000.0) == 81
        # 0.01 cd/m² with max=1000 → round(255*sqrt(0.001)) = round(8.06) = 8
        assert _encode_min_lum(0.01, 1000.0) == 8

    def test_max_lum_written_to_payload_byte_3(self, edid_with_room):
        """Encoded max luminance lands exactly at payload_offset + 3."""
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        result = set_hdr_static(edid_with_room, max_luminance_cd_m2=1000.0)
        # New length must be 4, byte at payload+3 must be 138.
        new_header = result.cta.raw[header_offset]
        assert new_header & 0x1F == 4
        assert result.cta.raw[payload_offset + 3] == 138

    def test_avg_lum_written_to_payload_byte_4(self, edid_with_room):
        """Encoded max-frame-avg lum lands exactly at payload_offset + 4."""
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        result = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
        )
        new_header = result.cta.raw[header_offset]
        assert new_header & 0x1F == 5
        # round(32*log2(8)) = 96
        assert result.cta.raw[payload_offset + 4] == 96

    def test_min_lum_written_to_payload_byte_5(self, edid_with_room):
        """Encoded min lum lands exactly at payload_offset + 5.

        CTA-861-H §7.5.13: CV = round(255 * sqrt(min*100/max)).
        For max=1000, min=1.0 → round(255*sqrt(0.1)) = 81.
        """
        header_offset, payload_offset = self._hdr_loc(edid_with_room)
        result = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=1.0,
        )
        new_header = result.cta.raw[header_offset]
        assert new_header & 0x1F == 6
        assert result.cta.raw[payload_offset + 5] == 81

    # ── 3. Length nibble + dtd_offset arithmetic ──────────────────────
    def test_length_nibble_grows_by_exact_count(self, edid_with_room):
        """Growing by N bytes must add exactly N to the length nibble."""
        header_offset, _ = self._hdr_loc(edid_with_room)
        old_len = edid_with_room.cta.raw[header_offset] & 0x1F
        old_top = edid_with_room.cta.raw[header_offset] & 0xE0  # tag bits
        result = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=1.0,
        )
        new_header_byte = result.cta.raw[header_offset]
        assert (new_header_byte & 0x1F) == old_len + 3
        assert (new_header_byte & 0xE0) == old_top  # tag preserved

    def test_dtd_offset_grows_by_exact_count(self, edid_with_room):
        """Growing by N bytes must add exactly N to dtd_offset (byte 2)."""
        old_dtd = edid_with_room.cta.raw[2]
        result = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
        )
        assert result.cta.raw[2] == old_dtd + 2

    def test_no_growth_when_overwriting(self, edid_with_room):
        """Re-writing existing luminance bytes must NOT touch length/dtd."""
        # First grow to full length:
        full = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=500.0,
            max_frame_avg_luminance_cd_m2=300.0,
            min_luminance_cd_m2=0.5,
        )
        header_offset, _ = self._hdr_loc(full)
        len_before = full.cta.raw[header_offset] & 0x1F
        dtd_before = full.cta.raw[2]
        # Now overwrite max only:
        updated = set_hdr_static(full, max_luminance_cd_m2=2000.0)
        assert (updated.cta.raw[header_offset] & 0x1F) == len_before
        assert updated.cta.raw[2] == dtd_before

    def test_overall_cta_block_still_128_bytes(self, edid_with_room):
        """After growing the HDR block, the CTA extension must remain
        exactly 128 bytes (truncated + checksum re-appended)."""
        result = set_hdr_static(
            edid_with_room,
            max_luminance_cd_m2=1000.0,
            max_frame_avg_luminance_cd_m2=400.0,
            min_luminance_cd_m2=1.0,
        )
        assert len(result.cta.raw) == 128


# ── Colorimetry: byte positions, bit positions, untouched fields
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetColorimetryByteLevel:
    """Colorimetry block: byte0 (payload+1) holds bt2020_rgb/ycc + xv ycc bits;
    byte1 (payload+2) holds dci_p3 + metadata bits.  Only bits 7 and 6 of byte0
    and bit 7 of byte1 are touched by set_colorimetry.
    """

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _payloads(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED
        _, payload_offset = _find_loc(edid, TAG_EXTENDED, ext_tag=0x05)
        return payload_offset, edid.cta.raw

    def test_bt2020_rgb_uses_byte0_bit7(self, edid):
        payload_offset, raw_before = self._payloads(edid)
        old_byte0 = raw_before[payload_offset + 1]
        result = set_colorimetry(edid, bt2020_rgb=True)
        new_byte0 = result.cta.raw[payload_offset + 1]
        assert new_byte0 & 0x80 == 0x80
        assert new_byte0 == old_byte0 | 0x80

        result = set_colorimetry(edid, bt2020_rgb=False)
        new_byte0 = result.cta.raw[payload_offset + 1]
        assert new_byte0 & 0x80 == 0x00
        assert new_byte0 == old_byte0 & ~0x80

    def test_bt2020_ycc_uses_byte0_bit6(self, edid):
        payload_offset, raw_before = self._payloads(edid)
        old_byte0 = raw_before[payload_offset + 1]
        result = set_colorimetry(edid, bt2020_ycc=True)
        new_byte0 = result.cta.raw[payload_offset + 1]
        assert new_byte0 & 0x40 == 0x40
        assert new_byte0 == old_byte0 | 0x40

        result = set_colorimetry(edid, bt2020_ycc=False)
        new_byte0 = result.cta.raw[payload_offset + 1]
        assert new_byte0 & 0x40 == 0x00
        assert new_byte0 == old_byte0 & ~0x40

    def test_dci_p3_uses_byte1_bit7(self, edid):
        payload_offset, raw_before = self._payloads(edid)
        old_byte1 = raw_before[payload_offset + 2]
        result = set_colorimetry(edid, dci_p3=True)
        new_byte1 = result.cta.raw[payload_offset + 2]
        assert new_byte1 & 0x80 == 0x80
        assert new_byte1 == old_byte1 | 0x80

        result = set_colorimetry(edid, dci_p3=False)
        new_byte1 = result.cta.raw[payload_offset + 2]
        assert new_byte1 & 0x80 == 0x00
        assert new_byte1 == old_byte1 & ~0x80

    def test_byte0_low_six_bits_preserved(self, edid):
        """Bits 0..5 of byte0 (xvYCC601/709, sYCC601, opYCC601, etc.) preserved."""
        payload_offset, raw_before = self._payloads(edid)
        old_low = raw_before[payload_offset + 1] & 0x3F
        result = set_colorimetry(edid, bt2020_rgb=False, bt2020_ycc=False)
        assert result.cta.raw[payload_offset + 1] & 0x3F == old_low
        result = set_colorimetry(edid, bt2020_rgb=True, bt2020_ycc=True)
        assert result.cta.raw[payload_offset + 1] & 0x3F == old_low

    def test_byte1_low_seven_bits_preserved(self, edid):
        """Bits 0..6 of byte1 (MD0-MD3 metadata bits + reserved) preserved."""
        payload_offset, raw_before = self._payloads(edid)
        old_low = raw_before[payload_offset + 2] & 0x7F
        result = set_colorimetry(edid, dci_p3=True)
        assert result.cta.raw[payload_offset + 2] & 0x7F == old_low
        result = set_colorimetry(edid, dci_p3=False)
        assert result.cta.raw[payload_offset + 2] & 0x7F == old_low

    def test_extended_tag_byte_unchanged(self, edid):
        """Byte at payload_offset+0 is extended tag 0x05; unchanged."""
        payload_offset, raw_before = self._payloads(edid)
        assert raw_before[payload_offset] == 0x05
        result = set_colorimetry(edid, bt2020_rgb=False, dci_p3=True)
        assert result.cta.raw[payload_offset] == 0x05

    def test_byte1_modification_independent_of_byte0(self, edid):
        """Setting only dci_p3 must NOT alter byte0."""
        payload_offset, raw_before = self._payloads(edid)
        original_byte0 = raw_before[payload_offset + 1]
        result = set_colorimetry(edid, dci_p3=True)
        assert result.cta.raw[payload_offset + 1] == original_byte0
        result = set_colorimetry(edid, dci_p3=False)
        assert result.cta.raw[payload_offset + 1] == original_byte0

    def test_byte0_modification_independent_of_byte1(self, edid):
        """Setting only bt2020_rgb/ycc must NOT alter byte1."""
        payload_offset, raw_before = self._payloads(edid)
        original_byte1 = raw_before[payload_offset + 2]
        result = set_colorimetry(edid, bt2020_rgb=False, bt2020_ycc=False)
        assert result.cta.raw[payload_offset + 2] == original_byte1
        result = set_colorimetry(edid, bt2020_rgb=True, bt2020_ycc=True)
        assert result.cta.raw[payload_offset + 2] == original_byte1


# ── Video Capability: bit positions + 2-bit field encoding + reserved preservation
# ═══════════════════════════════════════════════════════════════════════════════

class TestSetVideoCapabilityByteLevel:
    """VCDB byte (payload+1) layout per CTA-861:
        bits 1..0 — S_CE
        bits 3..2 — S_IT
        bits 5..4 — S_PT
        bit  6    — QS
        bit  7    — QY
    """

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _byte(self, edid):
        from edid_wizard.modifier._common import TAG_EXTENDED
        _, payload_offset = _find_loc(edid, TAG_EXTENDED, ext_tag=0x00)
        return payload_offset, edid.cta.raw[payload_offset + 1]

    @pytest.mark.parametrize("val", [0, 1, 2, 3])
    def test_ce_overunderscan_field_exact(self, edid, val):
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, ce_overunderscan=val)
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x03 == val
        # Other bits preserved.
        assert new & 0xFC == old & 0xFC

    @pytest.mark.parametrize("val", [0, 1, 2, 3])
    def test_it_overunderscan_field_exact(self, edid, val):
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, it_overunderscan=val)
        new = result.cta.raw[payload_offset + 1]
        assert (new >> 2) & 0x03 == val
        assert new & 0xF3 == old & 0xF3

    @pytest.mark.parametrize("val", [0, 1, 2, 3])
    def test_pt_overunderscan_field_exact(self, edid, val):
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, pt_overunderscan=val)
        new = result.cta.raw[payload_offset + 1]
        assert (new >> 4) & 0x03 == val
        assert new & 0xCF == old & 0xCF

    def test_qs_bit6_set_clear(self, edid):
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, qs=True)
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x40 == 0x40
        assert new == old | 0x40
        result = set_video_capability(edid, qs=False)
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x40 == 0x00
        assert new == old & ~0x40

    def test_qy_bit7_set_clear(self, edid):
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, qy=True)
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x80 == 0x80
        assert new == old | 0x80
        result = set_video_capability(edid, qy=False)
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x80 == 0x00
        assert new == old & ~0x80

    def test_two_bit_fields_non_overlapping(self, edid):
        """ce/it/pt fields occupy disjoint bit positions."""
        payload_offset, _ = self._byte(edid)
        result = set_video_capability(
            edid, ce_overunderscan=3, it_overunderscan=0, pt_overunderscan=3,
        )
        new = result.cta.raw[payload_offset + 1]
        assert new & 0x03 == 0x03           # CE = 3
        assert (new >> 2) & 0x03 == 0x00    # IT = 0
        assert (new >> 4) & 0x03 == 0x03    # PT = 3

    def test_extended_tag_byte_unchanged(self, edid):
        payload_offset, _ = self._byte(edid)
        assert edid.cta.raw[payload_offset] == 0x00  # VCDB extended tag
        result = set_video_capability(edid, qs=False, qy=False)
        assert result.cta.raw[payload_offset] == 0x00

    def test_invalid_qs_qy_dont_corrupt_field_bits(self, edid):
        """Setting qs/qy without any field updates leaves bits 0..5 intact."""
        payload_offset, old = self._byte(edid)
        result = set_video_capability(edid, qs=False)
        assert result.cta.raw[payload_offset + 1] & 0x3F == old & 0x3F


# ── add_video_mode: byte position, native bit, length header increment
# ═══════════════════════════════════════════════════════════════════════════════

class TestAddVideoModeByteLevel:
    """Verify the inserted VIC byte sits exactly at payload_offset+length and
    encodes (native << 7) | (vic & 0x7F).  Verify the VDB header length field
    increments by 1 while the tag bits (7:5) are preserved.
    """

    @pytest.fixture
    def edid(self, lg_g4):
        # Free room for one VIC by removing audio formats.
        result = lg_g4
        for _ in range(2):
            result = remove_audio_format(result, 0)
        return result

    def _vdb_loc(self, edid):
        from edid_wizard.modifier._common import TAG_VIDEO
        return _find_loc(edid, TAG_VIDEO)

    def test_vic_byte_inserted_at_end_of_payload(self, edid):
        """The new VIC byte is at payload_offset + old_length."""
        header_offset, payload_offset = self._vdb_loc(edid)
        old_length = edid.cta.raw[header_offset] & 0x1F
        result = add_video_mode(edid, 1)  # VIC 1 not in fixture
        new_byte = result.cta.raw[payload_offset + old_length]
        assert new_byte & 0x7F == 1
        assert new_byte & 0x80 == 0x00  # native default False

    def test_native_flag_sets_bit7(self, edid):
        header_offset, payload_offset = self._vdb_loc(edid)
        old_length = edid.cta.raw[header_offset] & 0x1F
        result = add_video_mode(edid, 1, native=True)
        new_byte = result.cta.raw[payload_offset + old_length]
        assert new_byte == 0x81  # 0x80 | 1

    def test_native_default_clears_bit7(self, edid):
        """Default native=False MUST clear bit 7 — kills ReplaceFalseWithTrue
        mutation on the keyword default."""
        header_offset, payload_offset = self._vdb_loc(edid)
        old_length = edid.cta.raw[header_offset] & 0x1F
        result = add_video_mode(edid, 1)
        new_byte = result.cta.raw[payload_offset + old_length]
        assert new_byte & 0x80 == 0
        assert new_byte == 1

    def test_header_length_increments_by_one(self, edid):
        header_offset, _ = self._vdb_loc(edid)
        old_byte = edid.cta.raw[header_offset]
        old_length = old_byte & 0x1F
        old_tag_bits = old_byte & 0xE0
        result = add_video_mode(edid, 1)
        new_byte = result.cta.raw[header_offset]
        assert new_byte & 0x1F == old_length + 1
        assert new_byte & 0xE0 == old_tag_bits  # tag preserved

    def test_dtd_offset_advances_by_one(self, edid):
        old_dtd = edid.cta.raw[2]
        result = add_video_mode(edid, 1)
        assert result.cta.raw[2] == old_dtd + 1

    def test_existing_payload_bytes_preserved(self, edid):
        """All pre-existing VIC bytes in the VDB must keep their value."""
        header_offset, payload_offset = self._vdb_loc(edid)
        old_length = edid.cta.raw[header_offset] & 0x1F
        old_payload = bytes(edid.cta.raw[payload_offset:payload_offset + old_length])
        result = add_video_mode(edid, 1)
        new_payload = bytes(result.cta.raw[payload_offset:payload_offset + old_length])
        assert new_payload == old_payload

    def test_vic_127_uses_bit_mask_correctly(self, edid):
        """VIC 127 (max single-byte) → byte = 0x7F (native=False)."""
        header_offset, payload_offset = self._vdb_loc(edid)
        old_length = edid.cta.raw[header_offset] & 0x1F
        result = add_video_mode(edid, 127)
        assert result.cta.raw[payload_offset + old_length] == 0x7F

    @pytest.mark.parametrize("vic", [65, 127, 193, 219])
    def test_no_native_alias_above_vic_64(self, edid, vic):
        """CTA-861-I Tables 66–67 reserve the high bit as native only for VICs 1–64."""
        with pytest.raises(ValueError, match="native"):
            add_video_mode(edid, vic, native=True)

    def test_vic_128_boundary_rejected(self, edid):
        with pytest.raises(ValueError, match="VIC must be a defined"):
            add_video_mode(edid, 128)

    def test_vic_127_accepted(self, edid):
        """VIC 127 is the inclusive upper bound. Kills < vs <= mutation."""
        # Must succeed (boundary case).
        add_video_mode(edid, 127)


# ── add_audio_format: SAD byte encoding (byte 0 fields, byte 1 sample-rate
#    bitmask, byte 2 LPCM / compressed encoding), header length, position
# ═══════════════════════════════════════════════════════════════════════════════

class TestAddAudioFormatByteLevel:
    """Verify the 3-byte SAD layout written by add_audio_format."""

    @pytest.fixture
    def edid(self, lg_g4):
        # Empty audio block so a new SAD is appended at a known position.
        result = lg_g4
        for _ in range(len(lg_g4.cta.audio_data_block) - 1):
            result = remove_audio_format(result, 0)
        return result

    def _adb_loc(self, edid):
        from edid_wizard.modifier._common import TAG_AUDIO
        return _find_loc(edid, TAG_AUDIO)

    def _new_sad_bytes(self, edid_before, edid_after):
        """Return the 3 freshly-inserted SAD bytes."""
        header_offset, payload_offset = self._adb_loc(edid_before)
        old_length = edid_before.cta.raw[header_offset] & 0x1F
        sad_start = payload_offset + old_length
        return bytes(edid_after.cta.raw[sad_start:sad_start + 3])

    def test_sad_byte0_format_code_in_bits_6_3(self, edid):
        """SAD byte 0 bits 6:3 = format_code; bits 2:0 = (channels-1).
        Test format_code=5 (DTS) explicitly verifies the shift, not value."""
        result = add_audio_format(
            edid, format_code=5, channels=6, sample_rates_khz=[48],
            max_bitrate_kbps=1536,
        )
        sad = self._new_sad_bytes(edid, result)
        # byte0 = (5 << 3) | (6 - 1) = 0x28 | 0x05 = 0x2D
        assert sad[0] == 0x2D
        assert (sad[0] >> 3) & 0x0F == 5
        assert sad[0] & 0x07 == 5  # channels-1

    def test_sad_byte0_channels_minus_one_encoding(self, edid):
        """channels=1 → bits 2:0 = 0; channels=8 → bits 2:0 = 7."""
        result = add_audio_format(
            edid, format_code=1, channels=1, sample_rates_khz=[48], bit_depths=[16],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[0] & 0x07 == 0  # 1 - 1

        result2 = add_audio_format(
            edid, format_code=1, channels=8, sample_rates_khz=[48], bit_depths=[16],
        )
        sad2 = self._new_sad_bytes(edid, result2)
        assert sad2[0] & 0x07 == 7  # 8 - 1

    def test_sad_byte1_sample_rate_bit_positions(self, edid):
        """Each sample rate sits in a specific bit per CTA-861 (32k=bit0,
        44.1k=bit1, 48k=bit2, 88.2k=bit3, 96k=bit4, 176.4k=bit5, 192k=bit6)."""
        SR_BITS = [
            (32,  0x01),
            (44.1, 0x02),
            (48,  0x04),
            (88.2, 0x08),
            (96,  0x10),
            (176.4, 0x20),
            (192, 0x40),
        ]
        for rate, expected_mask in SR_BITS:
            result = add_audio_format(
                edid, format_code=1, channels=2,
                sample_rates_khz=[rate], bit_depths=[16],
            )
            sad = self._new_sad_bytes(edid, result)
            assert sad[1] == expected_mask, (
                f"rate {rate} kHz should encode as {expected_mask:#04x}, "
                f"got {sad[1]:#04x}"
            )

    def test_sad_byte1_sample_rate_or_combined(self, edid):
        """Multiple rates OR together (NOT XOR/AND): 32+48 → 0x01|0x04 = 0x05."""
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[32, 48], bit_depths=[16],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[1] == 0x05

    def test_sad_byte1_all_rates_yields_0x7f(self, edid):
        """All 7 standard rates → bits 0..6 all set → 0x7F."""
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[32, 44.1, 48, 88.2, 96, 176.4, 192], bit_depths=[16],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[1] == 0x7F

    def test_sad_byte2_lpcm_bit_depth_masks(self, edid):
        """LPCM: 16-bit=0x01, 20-bit=0x02, 24-bit=0x04."""
        for bd, expected_mask in [(16, 0x01), (20, 0x02), (24, 0x04)]:
            result = add_audio_format(
                edid, format_code=1, channels=2,
                sample_rates_khz=[48], bit_depths=[bd],
            )
            sad = self._new_sad_bytes(edid, result)
            assert sad[2] == expected_mask

    def test_sad_byte2_lpcm_all_depths_yields_0x07(self, edid):
        """LPCM with 16+20+24 → bits 0..2 set → 0x07."""
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16, 20, 24],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[2] == 0x07

    def test_sad_byte2_compressed_bitrate_div8(self, edid):
        """Compressed: SAD byte 2 = max_bitrate_kbps // 8."""
        result = add_audio_format(
            edid, format_code=2, channels=6, sample_rates_khz=[48],
            max_bitrate_kbps=640,
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[2] == 80  # 640 // 8

    def test_sad_byte2_compressed_no_bitrate_is_zero(self, edid):
        """Compressed format without max_bitrate_kbps writes byte 2 = 0."""
        result = add_audio_format(
            edid, format_code=7, channels=2, sample_rates_khz=[48],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[2] == 0

    def test_sad_byte2_lpcm_no_depths_is_zero(self, edid):
        """LPCM without bit_depths writes byte 2 = 0 (NOT some other default)."""
        result = add_audio_format(
            edid, format_code=1, channels=2, sample_rates_khz=[48],
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[2] == 0

    def test_existing_adb_header_length_grows_by_three(self, edid):
        """ADB header low 5 bits = length-in-bytes; appending 1 SAD grows it
        by exactly 3.  Tag bits (7:5) preserved."""
        header_offset, _ = self._adb_loc(edid)
        old_byte = edid.cta.raw[header_offset]
        old_length = old_byte & 0x1F
        old_tag = old_byte & 0xE0
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        new_byte = result.cta.raw[header_offset]
        assert new_byte & 0x1F == old_length + 3
        assert new_byte & 0xE0 == old_tag

    def test_dtd_offset_advances_by_three_when_adb_exists(self, edid):
        """Appending to an existing ADB grows dtd_offset by exactly 3."""
        old_dtd = edid.cta.raw[2]
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        assert result.cta.raw[2] == old_dtd + 3

    def test_create_new_adb_advances_dtd_by_four(self, lg_g4):
        """When no ADB exists, creating one + 1 SAD grows dtd_offset by 4."""
        edid = lg_g4
        for _ in range(len(lg_g4.cta.audio_data_block)):
            edid = remove_audio_format(edid, 0)
        assert len(edid.cta.audio_data_block) == 0
        old_dtd = edid.cta.raw[2]
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        assert result.cta.raw[2] == old_dtd + 4

    def test_create_new_adb_header_byte_layout(self, lg_g4):
        """Pin the inserted ADB header and verify that preceding records stay put."""
        edid = lg_g4
        for _ in range(len(lg_g4.cta.audio_data_block)):
            edid = remove_audio_format(edid, 0)
        result = add_audio_format(
            edid, format_code=1, channels=2,
            sample_rates_khz=[48], bit_depths=[16],
        )
        pos = edid.cta.raw[2]
        assert result.cta.raw[4:pos] == edid.cta.raw[4:pos]
        assert result.cta.raw[pos:pos + 4] == bytes.fromhex("23 09 04 01")

    def test_invalid_bitrate_byte2_overflow_rejected(self, edid):
        """max_bitrate_kbps yielding byte2 > 255 must raise (kills <= mutation
        on the boundary)."""
        with pytest.raises(ValueError, match="2040"):
            add_audio_format(
                edid, format_code=2, channels=2, sample_rates_khz=[48],
                max_bitrate_kbps=256 * 8,  # → 256, just over the limit
            )

    def test_max_valid_bitrate_accepted(self, edid):
        """max_bitrate_kbps yielding exactly 255 must be accepted."""
        result = add_audio_format(
            edid, format_code=2, channels=2, sample_rates_khz=[48],
            max_bitrate_kbps=255 * 8,
        )
        sad = self._new_sad_bytes(edid, result)
        assert sad[2] == 255


# ── remove_audio_format / remove_video_mode: byte-level deletion
# ═══════════════════════════════════════════════════════════════════════════════

class TestRemoveAudioFormatByteLevel:
    """Verify exact byte ranges before/after SAD removal."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _adb_loc(self, edid):
        from edid_wizard.modifier._common import TAG_AUDIO
        return _find_loc(edid, TAG_AUDIO)

    def test_remove_middle_sad_shifts_following_sads_left(self, edid):
        """Removing SAD index 1 (bytes payload+3..payload+5) shifts SAD index 2+
        left by 3 bytes."""
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        loc = find_cta_data_block(edid.cta.raw, TAG_AUDIO)
        header_offset, payload_offset = loc
        old_length = edid.cta.raw[header_offset] & 0x1F
        # Capture bytes of SAD index 2 (payload+6..payload+8) BEFORE removal
        sad2_before = bytes(edid.cta.raw[payload_offset + 6:payload_offset + 9])
        result = remove_audio_format(edid, 1)
        assert result.cta.raw[header_offset] & 0x1F == old_length - 3
        # After removing SAD 1, what was SAD 2 should now be at payload+3..payload+5
        sad_at_new_index_1 = bytes(result.cta.raw[payload_offset + 3:payload_offset + 6])
        assert sad_at_new_index_1 == sad2_before

    def test_remove_first_sad_promotes_second(self, edid):
        """Removing SAD index 0 makes the original SAD 1 sit at payload+0..+2."""
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        loc = find_cta_data_block(edid.cta.raw, TAG_AUDIO)
        _, payload_offset = loc
        sad1_before = bytes(edid.cta.raw[payload_offset + 3:payload_offset + 6])
        result = remove_audio_format(edid, 0)
        sad_at_0 = bytes(result.cta.raw[payload_offset:payload_offset + 3])
        assert sad_at_0 == sad1_before

    def test_adb_header_length_shrinks_by_three(self, edid):
        """Removing one SAD shrinks ADB header length field by exactly 3."""
        header_offset, _ = self._adb_loc(edid)
        old_byte = edid.cta.raw[header_offset]
        old_length = old_byte & 0x1F
        old_tag = old_byte & 0xE0
        result = remove_audio_format(edid, 0)
        new_byte = result.cta.raw[header_offset]
        assert new_byte & 0x1F == old_length - 3
        assert new_byte & 0xE0 == old_tag

    def test_dtd_offset_decreases_by_three(self, edid):
        old = edid.cta.raw[2]
        result = remove_audio_format(edid, 0)
        assert result.cta.raw[2] == old - 3

    def test_remove_last_sad_drops_entire_block(self, lg_g4):
        """Reducing to 1 SAD then removing it: dtd_offset shrinks by 4 (header+3
        SAD bytes) and the ADB tag is no longer findable."""
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        edid = lg_g4
        # Reduce to a single SAD.
        while len(edid.cta.audio_data_block) > 1:
            edid = remove_audio_format(edid, 0)
        assert len(edid.cta.audio_data_block) == 1
        old_dtd = edid.cta.raw[2]
        result = remove_audio_format(edid, 0)
        # Whole block deleted: dtd_offset moves back by 4.
        assert result.cta.raw[2] == old_dtd - 4
        assert find_cta_data_block(result.cta.raw, TAG_AUDIO) is None

    def test_cta_block_length_preserved_at_128(self, edid):
        """CTA block stays 128 bytes after removal."""
        result = remove_audio_format(edid, 0)
        assert len(result.cta.raw) == 128

    def test_checksum_at_byte_127_recomputed(self, edid):
        """After removal, byte 127 of CTA is a valid checksum (sum % 256 == 0)."""
        result = remove_audio_format(edid, 0)
        assert sum(result.cta.raw) % 256 == 0


class TestRemoveVideoModeByteLevel:
    """Verify exact byte ranges before/after VIC removal."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def _vdb_loc(self, edid):
        from edid_wizard.modifier._common import TAG_VIDEO
        return _find_loc(edid, TAG_VIDEO)

    def test_following_vics_shift_left(self, edid):
        """Removing VIC at index 1 shifts VIC index 2+ left by 1 byte."""
        header_offset, payload_offset = self._vdb_loc(edid)
        # Capture original layout
        vic1_byte = edid.cta.raw[payload_offset + 1]
        vic2_byte = edid.cta.raw[payload_offset + 2]
        vic_to_remove = vic1_byte & 0x7F
        result = remove_video_mode(edid, vic_to_remove)
        # The byte that was at +2 should now be at +1.
        assert result.cta.raw[payload_offset + 1] == vic2_byte

    def test_vdb_header_length_shrinks_by_one(self, edid):
        header_offset, _ = self._vdb_loc(edid)
        old_byte = edid.cta.raw[header_offset]
        old_length = old_byte & 0x1F
        old_tag = old_byte & 0xE0
        # Remove the first VIC.
        first_vic = edid.cta.raw[header_offset + 1] & 0x7F
        result = remove_video_mode(edid, first_vic)
        new_byte = result.cta.raw[header_offset]
        assert new_byte & 0x1F == old_length - 1
        assert new_byte & 0xE0 == old_tag  # tag bits preserved

    def test_dtd_offset_decreases_by_one(self, edid):
        first_vic = edid.cta.video_data_block[0].vic
        old_dtd = edid.cta.raw[2]
        result = remove_video_mode(edid, first_vic)
        assert result.cta.raw[2] == old_dtd - 1

    def test_cta_block_length_preserved_at_128(self, edid):
        first_vic = edid.cta.video_data_block[0].vic
        result = remove_video_mode(edid, first_vic)
        assert len(result.cta.raw) == 128

    def test_match_ignores_native_bit(self, edid):
        """Encode an actual native VIC and prove removal by its unflagged code."""
        from edid_wizard.modifier.cta import set_video_mode

        slot = next(i for i, svd in enumerate(edid.cta.video_data_block) if svd.vic <= 64)
        vic = edid.cta.video_data_block[slot].vic
        native = set_video_mode(edid, slot, native=True)
        assert native.cta.records[0].payload[slot] == 128 | vic
        result = remove_video_mode(native, vic)
        assert vic not in [svd.vic for svd in result.cta.video_data_block]


# ═══════════════════════════════════════════════════════════════════════════════
# M2.A: modifier/hdmi.py byte-level pin tests
#
# Pins exact byte/bit positions in HDMI VSDB + HF-VSDB setters to kill
# NumberReplacer / BitOr_BitXor / ReplaceBinaryOperator survivors.
# ═══════════════════════════════════════════════════════════════════════════════


def _hdmi_payload_bytes(edid):
    """Return (header_offset, payload list) for the HDMI VSDB in ``edid``."""
    from edid_wizard.modifier._common import find_hdmi_vsdb_header_offset
    cta = edid.cta.raw
    off = find_hdmi_vsdb_header_offset(cta)
    assert off is not None
    length = cta[off] & 0x1F
    return off, [cta[off + 1 + i] for i in range(length)]


def _hf_payload_bytes(edid):
    """Return (header_offset, payload list) for the HF-VSDB in ``edid``."""
    from edid_wizard.modifier._common import find_hf_vsdb_header_offset
    cta = edid.cta.raw
    off = find_hf_vsdb_header_offset(cta)
    assert off is not None
    length = cta[off] & 0x1F
    return off, [cta[off + 1 + i] for i in range(length)]


class TestSetHdmiDeepColorByteLevel:
    """Pin each Deep Color bit (DC_30/36/48/Y444) at HDMI VSDB byte 5."""

    DC_BITS = [
        ("dc_30bit", 0x10),
        ("dc_36bit", 0x20),
        ("dc_48bit", 0x40),
        ("dc_y444", 0x08),
    ]

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    @pytest.mark.parametrize("name,mask", DC_BITS)
    def test_enable_sets_exact_bit(self, edid, name, mask):
        result = set_hdmi_deep_color(edid, **{name: True})
        _, payload_before = _hdmi_payload_bytes(edid)
        _, payload_after = _hdmi_payload_bytes(result)
        assert payload_after[5] & mask == mask
        # Only bits 3,4,5,6 (0x78) may differ. Other bits of byte 5 preserved.
        assert payload_after[5] & ~0x78 == payload_before[5] & ~0x78

    @pytest.mark.parametrize("name,mask", DC_BITS)
    def test_disable_clears_exact_bit(self, edid, name, mask):
        # First force-enable so we can observe clearing.
        enabled = set_hdmi_deep_color(
            edid, dc_30bit=True, dc_36bit=True, dc_48bit=True, dc_y444=True,
        )
        result = set_hdmi_deep_color(enabled, **{name: False})
        _, payload = _hdmi_payload_bytes(result)
        assert payload[5] & mask == 0

    @pytest.mark.parametrize("name,mask", DC_BITS)
    def test_other_dc_bits_unaffected(self, edid, name, mask):
        """Setting one DC bit must not perturb the other three DC bits."""
        # Clear everything first to a known state, then set just `name`.
        cleared = set_hdmi_deep_color(
            edid, dc_30bit=False, dc_36bit=False, dc_48bit=False, dc_y444=False,
        )
        _, before = _hdmi_payload_bytes(cleared)
        result = set_hdmi_deep_color(cleared, **{name: True})
        _, after = _hdmi_payload_bytes(result)
        # XOR shows exactly which bits changed.
        diff = before[5] ^ after[5]
        assert diff == mask

    def test_only_byte_5_changes_in_hdmi_payload(self, edid):
        """No other HDMI payload byte may be touched."""
        off_before, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_deep_color(edid, dc_30bit=True, dc_y444=True)
        off_after, after = _hdmi_payload_bytes(result)
        assert off_before == off_after
        for i in range(len(before)):
            if i == 5:
                continue
            assert before[i] == after[i], f"byte {i} unexpectedly changed"

    def test_none_preserves_byte5_exactly(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_deep_color(edid)
        _, after = _hdmi_payload_bytes(result)
        assert before[5] == after[5]


class TestSetHdmiContentTypesByteLevel:
    """Pin each content-type bit at HDMI VSDB byte 7."""

    CT_BITS = [
        ("graphics", 0x01),
        ("photo", 0x02),
        ("cinema", 0x04),
        ("game", 0x08),
    ]

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    @pytest.mark.parametrize("name,mask", CT_BITS)
    def test_enable_sets_exact_bit(self, edid, name, mask):
        result = set_hdmi_content_types(edid, **{name: True})
        _, payload = _hdmi_payload_bytes(result)
        assert payload[7] & mask == mask

    @pytest.mark.parametrize("name,mask", CT_BITS)
    def test_disable_clears_exact_bit(self, edid, name, mask):
        enabled = set_hdmi_content_types(
            edid, graphics=True, photo=True, cinema=True, game=True,
        )
        result = set_hdmi_content_types(enabled, **{name: False})
        _, payload = _hdmi_payload_bytes(result)
        assert payload[7] & mask == 0

    @pytest.mark.parametrize("name,mask", CT_BITS)
    def test_other_ct_bits_unaffected(self, edid, name, mask):
        cleared = set_hdmi_content_types(
            edid, graphics=False, photo=False, cinema=False, game=False,
        )
        _, before = _hdmi_payload_bytes(cleared)
        result = set_hdmi_content_types(cleared, **{name: True})
        _, after = _hdmi_payload_bytes(result)
        assert before[7] ^ after[7] == mask

    def test_upper_nibble_of_byte7_preserved(self, edid):
        """Content types live in bits 0..3. Bits 4..7 must not change."""
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_content_types(
            edid, graphics=True, photo=True, cinema=True, game=True,
        )
        _, after = _hdmi_payload_bytes(result)
        assert before[7] & 0xF0 == after[7] & 0xF0

    def test_only_byte_7_changes(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_content_types(edid, graphics=True, game=True)
        _, after = _hdmi_payload_bytes(result)
        for i in range(len(before)):
            if i == 7:
                continue
            assert before[i] == after[i]

    def test_none_preserves_byte7(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_content_types(edid)
        _, after = _hdmi_payload_bytes(result)
        assert before[7] == after[7]


class TestSetHdmiLatencyByteLevel:
    """Pin latency encoding (ms//2)+1 and exact byte positions."""

    @pytest.fixture
    def edid(self, lg_g4):
        from tests.hdmi_lab import room_for_latency

        return room_for_latency(lg_g4)

    def test_video_latency_byte8(self, edid):
        result = set_hdmi_latency(edid, video_ms=200)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[8] == 101  # (200//2)+1

    def test_audio_latency_byte9(self, edid):
        result = set_hdmi_latency(edid, audio_ms=80)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[9] == 41  # (80//2)+1

    def test_interlaced_video_latency_byte10(self, edid):
        result = set_hdmi_latency(edid, interlaced_video_ms=120)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[10] == 61  # (120//2)+1

    def test_interlaced_audio_latency_byte11(self, edid):
        result = set_hdmi_latency(edid, interlaced_audio_ms=300)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[11] == 151  # (300//2)+1

    def test_zero_encodes_as_1_not_0(self, edid):
        """0 ms must encode as 1 (the +1 offset is critical)."""
        result = set_hdmi_latency(edid, video_ms=0, audio_ms=0)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[8] == 1
        assert payload[9] == 1

    def test_500ms_encodes_as_251(self, edid):
        """Max 500 ms → 251 (not 250)."""
        result = set_hdmi_latency(edid, video_ms=500)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[8] == 251

    def test_progressive_sets_byte7_bit7(self, edid):
        """Progressive latency sets only bit 7 of byte 7, not bit 6."""
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid, video_ms=20)
        _, after = _hdmi_payload_bytes(result)
        assert after[7] & 0x80 == 0x80
        # Bit 6 must remain whatever it was before (progressive-only path
        # must NOT set I_Latency_Fields_Present).
        assert after[7] & 0x40 == before[7] & 0x40

    def test_interlaced_sets_byte7_bits_7_and_6(self, edid):
        result = set_hdmi_latency(edid, interlaced_video_ms=20)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[7] & 0x80 == 0x80
        assert payload[7] & 0x40 == 0x40

    def test_byte7_low_6_bits_preserved(self, edid):
        """Setting latency must not touch bits 0..5 of byte 7."""
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(
            edid, video_ms=10, interlaced_video_ms=10,
        )
        _, after = _hdmi_payload_bytes(result)
        assert before[7] & 0x3F == after[7] & 0x3F

    def test_progressive_does_not_touch_interlaced_bytes(self, edid):
        """Progressive-only update must not write bytes 11 or 12."""
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid, video_ms=40, audio_ms=80)
        _, after = _hdmi_payload_bytes(result)
        assert before[8:] == after[10:]  # HDMI video section moves intact

    def test_audio_only_does_not_touch_video_byte(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid, audio_ms=100)
        _, after = _hdmi_payload_bytes(result)
        assert after[8] == 0  # video latency unspecified
        assert before[8:] == after[10:]

    def test_video_only_does_not_touch_audio_byte(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid, video_ms=100)
        _, after = _hdmi_payload_bytes(result)
        assert after[9] == 0
        assert before[8:] == after[10:]

    def test_interlaced_audio_only_does_not_touch_iv_byte(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid, interlaced_audio_ms=200)
        _, after = _hdmi_payload_bytes(result)
        assert after[10] == 0
        assert before[8:] == after[12:]

    def test_no_args_no_byte_change(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_latency(edid)
        _, after = _hdmi_payload_bytes(result)
        assert before == after


class TestSetVrrRangeByteLevel:
    """Pin VRR encoding: min in byte 8 bits 5..0, max 10 bits packed in 8/9."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_min_in_low_6_bits_of_byte8(self, edid):
        result = set_vrr_range(edid, min_hz=42, max_hz=120)
        _, payload = _hf_payload_bytes(result)
        assert payload[8] & 0x3F == 42

    def test_max_low_8_in_byte9(self, edid):
        result = set_vrr_range(edid, min_hz=10, max_hz=0xAB)
        _, payload = _hf_payload_bytes(result)
        assert payload[9] == 0xAB

    def test_max_high_2_bits_in_byte8_bits_7_6(self, edid):
        """max_hz = 0x2FF → bits 8..9 of max = 0b10, packed into byte8 bits 7..6."""
        result = set_vrr_range(edid, min_hz=1, max_hz=0x2FF)
        _, payload = _hf_payload_bytes(result)
        assert (payload[8] >> 6) & 0x03 == 0x02
        assert payload[9] == 0xFF

    def test_max_1023_sets_both_high_bits(self, edid):
        result = set_vrr_range(edid, min_hz=1, max_hz=1023)
        _, payload = _hf_payload_bytes(result)
        assert (payload[8] >> 6) & 0x03 == 0x03
        assert payload[9] == 0xFF

    def test_min_48_full_6_bits(self, edid):
        result = set_vrr_range(edid, min_hz=48, max_hz=120)
        _, payload = _hf_payload_bytes(result)
        assert payload[8] & 0x3F == 48

    def test_min_zero_max_zero(self, edid):
        result = set_vrr_range(edid, min_hz=0, max_hz=0)
        _, payload = _hf_payload_bytes(result)
        assert payload[8] & 0x3F == 0
        assert payload[9] == 0
        assert (payload[8] >> 6) & 0x03 == 0

    def test_only_bytes_8_and_9_change(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_vrr_range(edid, min_hz=20, max_hz=200)
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i in (8, 9):
                continue
            assert before[i] == after[i]

    def test_reject_negative_min(self, edid):
        with pytest.raises(ValueError, match="min"):
            set_vrr_range(edid, min_hz=-1, max_hz=120)

    def test_reject_negative_max(self, edid):
        with pytest.raises(ValueError, match="max"):
            set_vrr_range(edid, min_hz=0, max_hz=-1)


class TestSetDsc1p2ByteLevel:
    """Pin DSC 1.2 flag at HF-VSDB byte 10, bit 7."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_enable_sets_bit7_byte10(self, edid):
        result = set_dsc_1p2(edid, True)
        _, payload = _hf_payload_bytes(result)
        assert payload[10] & 0x80 == 0x80

    def test_disable_clears_bit7_byte10(self, edid):
        enabled = set_dsc_1p2(edid, True)
        result = set_dsc_1p2(enabled, False)
        _, payload = _hf_payload_bytes(result)
        assert payload[10] & 0x80 == 0

    def test_low_7_bits_of_byte10_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_dsc_1p2(edid, True)
        _, after = _hf_payload_bytes(result)
        assert before[10] & 0x7F == after[10] & 0x7F

    def test_disable_changes_only_dsc_fields(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_dsc_1p2(edid, False)
        _, after = _hf_payload_bytes(result)
        expected = before.copy()
        expected[10] &= 0x30  # Keep both QMS flags.
        expected[11] = 0
        expected[12] &= 0xC0
        assert after == expected


class TestSetHdmiTmdsClockByteLevel:
    """Pin TMDS clock encoding: byte 6 = clock_mhz // 5 in HDMI VSDB."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_byte6_equals_clock_div_5(self, edid):
        result = set_hdmi_tmds_clock(edid, 300)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[6] == 60  # 300/5

    def test_zero_encodes_as_zero(self, edid):
        result = set_hdmi_tmds_clock(edid, 0)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[6] == 0

    def test_max_340_encodes_as_68(self, edid):
        result = set_hdmi_tmds_clock(edid, 340)
        _, payload = _hdmi_payload_bytes(result)
        assert payload[6] == 68

    def test_only_byte6_changes(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_tmds_clock(edid, 340)
        _, after = _hdmi_payload_bytes(result)
        for i in range(len(before)):
            if i == 6:
                continue
            assert before[i] == after[i]

    def test_reject_not_multiple_of_5(self, edid):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_hdmi_tmds_clock(edid, 7)


class TestSetAllmByteLevel:
    """Pin ALLM flag at HF-VSDB byte 7, bit 1 (mask 0x02)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_enable_sets_bit1_byte7(self, edid):
        result = set_allm(edid, True)
        _, payload = _hf_payload_bytes(result)
        assert payload[7] & 0x02 == 0x02

    def test_disable_clears_bit1_byte7(self, edid):
        enabled = set_allm(edid, True)
        result = set_allm(enabled, False)
        _, payload = _hf_payload_bytes(result)
        assert payload[7] & 0x02 == 0

    def test_other_bits_of_byte7_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_allm(edid, not bool(before[7] & 0x02))
        _, after = _hf_payload_bytes(result)
        # All bits except 0x02 must be unchanged.
        assert before[7] & ~0x02 == after[7] & ~0x02

    def test_fapa_bit_unaffected(self, edid):
        """ALLM toggle must not touch FAPA bit (mask 0x01)."""
        _, before = _hf_payload_bytes(edid)
        result = set_allm(edid, True)
        _, after = _hf_payload_bytes(result)
        assert before[7] & 0x01 == after[7] & 0x01

    def test_only_byte7_changes(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_allm(edid, not bool(before[7] & 0x02))
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i == 7:
                continue
            assert before[i] == after[i]


class TestSetFapaByteLevel:
    """Pin FAPA flag at HF-VSDB byte 7, bit 0 (mask 0x01)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_enable_sets_bit0_byte7(self, edid):
        result = set_fapa(edid, True)
        _, payload = _hf_payload_bytes(result)
        assert payload[7] & 0x01 == 0x01

    def test_disable_clears_bit0_byte7(self, edid):
        enabled = set_fapa(edid, True)
        result = set_fapa(enabled, False)
        _, payload = _hf_payload_bytes(result)
        assert payload[7] & 0x01 == 0

    def test_other_bits_of_byte7_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_fapa(edid, not bool(before[7] & 0x01))
        _, after = _hf_payload_bytes(result)
        assert before[7] & ~0x01 == after[7] & ~0x01

    def test_allm_bit_unaffected(self, edid):
        """FAPA toggle must not touch ALLM bit (mask 0x02)."""
        _, before = _hf_payload_bytes(edid)
        result = set_fapa(edid, True)
        _, after = _hf_payload_bytes(result)
        assert before[7] & 0x02 == after[7] & 0x02

    def test_only_byte7_changes(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_fapa(edid, not bool(before[7] & 0x01))
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i == 7:
                continue
            assert before[i] == after[i]


class TestSetHdmiPhysicalAddressByteLevel:
    """Pin physical address packing at HDMI VSDB bytes 3-4."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_byte3_high_nibble_X_low_nibble_Y(self, edid):
        result = set_hdmi_physical_address(edid, "5.7.9.11")
        _, payload = _hdmi_payload_bytes(result)
        assert payload[3] == (5 << 4) | 7  # 0x57
        assert payload[4] == (9 << 4) | 11  # 0x9B

    def test_max_components(self, edid):
        result = set_hdmi_physical_address(edid, "15.15.15.15")
        _, payload = _hdmi_payload_bytes(result)
        assert payload[3] == 0xFF
        assert payload[4] == 0xFF

    def test_zero_components(self, edid):
        result = set_hdmi_physical_address(edid, "0.0.0.0")
        _, payload = _hdmi_payload_bytes(result)
        assert payload[3] == 0x00
        assert payload[4] == 0x00

    def test_only_bytes_3_and_4_change(self, edid):
        _, before = _hdmi_payload_bytes(edid)
        result = set_hdmi_physical_address(edid, "2.4.6.8")
        _, after = _hdmi_payload_bytes(result)
        for i in range(len(before)):
            if i in (3, 4):
                continue
            assert before[i] == after[i]


class TestSetMaxTmdsCharacterRateByteLevel:
    """Pin Max TMDS character rate at HF-VSDB byte 4 = rate // 5."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_byte4_equals_rate_div_5(self, edid):
        result = set_max_tmds_character_rate(edid, 600)
        _, payload = _hf_payload_bytes(result)
        assert payload[4] == 120

    def test_zero_value(self, edid):
        result = set_max_tmds_character_rate(edid, 0)
        _, payload = _hf_payload_bytes(result)
        assert payload[4] == 0

    def test_max_600_value(self, edid):
        result = set_max_tmds_character_rate(edid, 600)
        _, payload = _hf_payload_bytes(result)
        assert payload[4] == 120

    def test_only_byte4_changes(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_max_tmds_character_rate(edid, 345)
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i == 4:
                continue
            assert before[i] == after[i]


class TestSetMaxFrlRateByteLevel:
    """Pin Max FRL Rate at HF-VSDB byte 6, bits 7..4 (high nibble)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_high_nibble_byte6_equals_rate(self, edid):
        for rate in range(10):
            result = set_max_frl_rate(edid, rate)
            _, payload = _hf_payload_bytes(result)
            assert (payload[6] >> 4) & 0x0F == rate

    def test_low_nibble_byte6_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_max_frl_rate(edid, 3)
        _, after = _hf_payload_bytes(result)
        assert before[6] & 0x0F == after[6] & 0x0F

    def test_only_byte6_changes(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_max_frl_rate(edid, 4)
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i == 6:
                continue
            assert before[i] == after[i]


class TestSetDscFrlRateByteLevel:
    """Pin DSC FRL rate at HF-VSDB byte 11, bits 7..4 (high nibble)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_high_nibble_byte11(self, edid):
        for rate in range(10):
            result = set_dsc_frl_rate(edid, rate)
            _, payload = _hf_payload_bytes(result)
            assert (payload[11] >> 4) & 0x0F == rate

    def test_low_nibble_byte11_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_dsc_frl_rate(edid, 2)
        _, after = _hf_payload_bytes(result)
        assert before[11] & 0x0F == after[11] & 0x0F


class TestSetDscMaxSlicesByteLevel:
    """Pin DSC Max Slices at HF-VSDB byte 11, bits 3..0 (low nibble)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_low_nibble_byte11(self, edid):
        for s in [0, 4, 7]:
            result = set_dsc_max_slices(edid, s)
            _, payload = _hf_payload_bytes(result)
            assert payload[11] & 0x0F == s

    def test_high_nibble_byte11_preserved(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_dsc_max_slices(edid, 5)
        _, after = _hf_payload_bytes(result)
        assert before[11] & 0xF0 == after[11] & 0xF0


class TestSetDscMaxChunkBytesByteLevel:
    """Pin DSC Max Chunk Bytes at HF-VSDB byte 12 (full byte)."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_byte12_full_value(self, edid):
        for v in [0, 2, 17, 63, 64]:
            result = set_dsc_max_chunk_bytes(edid, v)
            _, payload = _hf_payload_bytes(result)
            assert payload[12] & 63 == (v - 1 if v else 0)

    def test_only_byte12_changes(self, edid):
        _, before = _hf_payload_bytes(edid)
        result = set_dsc_max_chunk_bytes(edid, 33)
        _, after = _hf_payload_bytes(result)
        for i in range(len(before)):
            if i == 12:
                continue
            assert before[i] == after[i]


class TestValidateFrlRateByteLevel:
    """Validate FRL rate warnings: pure logic, no mutation of EDID."""

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_zero_proposed_skips_tmds_check(self, edid):
        """proposed_rate=0 → no TMDS-clock warning even if HDMI 1.4."""
        warnings = validate_frl_rate(edid, 0)
        for w in warnings:
            assert "HDMI 1.4" not in w

    def test_warning_only_when_strictly_greater(self, edid):
        """No 'exceeds' warning when proposed == current."""
        if edid.cta and edid.cta.hf_vsdb:
            current = edid.cta.hf_vsdb.max_frl_rate
            warnings = validate_frl_rate(edid, current)
            assert not any("exceeds" in w.lower() for w in warnings)


# ── End M2.A byte-level pin tests ─────────────────────────────────────────────


# ═══════════════════════════════════════════════════════════════════════════════
# M2.B byte-level pins for edid_wizard/modifier/base.py (kills ~150 of 222 raw
# survivors across set_display_range_limits, set_chromaticity, set_base_features,
# set_monitor_name).
# ═══════════════════════════════════════════════════════════════════════════════


def _fd_offset(raw):
    """Locate the Display Range Limits (0xFD) descriptor in the base block."""
    for i in range(4):
        off = 54 + i * 18
        if raw[off] == 0 and raw[off + 1] == 0 and raw[off + 3] == 0xFD:
            return off
    raise AssertionError("FD descriptor not found in fixture")


def _fc_offset(raw):
    """Locate the Monitor Name (0xFC) descriptor in the base block."""
    for i in range(4):
        off = 54 + i * 18
        if raw[off] == 0 and raw[off + 1] == 0 and raw[off + 3] == 0xFC:
            return off
    raise AssertionError("FC descriptor not found in fixture")


class TestSetDisplayRangeLimitsByteLevel:
    """Pin exact byte writes for the 18-byte FD descriptor (offsets 5..9).

    Confirms each setter writes to its documented byte AND does NOT perturb
    any of the other 17 bytes of the descriptor or any other base-block byte.
    Targets the 71 raw survivors in set_display_range_limits — boundary
    NumberReplacer mutants on 1, 255, 10, 2550, the byte indices (5..9),
    and the // 10 conversion.
    """

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    # ── Byte location pins ────────────────────────────────────────────────
    @pytest.mark.parametrize("kwarg,offset_within_fd,value", [
        ("min_v_rate_hz", 5, 48),
        ("max_v_rate_hz", 6, 144),
        ("min_h_rate_khz", 7, 30),
        ("max_h_rate_khz", 8, 200),
    ])
    def test_writes_exact_byte_at_offset(self, edid, kwarg, offset_within_fd, value):
        fd = _fd_offset(edid.raw)
        result = set_display_range_limits(edid, **{kwarg: value})
        assert result.raw[fd + offset_within_fd] == value

    def test_max_pixel_clock_writes_value_divided_by_10(self, edid):
        """max_pixel_clock_mhz=600 → byte = 60; 1200 → 120; 2550 → 255."""
        fd = _fd_offset(edid.raw)
        for mhz, expected in [(600, 60), (1200, 120), (2550, 255), (10, 1)]:
            result = set_display_range_limits(edid, max_pixel_clock_mhz=mhz)
            assert result.raw[fd + 9] == expected, f"{mhz}MHz → expected {expected}"

    # ── Untouched-byte pins ──────────────────────────────────────────────
    @pytest.mark.parametrize("kwarg,offset_within_fd,value", [
        ("min_v_rate_hz", 5, 48),
        ("max_v_rate_hz", 6, 200),
        ("min_h_rate_khz", 7, 30),
        ("max_h_rate_khz", 8, 250),
    ])
    def test_other_fd_bytes_unchanged(self, edid, kwarg, offset_within_fd, value):
        fd = _fd_offset(edid.raw)
        before = bytes(edid.raw[fd:fd + 18])
        result = set_display_range_limits(edid, **{kwarg: value})
        after = bytes(result.raw[fd:fd + 18])
        for i in range(18):
            if i == offset_within_fd:
                continue
            assert before[i] == after[i], f"FD byte {i} changed unexpectedly"

    def test_max_pixel_clock_other_fd_bytes_unchanged(self, edid):
        fd = _fd_offset(edid.raw)
        before = bytes(edid.raw[fd:fd + 18])
        result = set_display_range_limits(edid, max_pixel_clock_mhz=1200)
        after = bytes(result.raw[fd:fd + 18])
        for i in range(18):
            if i == 9:
                continue
            assert before[i] == after[i]

    def test_other_descriptors_untouched(self, edid):
        """Bytes outside the FD descriptor (and checksum) must not change."""
        fd = _fd_offset(edid.raw)
        before = bytearray(edid.raw[:128])
        result = set_display_range_limits(edid, min_v_rate_hz=99)
        after = bytearray(result.raw[:128])
        # Zero out the FD descriptor and checksum byte in both copies.
        for i in range(fd, fd + 18):
            before[i] = 0
            after[i] = 0
        before[127] = 0
        after[127] = 0
        assert bytes(before) == bytes(after)

    # ── None-preservation pins ────────────────────────────────────────────
    def test_all_none_no_byte_changes(self, edid):
        """Calling with all None must leave every FD byte unchanged."""
        fd = _fd_offset(edid.raw)
        result = set_display_range_limits(edid)
        assert bytes(result.raw[fd:fd + 18]) == bytes(edid.raw[fd:fd + 18])

    # ── Boundary pins (kills 1↔0, 255↔256, 10↔9/11, 2550↔2551) ────────────
    # NOTE: the R5 round-1 fix added a cross-field min<=max guard mirroring
    # set_vrr_range. Boundary writes that previously passed in isolation
    # (e.g. min_v_rate_hz=255 with lg_g4's existing max_v=144) now violate
    # the ordering check, so each pair is supplied together — boundary
    # byte-write intent is preserved.
    def test_min_v_rate_accepts_1_and_255(self, edid):
        fd = _fd_offset(edid.raw)
        assert set_display_range_limits(
            edid, min_v_rate_hz=1, max_v_rate_hz=255,
        ).raw[fd + 5] == 1
        assert set_display_range_limits(
            edid, min_v_rate_hz=255, max_v_rate_hz=255,
        ).raw[fd + 5] == 255

    def test_min_v_rate_rejects_0_and_256(self, edid):
        with pytest.raises(ValueError):
            set_display_range_limits(edid, min_v_rate_hz=0)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, min_v_rate_hz=256)

    def test_max_v_rate_accepts_1_and_255(self, edid):
        fd = _fd_offset(edid.raw)
        assert set_display_range_limits(
            edid, min_v_rate_hz=1, max_v_rate_hz=1,
        ).raw[fd + 6] == 1
        assert set_display_range_limits(
            edid, min_v_rate_hz=1, max_v_rate_hz=255,
        ).raw[fd + 6] == 255

    def test_max_v_rate_rejects_0_and_256(self, edid):
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_v_rate_hz=0)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_v_rate_hz=256)

    def test_min_h_rate_accepts_1_and_255(self, edid):
        fd = _fd_offset(edid.raw)
        assert set_display_range_limits(
            edid, min_h_rate_khz=1, max_h_rate_khz=255,
        ).raw[fd + 7] == 1
        assert set_display_range_limits(
            edid, min_h_rate_khz=255, max_h_rate_khz=255,
        ).raw[fd + 7] == 255

    def test_min_h_rate_rejects_0_and_256(self, edid):
        with pytest.raises(ValueError):
            set_display_range_limits(edid, min_h_rate_khz=0)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, min_h_rate_khz=256)

    def test_max_h_rate_accepts_1_and_255(self, edid):
        fd = _fd_offset(edid.raw)
        assert set_display_range_limits(
            edid, min_h_rate_khz=1, max_h_rate_khz=1,
        ).raw[fd + 8] == 1
        assert set_display_range_limits(
            edid, min_h_rate_khz=1, max_h_rate_khz=255,
        ).raw[fd + 8] == 255

    def test_max_h_rate_rejects_0_and_256(self, edid):
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_h_rate_khz=0)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_h_rate_khz=256)

    def test_max_pixel_clock_accepts_boundaries(self, edid):
        fd = _fd_offset(edid.raw)
        assert set_display_range_limits(edid, max_pixel_clock_mhz=10).raw[fd + 9] == 1
        assert set_display_range_limits(edid, max_pixel_clock_mhz=2550).raw[fd + 9] == 255

    def test_max_pixel_clock_rejects_out_of_range(self, edid):
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_pixel_clock_mhz=0)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_pixel_clock_mhz=9)
        with pytest.raises(ValueError):
            set_display_range_limits(edid, max_pixel_clock_mhz=2560)

    def test_max_pixel_clock_rejects_non_multiple_of_10(self, edid):
        for bad in (11, 15, 99, 555, 1001):
            with pytest.raises(ValueError):
                set_display_range_limits(edid, max_pixel_clock_mhz=bad)


class TestSetChromaticityByteLevel:
    """Pin exact byte writes for the 10-byte chromaticity block (bytes 25-34).

    Encoding (per source):
      byte 25 = low1: 2-bit lows for indices 0..3 packed at bits [7:6][5:4][3:2][1:0]
      byte 26 = low2: 2-bit lows for indices 4..7 packed the same way
      bytes 27..34 = high 8 bits for indices 0..7

    Index order: red_x, red_y, green_x, green_y, blue_x, blue_y, white_x, white_y.
    The 10-bit value is round(val * 1024), capped at 1023.
    """

    PARAMS = [
        (0, "red_x", 27),
        (1, "red_y", 28),
        (2, "green_x", 29),
        (3, "green_y", 30),
        (4, "blue_x", 31),
        (5, "blue_y", 32),
        (6, "white_x", 33),
        (7, "white_y", 34),
    ]

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    @pytest.mark.parametrize("idx,kwarg,high_byte_offset", PARAMS)
    def test_high_byte_written_correctly(self, edid, idx, kwarg, high_byte_offset):
        """Setting a coord to 1.0 → encoded = 1023 → high byte = 1023>>2 = 255."""
        result = set_chromaticity(edid, **{kwarg: 1.0})
        assert result.raw[high_byte_offset] == (1023 >> 2) & 0xFF

    @pytest.mark.parametrize("idx,kwarg,high_byte_offset", PARAMS)
    def test_value_zero_clears_high_byte(self, edid, idx, kwarg, high_byte_offset):
        """val=0.0 → encoded=0 → high byte=0."""
        result = set_chromaticity(edid, **{kwarg: 0.0})
        assert result.raw[high_byte_offset] == 0

    @pytest.mark.parametrize("idx,kwarg,high_byte_offset", PARAMS)
    def test_known_encoding_640_high_byte(self, edid, idx, kwarg, high_byte_offset):
        """0.640 → round(0.640 * 1024) = 655; high byte = 655 >> 2 = 163."""
        result = set_chromaticity(edid, **{kwarg: 0.640})
        assert result.raw[high_byte_offset] == 655 >> 2

    @pytest.mark.parametrize("idx,kwarg,high_byte_offset", PARAMS)
    def test_low_bits_packed_in_correct_position(self, edid, idx, kwarg, high_byte_offset):
        """For each index, the low 2 bits land at the documented position.

        Use val=1.0 → encoded=1023 (binary ...11), so low bits are 0b11.
        For indices 0..3, those bits live in byte 25 at shift (6 - 2*idx).
        For indices 4..7, in byte 26 at shift (6 - 2*(idx-4)).
        """
        result = set_chromaticity(edid, **{kwarg: 1.0})
        low_bits = 1023 & 0x03
        if idx < 4:
            shift = 6 - 2 * idx
            low_byte = result.raw[25]
        else:
            shift = 6 - 2 * (idx - 4)
            low_byte = result.raw[26]
        assert (low_byte >> shift) & 0x03 == low_bits

    def test_round_value_uses_round_not_int(self, edid):
        """0.6005 * 1024 = 614.912 → round = 615 (NOT int trunc = 614)."""
        result = set_chromaticity(edid, red_x=0.6005)
        assert result.raw[27] == 615 >> 2
        assert (result.raw[25] >> 6) & 0x03 == 615 & 0x03

    def test_value_1p0_capped_to_1023(self, edid):
        """round(1.0 * 1024) = 1024 → capped to 1023 → high byte 255, low bits 3."""
        result = set_chromaticity(edid, red_x=1.0)
        assert result.raw[27] == 255
        assert (result.raw[25] >> 6) & 0x03 == 3

    def test_bytes_outside_25_34_unchanged(self, edid):
        """Setting chromaticity must not perturb bytes 0-24 or 35-126."""
        before = bytearray(edid.raw[:128])
        result = set_chromaticity(edid, red_x=0.5, blue_y=0.25, white_x=0.3)
        after = bytearray(result.raw[:128])
        for i in list(range(0, 25)) + list(range(35, 127)):
            assert before[i] == after[i], f"byte {i} changed unexpectedly"

    def test_none_preserves_all_ten_bytes(self, edid):
        """All-None call must leave bytes 25..34 byte-identical."""
        result = set_chromaticity(edid)
        assert bytes(result.raw[25:35]) == bytes(edid.raw[25:35])

    def test_setting_red_x_does_not_change_other_high_bytes(self, edid):
        """Set red_x only; high bytes 28..34 (red_y..white_y) unchanged."""
        result = set_chromaticity(edid, red_x=0.4)
        for off in range(28, 35):
            assert result.raw[off] == edid.raw[off], f"byte {off} changed"

    def test_setting_white_y_does_not_change_other_high_bytes(self, edid):
        """Set white_y only; high bytes 27..33 unchanged."""
        result = set_chromaticity(edid, white_y=0.4)
        for off in range(27, 34):
            assert result.raw[off] == edid.raw[off], f"byte {off} changed"

    def test_invalid_high_rejected(self, edid):
        with pytest.raises(ValueError):
            set_chromaticity(edid, red_x=1.5)

    def test_invalid_negative_rejected(self, edid):
        with pytest.raises(ValueError):
            set_chromaticity(edid, blue_y=-0.001)


class TestSetBaseFeaturesByteLevel:
    """Pin exact byte writes for screen size (21,22), gamma (23), DPMS (24).

    Targets the 51 raw survivors: NumberReplacer on byte indices 21..24,
    on the gamma * 100 - 100 transform, and on the DPMS masks 0x80/0x40/0x20.
    """

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_screen_width_writes_byte_21(self, edid):
        for v in (0, 1, 80, 160, 255):
            result = set_base_features(edid, screen_width_cm=v)
            assert result.raw[21] == v

    def test_screen_height_writes_byte_22(self, edid):
        for v in (0, 1, 45, 90, 255):
            result = set_base_features(edid, screen_height_cm=v)
            assert result.raw[22] == v

    def test_gamma_writes_byte_23(self, edid):
        """gamma * 100 - 100 → byte; gamma=2.2 → 120, gamma=1.0 → 0, gamma=3.54 → 254."""
        for g, expected in [(1.0, 0), (2.2, 120), (2.4, 140), (3.54, 254)]:
            result = set_base_features(edid, gamma=g)
            assert result.raw[23] == expected, f"gamma={g} → expected {expected}"

    def test_dpms_standby_sets_bit_0x80(self, edid):
        old = edid.raw[24]
        result_t = set_base_features(edid, dpms_standby=True)
        result_f = set_base_features(edid, dpms_standby=False)
        assert result_t.raw[24] & 0x80 == 0x80
        assert result_f.raw[24] & 0x80 == 0
        assert result_t.raw[24] & ~0x80 & 0xFF == old & ~0x80 & 0xFF
        assert result_f.raw[24] & ~0x80 & 0xFF == old & ~0x80 & 0xFF

    def test_dpms_suspend_sets_bit_0x40(self, edid):
        old = edid.raw[24]
        result_t = set_base_features(edid, dpms_suspend=True)
        result_f = set_base_features(edid, dpms_suspend=False)
        assert result_t.raw[24] & 0x40 == 0x40
        assert result_f.raw[24] & 0x40 == 0
        assert result_t.raw[24] & ~0x40 & 0xFF == old & ~0x40 & 0xFF
        assert result_f.raw[24] & ~0x40 & 0xFF == old & ~0x40 & 0xFF

    def test_dpms_active_off_sets_bit_0x20(self, edid):
        old = edid.raw[24]
        result_t = set_base_features(edid, dpms_active_off=True)
        result_f = set_base_features(edid, dpms_active_off=False)
        assert result_t.raw[24] & 0x20 == 0x20
        assert result_f.raw[24] & 0x20 == 0
        assert result_t.raw[24] & ~0x20 & 0xFF == old & ~0x20 & 0xFF
        assert result_f.raw[24] & ~0x20 & 0xFF == old & ~0x20 & 0xFF

    def test_dpms_combined_writes_exact_mask(self, edid):
        """Setting all three DPMS True ORs in 0xE0; combined with old bits."""
        old = edid.raw[24]
        result = set_base_features(
            edid, dpms_standby=True, dpms_suspend=True, dpms_active_off=True,
        )
        assert result.raw[24] & 0xE0 == 0xE0
        assert result.raw[24] & 0x1F == old & 0x1F

    def test_dpms_none_preserves_byte_24(self, edid):
        """All DPMS None must leave byte 24 unchanged."""
        result = set_base_features(edid, screen_width_cm=99)
        assert result.raw[24] == edid.raw[24]

    def test_screen_width_invalid_boundaries(self, edid):
        with pytest.raises(ValueError):
            set_base_features(edid, screen_width_cm=-1)
        with pytest.raises(ValueError):
            set_base_features(edid, screen_width_cm=256)

    def test_screen_height_invalid_boundaries(self, edid):
        with pytest.raises(ValueError):
            set_base_features(edid, screen_height_cm=-1)
        with pytest.raises(ValueError):
            set_base_features(edid, screen_height_cm=256)

    def test_gamma_accepts_boundaries(self, edid):
        set_base_features(edid, gamma=1.0)
        set_base_features(edid, gamma=3.54)

    def test_gamma_rejects_below_1(self, edid):
        with pytest.raises(ValueError):
            set_base_features(edid, gamma=0.99)

    def test_gamma_rejects_above_3p54(self, edid):
        with pytest.raises(ValueError):
            set_base_features(edid, gamma=3.55)

    def test_screen_width_does_not_touch_other_bytes(self, edid):
        result = set_base_features(edid, screen_width_cm=99)
        before = bytearray(edid.raw[:128])
        after = bytearray(result.raw[:128])
        before[21] = 0
        after[21] = 0
        before[127] = 0
        after[127] = 0
        assert bytes(before) == bytes(after)

    def test_gamma_does_not_touch_other_bytes(self, edid):
        result = set_base_features(edid, gamma=2.4)
        before = bytearray(edid.raw[:128])
        after = bytearray(result.raw[:128])
        before[23] = 0
        after[23] = 0
        before[127] = 0
        after[127] = 0
        assert bytes(before) == bytes(after)

    def test_all_none_preserves_bytes_21_through_24(self, edid):
        result = set_base_features(edid)
        assert bytes(result.raw[21:25]) == bytes(edid.raw[21:25])


class TestSetMonitorNameByteLevel:
    """Pin descriptor tag 0xFC preserved + name bytes at fc+5..fc+17.

    Targets 17 raw survivors in set_monitor_name: byte indices 5, 18, 12,
    and the 0xFC tag check.
    """

    @pytest.fixture
    def edid(self, lg_g4):
        return lg_g4

    def test_tag_byte_remains_0xfc(self, edid):
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Hello")
        assert result.raw[fc + 3] == 0xFC

    def test_leading_three_zero_bytes_preserved(self, edid):
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Hello")
        assert result.raw[fc] == 0
        assert result.raw[fc + 1] == 0
        assert result.raw[fc + 2] == 0

    def test_offset_4_byte_unchanged(self, edid):
        """Byte fc+4 is the descriptor 'reserved/0' byte and must not change."""
        fc = _fc_offset(edid.raw)
        before = edid.raw[fc + 4]
        result = set_monitor_name(edid, "MyMonitor")
        assert result.raw[fc + 4] == before

    def test_short_name_followed_by_newline_then_spaces(self, edid):
        """Name shorter than 13 chars → name + 0x0A + 0x20 padding to fill 13."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Hi")
        slot = bytes(result.raw[fc + 5:fc + 18])
        assert slot == b"Hi\n" + b" " * 10
        assert len(slot) == 13

    def test_name_length_5_padded_correctly(self, edid):
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Hello")
        slot = bytes(result.raw[fc + 5:fc + 18])
        assert slot == b"Hello\n" + b" " * 7

    def test_name_length_12_has_newline_no_spaces(self, edid):
        """12-char name + \\n = 13 bytes; no space padding."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "A" * 12)
        slot = bytes(result.raw[fc + 5:fc + 18])
        assert slot == b"A" * 12 + b"\n"
        assert len(slot) == 13

    def test_name_length_13_no_newline_no_padding(self, edid):
        """Exactly 13 chars: no newline appended, no padding."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "A" * 13)
        slot = bytes(result.raw[fc + 5:fc + 18])
        assert slot == b"A" * 13

    def test_name_byte_offset_5_first_char(self, edid):
        """First name char lands at fc+5 (NumberReplacer guard for the +5)."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Xyzzy")
        assert result.raw[fc + 5] == ord("X")

    def test_name_byte_offset_17_last_byte(self, edid):
        """Last byte of slot is at fc+17 (NumberReplacer guard for +18 endpoint)."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "A" * 13)
        assert result.raw[fc + 17] == ord("A")

    def test_short_name_last_byte_is_space(self, edid):
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Hi")
        assert result.raw[fc + 17] == 0x20

    def test_other_descriptors_untouched(self, edid):
        """Setting monitor name must not perturb other descriptors or header."""
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "TestName")
        before = bytearray(edid.raw[:128])
        after = bytearray(result.raw[:128])
        for i in range(fc + 5, fc + 18):
            before[i] = 0
            after[i] = 0
        before[127] = 0
        after[127] = 0
        assert bytes(before) == bytes(after)

    def test_empty_name_rejected(self, edid):
        with pytest.raises(ValueError, match="1-13"):
            set_monitor_name(edid, "")

    def test_14_char_name_rejected(self, edid):
        with pytest.raises(ValueError, match="1-13"):
            set_monitor_name(edid, "A" * 14)

    def test_non_printable_rejected(self, edid):
        """0x1F is below 0x20, 0x7F is above 0x7E — both must raise."""
        with pytest.raises(ValueError, match="printable"):
            set_monitor_name(edid, "Hi\x1f")
        with pytest.raises(ValueError, match="printable"):
            set_monitor_name(edid, "Hi\x7f")

    def test_single_char_name_accepted_and_padded(self, edid):
        fc = _fc_offset(edid.raw)
        result = set_monitor_name(edid, "Z")
        slot = bytes(result.raw[fc + 5:fc + 18])
        assert slot == b"Z\n" + b" " * 11


# ═══════════════════════════════════════════════════════════════════════════════
# M3.C: modifier/_common.py helper byte-level pins
#
# Targets ~96 raw survivors in find_cta_data_block (31), find_hdmi_vsdb_header
# (28), find_hf_vsdb_header (23), find_cta_block_index (11), recalculate_checksum
# (2), rebuild_cta_edid (1).
# ═══════════════════════════════════════════════════════════════════════════════


# ── helpers ──────────────────────────────────────────────────────────────────

def _make_base_block() -> bytes:
    """Construct a minimal valid 128-byte base EDID block with extension=1."""
    ba = bytearray(128)
    # EDID header
    ba[0:8] = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
    # Manufacturer ID "ABC" -> packed
    ba[8] = 0x06  # ((1<<2)|(1>>3))
    ba[9] = 0x43  # rough
    # Edid version
    ba[18] = 0x01
    ba[19] = 0x04
    # extension count
    ba[126] = 0x01
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


def _make_cta_block(data_blocks: bytes = b"", dtd_section: bytes = b"") -> bytes:
    """
    Build a 128-byte CTA-861 extension block.

    Layout:
      [0]   = 0x02 (CTA tag)
      [1]   = 0x03 (revision)
      [2]   = dtd_offset (start of DTDs / first byte after data blocks)
      [3]   = 0x00 (capability flags)
      [4..] = data_blocks (variable-length CTA data blocks)
      [dtd_offset..127] = dtd_section + padding
      [127] = checksum
    """
    if len(data_blocks) > 123:
        raise ValueError("data_blocks too big")
    ba = bytearray(128)
    ba[0] = 0x02
    ba[1] = 0x03
    ba[3] = 0x00
    dtd_offset = 4 + len(data_blocks)
    ba[2] = dtd_offset
    ba[4:4 + len(data_blocks)] = data_blocks
    # place dtd_section starting at dtd_offset, leave checksum byte (127) zero
    max_dtd = 127 - dtd_offset
    chunk = dtd_section[:max_dtd]
    ba[dtd_offset:dtd_offset + len(chunk)] = chunk
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


def _db_header(tag: int, length: int) -> int:
    """Compose a CTA data-block header byte: tag in top 3 bits, length in low 5."""
    return ((tag & 0x07) << 5) | (length & 0x1F)


def _vsdb_block(oui: bytes, extra: bytes = b"") -> bytes:
    """Build a VSDB data block: header + 3-byte OUI + extra payload."""
    length = 3 + len(extra)
    if length > 0x1F:
        raise ValueError("VSDB too long")
    return bytes([_db_header(TAG_VSDB, length)]) + oui + extra


# ─────────────────────────────────────────────────────────────────────────────
# TestFindCtaDataBlockByteLevel — 31 survivors target
# ─────────────────────────────────────────────────────────────────────────────

class TestFindCtaDataBlockByteLevel:
    """Byte-level pins for find_cta_data_block (header_offset, payload_offset)."""

    def test_single_audio_block_returns_offset_4_and_payload_5(self):
        # An ADB with 3-byte SAD: header 0x23 (tag=1,len=3)
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=adb)
        result = find_cta_data_block(cta, TAG_AUDIO)
        assert result == (4, 5)

    def test_single_video_block_returns_offset_4(self):
        vdb = bytes([_db_header(TAG_VIDEO, 2), 0x10, 0x05])
        cta = _make_cta_block(data_blocks=vdb)
        assert find_cta_data_block(cta, TAG_VIDEO) == (4, 5)

    def test_speaker_block_offset(self):
        sab = bytes([_db_header(TAG_SPEAKER, 3), 0x01, 0x00, 0x00])
        cta = _make_cta_block(data_blocks=sab)
        assert find_cta_data_block(cta, TAG_SPEAKER) == (4, 5)

    def test_block_at_offset_after_other_block(self):
        # First: VDB len=2, then ADB len=3
        vdb = bytes([_db_header(TAG_VIDEO, 2), 0x10, 0x05])
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=vdb + adb)
        # VDB occupies 4..6 (header at 4, payload 5..6, ends at 7)
        # ADB header is at offset 7, payload at 8
        assert find_cta_data_block(cta, TAG_AUDIO) == (7, 8)
        assert find_cta_data_block(cta, TAG_VIDEO) == (4, 5)

    def test_missing_tag_returns_none(self):
        vdb = bytes([_db_header(TAG_VIDEO, 2), 0x10, 0x05])
        cta = _make_cta_block(data_blocks=vdb)
        assert find_cta_data_block(cta, TAG_AUDIO) is None

    def test_repeated_tag_retains_both_positions_and_requires_selection(self):
        from edid_wizard.layout import cta_records

        adb1 = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        adb2 = bytes([_db_header(TAG_AUDIO, 3), 0x0A, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=adb1 + adb2)
        with pytest.raises(ValueError, match="Ambiguous CTA tag"):
            find_cta_data_block(cta, TAG_AUDIO)
        assert [(r.offset, r.payload) for r in cta_records(cta)] == [(4, adb1[1:]), (8, adb2[1:])]

    def test_wrong_block_size_returns_none(self):
        assert find_cta_data_block(b"\x02" + b"\x00" * 126, TAG_AUDIO) is None
        assert find_cta_data_block(b"", TAG_AUDIO) is None

    def test_non_cta_block_returns_none(self):
        # Block[0] != 0x02
        ba = bytearray(_make_cta_block())
        ba[0] = 0x70
        ba[127] = compute_checksum(bytes(ba))
        assert find_cta_data_block(bytes(ba), TAG_AUDIO) is None

    def test_zero_length_dtd_offset_no_data_blocks(self):
        # dtd_offset = 4 means no data blocks — scanning starts at pos=4, exits
        cta = _make_cta_block(data_blocks=b"")
        assert cta[2] == 4
        assert find_cta_data_block(cta, TAG_AUDIO) is None

    def test_extended_tag_match(self):
        # TAG_EXTENDED (7), ext_tag=0x05 (Colorimetry Data Block)
        ext = bytes([_db_header(TAG_EXTENDED, 3), 0x05, 0x01, 0x00])
        cta = _make_cta_block(data_blocks=ext)
        assert find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x05) == (4, 5)

    def test_extended_tag_mismatch_returns_none(self):
        ext = bytes([_db_header(TAG_EXTENDED, 3), 0x05, 0x01, 0x00])
        cta = _make_cta_block(data_blocks=ext)
        assert find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x06) is None

    def test_extended_tag_skips_first_returns_second(self):
        # Two extended blocks with different ext tags
        ext1 = bytes([_db_header(TAG_EXTENDED, 3), 0x05, 0x01, 0x00])
        ext2 = bytes([_db_header(TAG_EXTENDED, 3), 0x06, 0x02, 0x00])
        cta = _make_cta_block(data_blocks=ext1 + ext2)
        # ext1 occupies 4..7, ext2 header at 8 payload at 9
        assert find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x06) == (8, 9)

    def test_overrun_invalidates_the_entire_collection(self):
        ba = bytearray(BLOCK_SIZE)
        ba[:4] = bytes([2, 3, 127, 0])
        positions = [(4, TAG_VIDEO), (36, TAG_AUDIO), (68, TAG_SPEAKER)]
        for offset, tag in positions:
            ba[offset] = _db_header(tag, 31)
        ba[100:102] = bytes([_db_header(TAG_EXTENDED, 27), 0x05])
        ba[127] = compute_checksum(bytes(ba))
        for _, tag in [*positions, (100, TAG_EXTENDED)]:
            with pytest.raises(ValueError, match="offset 100 crosses collection boundary 127"):
                find_cta_data_block(bytes(ba), tag)

        # The last payload byte can occupy byte 126. Byte 127 is the checksum.
        ba[100] = _db_header(TAG_EXTENDED, 26)
        ba[127] = compute_checksum(bytes(ba))
        for offset, tag in positions:
            assert find_cta_data_block(bytes(ba), tag) == (offset, offset + 1)
        assert find_cta_data_block(bytes(ba), TAG_EXTENDED, ext_tag=0x05) == (100, 101)

    def test_zero_length_block_advances_one(self):
        # header with length=0 → payload_end = pos+1; loop must advance by 1
        # A zero-length VIDEO block followed by an AUDIO block
        zero_vdb = bytes([_db_header(TAG_VIDEO, 0)])  # 1 byte
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=zero_vdb + adb)
        # zero_vdb at offset 4, then adb header at offset 5, payload at 6
        assert find_cta_data_block(cta, TAG_VIDEO) == (4, 5)
        assert find_cta_data_block(cta, TAG_AUDIO) == (5, 6)

    def test_zero_length_extended_block_has_no_tag(self):
        cta = _make_cta_block(data_blocks=bytes([_db_header(TAG_EXTENDED, 0)]))
        with pytest.raises(ValueError, match="Missing CTA extended tag at offset 4"):
            find_cta_data_block(cta, TAG_EXTENDED, ext_tag=0x05)

    def test_audio_payload_offset_is_header_plus_one(self):
        adb = bytes([_db_header(TAG_AUDIO, 6), 0x09, 0x7F, 0x07, 0x0B, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=adb)
        h, p = find_cta_data_block(cta, TAG_AUDIO)
        assert p == h + 1


# ─────────────────────────────────────────────────────────────────────────────
# TestFindHdmiVsdbHeaderOffsetByteLevel — 28 survivors target
# ─────────────────────────────────────────────────────────────────────────────

class TestFindHdmiVsdbHeaderOffsetByteLevel:
    """Pin behavior of find_hdmi_vsdb_header_offset (OUI 03-0C-00, LE encoding)."""

    def test_oui_constant_is_03_0c_00(self):
        # Lock the OUI byte order at the parser layer.
        assert bytes([0x03, 0x0C, 0x00]) == OUI_HDMI

    def test_finds_hdmi_vsdb_at_offset_4(self):
        vsdb = _vsdb_block(OUI_HDMI, extra=b"\x01\x02")
        cta = _make_cta_block(data_blocks=vsdb)
        assert find_hdmi_vsdb_header_offset(cta) == 4

    def test_finds_hdmi_vsdb_after_other_block(self):
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        vsdb = _vsdb_block(OUI_HDMI, extra=b"\x01\x02")
        cta = _make_cta_block(data_blocks=adb + vsdb)
        # ADB occupies 4..7, HDMI VSDB header at 8
        assert find_hdmi_vsdb_header_offset(cta) == 8

    def test_missing_returns_none(self):
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=adb)
        assert find_hdmi_vsdb_header_offset(cta) is None

    def test_hf_vsdb_not_mistaken_for_hdmi(self):
        # An HF-VSDB (different OUI) must NOT be reported as HDMI VSDB
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00\x00")
        cta = _make_cta_block(data_blocks=hf)
        assert find_hdmi_vsdb_header_offset(cta) is None

    def test_returns_hdmi_when_both_present(self):
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00\x00")
        hdmi = _vsdb_block(OUI_HDMI, extra=b"\x01\x02")
        cta = _make_cta_block(data_blocks=hf + hdmi)
        # hf is 6 bytes (header + 3 OUI + 2 extra) at 4..9, HDMI header at 10
        assert find_hdmi_vsdb_header_offset(cta) == 10

    def test_oui_first_byte_matters(self):
        # Mutate OUI byte 0: 0x04 instead of 0x03 → no match
        wrong = _vsdb_block(bytes([0x04, 0x0C, 0x00]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hdmi_vsdb_header_offset(cta) is None

    def test_oui_second_byte_matters(self):
        wrong = _vsdb_block(bytes([0x03, 0x0D, 0x00]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hdmi_vsdb_header_offset(cta) is None

    def test_oui_third_byte_matters(self):
        wrong = _vsdb_block(bytes([0x03, 0x0C, 0x01]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hdmi_vsdb_header_offset(cta) is None

    def test_vsdb_with_length_lt_3_skipped(self):
        # VSDB with length=2 (impossible OUI fit) → must not match even if first
        # 2 OUI bytes accidentally align.
        ba = bytearray(128)
        ba[0] = 0x02
        ba[1] = 0x03
        ba[3] = 0x00
        ba[4] = _db_header(TAG_VSDB, 2)
        ba[5] = 0x03
        ba[6] = 0x0C
        ba[2] = 7
        ba[127] = compute_checksum(bytes(ba))
        assert find_hdmi_vsdb_header_offset(bytes(ba)) is None

    def test_wrong_block_size_returns_none(self):
        assert find_hdmi_vsdb_header_offset(b"\x02" + b"\x00" * 100) is None

    def test_non_cta_block_returns_none(self):
        ba = bytearray(_make_cta_block(data_blocks=_vsdb_block(OUI_HDMI)))
        ba[0] = 0x70
        ba[127] = compute_checksum(bytes(ba))
        assert find_hdmi_vsdb_header_offset(bytes(ba)) is None

    def test_returned_offset_is_header_byte_not_oui(self):
        vsdb = _vsdb_block(OUI_HDMI, extra=b"\x01")
        cta = _make_cta_block(data_blocks=vsdb)
        h = find_hdmi_vsdb_header_offset(cta)
        # header byte = tag+length; tag=3 length=4 → 0x64
        assert cta[h] == ((TAG_VSDB & 0x07) << 5) | 4

    def test_non_vsdb_tag_with_matching_oui_bytes_skipped(self):
        # Audio block whose first 3 payload bytes happen to be 0x03, 0x0C, 0x00
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x03, 0x0C, 0x00])
        cta = _make_cta_block(data_blocks=adb)
        assert find_hdmi_vsdb_header_offset(cta) is None


# ─────────────────────────────────────────────────────────────────────────────
# TestFindHfVsdbHeaderOffsetByteLevel — 23 survivors target
# ─────────────────────────────────────────────────────────────────────────────

class TestFindHfVsdbHeaderOffsetByteLevel:
    """Pin behavior of find_hf_vsdb_header_offset (OUI D8-5D-C4)."""

    def test_oui_constant_is_d8_5d_c4(self):
        assert bytes([0xD8, 0x5D, 0xC4]) == OUI_HF_VSDB

    def test_finds_hf_vsdb_at_offset_4(self):
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00")
        cta = _make_cta_block(data_blocks=hf)
        assert find_hf_vsdb_header_offset(cta) == 4

    def test_finds_hf_vsdb_after_other_block(self):
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00")
        cta = _make_cta_block(data_blocks=adb + hf)
        assert find_hf_vsdb_header_offset(cta) == 8

    def test_missing_returns_none(self):
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        cta = _make_cta_block(data_blocks=adb)
        assert find_hf_vsdb_header_offset(cta) is None

    def test_hdmi_vsdb_not_mistaken_for_hf(self):
        hdmi = _vsdb_block(OUI_HDMI, extra=b"\x01\x02")
        cta = _make_cta_block(data_blocks=hdmi)
        assert find_hf_vsdb_header_offset(cta) is None

    def test_returns_hf_when_both_present(self):
        hdmi = _vsdb_block(OUI_HDMI, extra=b"\x01\x02")
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00")
        cta = _make_cta_block(data_blocks=hdmi + hf)
        # hdmi: header + 3 + 2 extra = 6 bytes at 4..9. hf header at 10.
        assert find_hf_vsdb_header_offset(cta) == 10

    def test_oui_first_byte_matters(self):
        wrong = _vsdb_block(bytes([0xD9, 0x5D, 0xC4]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hf_vsdb_header_offset(cta) is None

    def test_oui_second_byte_matters(self):
        wrong = _vsdb_block(bytes([0xD8, 0x5E, 0xC4]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hf_vsdb_header_offset(cta) is None

    def test_oui_third_byte_matters(self):
        wrong = _vsdb_block(bytes([0xD8, 0x5D, 0xC5]))
        cta = _make_cta_block(data_blocks=wrong)
        assert find_hf_vsdb_header_offset(cta) is None

    def test_wrong_block_size_returns_none(self):
        assert find_hf_vsdb_header_offset(b"") is None
        assert find_hf_vsdb_header_offset(b"\x02") is None

    def test_non_cta_block_returns_none(self):
        ba = bytearray(_make_cta_block(data_blocks=_vsdb_block(OUI_HF_VSDB)))
        ba[0] = 0x70
        ba[127] = compute_checksum(bytes(ba))
        assert find_hf_vsdb_header_offset(bytes(ba)) is None

    def test_returned_offset_is_header_byte(self):
        hf = _vsdb_block(OUI_HF_VSDB, extra=b"\x00\x00")
        cta = _make_cta_block(data_blocks=hf)
        h = find_hf_vsdb_header_offset(cta)
        # tag=VSDB(3), length = 3+2=5 → header 0x65
        assert cta[h] == ((TAG_VSDB & 0x07) << 5) | 5

    def test_non_vsdb_tag_with_matching_oui_bytes_skipped(self):
        adb = bytes([_db_header(TAG_AUDIO, 3), 0xD8, 0x5D, 0xC4])
        cta = _make_cta_block(data_blocks=adb)
        assert find_hf_vsdb_header_offset(cta) is None


# ─────────────────────────────────────────────────────────────────────────────
# TestFindCtaBlockIndexByteLevel — 11 survivors target
# ─────────────────────────────────────────────────────────────────────────────

class TestFindCtaBlockIndexByteLevel:
    """Pin block-index lookup across 1/2/3/4-block EDIDs."""

    def _make_edid(self, blocks: list[bytes]) -> bytes:
        # Recompute extension count in base[126] to match blocks count - 1
        base = bytearray(blocks[0])
        base[126] = len(blocks) - 1
        base[127] = compute_checksum(bytes(base))
        raw = bytes(base) + b"".join(blocks[1:])
        return raw

    def test_single_block_returns_none(self):
        base = _make_base_block()
        ba = bytearray(base)
        ba[126] = 0
        ba[127] = compute_checksum(bytes(ba))
        edid = parse_edid(bytes(ba))
        assert find_cta_block_index(edid) is None

    def test_cta_at_index_1(self):
        cta = _make_cta_block()
        raw = self._make_edid([_make_base_block(), cta])
        edid = parse_edid(raw)
        assert find_cta_block_index(edid) == 1

    def test_cta_at_index_2_with_non_cta_at_1(self):
        # Non-CTA extension at index 1 (start byte != 0x02), CTA at index 2
        nonext = bytearray(128)
        nonext[0] = 0x70  # DisplayID tag (not 0x02)
        nonext[127] = compute_checksum(bytes(nonext))
        cta = _make_cta_block()
        raw = self._make_edid([_make_base_block(), bytes(nonext), cta])
        edid = parse_edid(raw)
        assert find_cta_block_index(edid) == 2

    def test_returns_first_cta_when_multiple(self):
        cta1 = _make_cta_block()
        cta2 = _make_cta_block()
        raw = self._make_edid([_make_base_block(), cta1, cta2])
        edid = parse_edid(raw)
        assert find_cta_block_index(edid) == 1

    def test_skips_base_block_even_if_starts_with_0x02(self):
        # The loop starts at i=1, so index 0 must never be returned even if its
        # first byte happened to be 0x02. (Base header begins with 0x00, but pin
        # the loop start explicitly.)
        cta = _make_cta_block()
        raw = self._make_edid([_make_base_block(), cta])
        edid = parse_edid(raw)
        # Cannot mutate base[0] without breaking parse; instead check that with
        # only base + CTA, result is 1 (not 0).
        assert find_cta_block_index(edid) != 0
        assert find_cta_block_index(edid) == 1

    def test_no_cta_extension_returns_none(self):
        # Two-block EDID where extension block is not CTA (first byte != 0x02)
        nonext = bytearray(128)
        nonext[0] = 0x70
        nonext[127] = compute_checksum(bytes(nonext))
        raw = self._make_edid([_make_base_block(), bytes(nonext)])
        edid = parse_edid(raw)
        assert find_cta_block_index(edid) is None

    def test_cta_tag_byte_must_be_exactly_0x02(self):
        # A block whose first byte is 0x03 must NOT be reported as CTA.
        block3 = bytearray(128)
        block3[0] = 0x03
        block3[127] = compute_checksum(bytes(block3))
        cta = _make_cta_block()
        raw = self._make_edid([_make_base_block(), bytes(block3), cta])
        edid = parse_edid(raw)
        assert find_cta_block_index(edid) == 2

    def test_index_is_correct_multiple_of_block_size(self):
        # CTA at index 3 → byte offset 3*128 = 384
        nonext = bytearray(128)
        nonext[0] = 0x70
        nonext[127] = compute_checksum(bytes(nonext))
        cta = _make_cta_block()
        raw = self._make_edid([_make_base_block(), bytes(nonext), bytes(nonext), cta])
        edid = parse_edid(raw)
        idx = find_cta_block_index(edid)
        assert idx == 3
        assert edid.raw[idx * 128] == 0x02


# ─────────────────────────────────────────────────────────────────────────────
# TestRecalculateChecksumByteLevel — 2 survivors target
# ─────────────────────────────────────────────────────────────────────────────

class TestRecalculateChecksumByteLevel:
    """Pin recalculate_checksum: byte 127 makes sum mod 256 == 0."""

    def test_zeros_block_checksum(self):
        block = b"\x00" * 128
        result = recalculate_checksum(block)
        assert len(result) == 128
        assert sum(result) % 256 == 0
        # Bytes 0..126 unchanged
        assert result[:127] == block[:127]

    def test_arbitrary_bytes_checksum_at_127(self):
        ba = bytearray(range(128))
        ba[127] = 0xAB  # bogus checksum that we want fixed
        result = recalculate_checksum(bytes(ba))
        assert sum(result) % 256 == 0
        assert result[:127] == bytes(ba[:127])

    def test_checksum_at_offset_127_specifically(self):
        ba = bytearray(128)
        ba[0] = 0x10
        ba[50] = 0x20
        result = recalculate_checksum(bytes(ba))
        # Only byte 127 must change relative to the input
        for i in range(127):
            assert result[i] == ba[i], f"byte {i} changed"
        assert result[127] == (256 - (0x10 + 0x20)) & 0xFF

    def test_short_block_raises(self):
        with pytest.raises(ValueError, match=r"128"):
            recalculate_checksum(b"\x00" * 127)

    def test_long_block_raises(self):
        with pytest.raises(ValueError, match=r"128"):
            recalculate_checksum(b"\x00" * 129)

    def test_already_valid_block_unchanged(self):
        # If checksum is already correct, byte 127 stays the same.
        ba = bytearray(128)
        ba[0] = 0x42
        ba[127] = compute_checksum(bytes(ba))
        before = bytes(ba)
        result = recalculate_checksum(before)
        assert result == before


# ─────────────────────────────────────────────────────────────────────────────
# TestRebuildCtaEdidByteLevel — 1 survivor target
# ─────────────────────────────────────────────────────────────────────────────

class TestRebuildCtaEdidByteLevel:
    """Pin that rebuild_cta_edid replaces exactly bytes [idx*128, idx*128+128)."""

    def test_rebuild_at_index_1_replaces_only_cta_block(self):
        base = _make_base_block()
        cta = _make_cta_block()
        edid = parse_edid(base + cta)
        # Create a new CTA block with a distinct data block at offset 4
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        new_cta = _make_cta_block(data_blocks=adb)
        result = rebuild_cta_edid(edid, 1, new_cta)
        # Bytes 0..127 must equal original base
        assert result.raw[:128] == base
        # Bytes 128..256 must equal new_cta
        assert result.raw[128:256] == new_cta

    def test_rebuild_at_index_2_replaces_only_third_block(self):
        base_ba = bytearray(_make_base_block())
        base_ba[126] = 2  # two extension blocks
        base_ba[127] = compute_checksum(bytes(base_ba))
        base = bytes(base_ba)
        ext1 = _make_cta_block()
        ext2 = _make_cta_block()
        edid = parse_edid(base + ext1 + ext2)
        adb = bytes([_db_header(TAG_AUDIO, 3), 0x09, 0x7F, 0x07])
        new_cta = _make_cta_block(data_blocks=adb)
        with pytest.raises(ValueError, match="CTA selection changed"):
            rebuild_cta_edid(edid, 2, new_cta)
        result = rebuild_cta_edid(edid.with_extension(2), 2, new_cta)
        # Base unchanged
        assert result.raw[:128] == base
        # Block 1 unchanged
        assert result.raw[128:256] == ext1
        # Block 2 replaced
        assert result.raw[256:384] == new_cta


# ─────────────────────────────────────────────────────────────────────────────
# M4.B: insert_cta_block byte-level pins — modifier/__init__.py (4 survivors)
# ─────────────────────────────────────────────────────────────────────────────


class TestInsertCtaBlockExact:
    """Byte-level pins for modifier/__init__.py insert_cta_block (4 survivors)."""

    def _base_only(self) -> bytes:
        base = _make_base_block()
        # _make_base_block sets byte 126 = 1, but for base-only we need 0
        ba = bytearray(base)
        ba[126] = 0
        ba[127] = compute_checksum(bytes(ba))
        return bytes(ba)

    def test_byte_126_increments_by_exactly_one(self):
        raw = self._base_only()
        original_ext = raw[126]
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: byte 126 is original + 1
        assert result.raw[126] == original_ext + 1

    def test_byte_126_increment_pin_against_off_by_one(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        assert edid.base.extension_count == 0
        result = insert_cta_block(edid)
        # Hard pin: not 0, not 2, exactly 1
        assert result.base.extension_count == 1
        assert result.raw[126] == 1

    def test_total_length_is_256_bytes(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: length is base + 1 extension = 256 bytes (not 128 or 384)
        assert len(result.raw) == 256

    def test_new_cta_block_placed_at_offset_128(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: new CTA block starts at byte 128 (not 0, not 256)
        cta_block = result.raw[128:256]
        assert cta_block[0] == 0x02  # CTA tag
        assert cta_block[1] == 0x03  # revision 3
        assert cta_block[2] == 0x04  # dtd_offset
        assert cta_block[3] == 0x00  # flags

    def test_base_block_preserved_except_byte_126_and_127(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: bytes 0..125 of base are unchanged
        assert result.raw[:126] == raw[:126]
        # Byte 126 changed (incremented); byte 127 must be a valid new checksum
        assert result.raw[126] != raw[126] or result.raw[126] == 1
        # Base block checksum recomputed → block-level validation passes
        assert validate_checksum(result.raw[:128])

    def test_new_cta_block_checksum_valid(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: new CTA block has correct checksum (sum mod 256 == 0)
        assert validate_checksum(result.raw[128:256])

    def test_cta_block_byte_127_is_computed_checksum(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        cta = result.raw[128:256]
        # Pin: byte 127 == (-sum(0..126)) & 0xFF
        expected = (-sum(cta[:127])) & 0xFF
        assert cta[127] == expected

    def test_cta_block_unused_bytes_are_zero(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        cta = result.raw[128:256]
        # Pin: bytes 4..126 are zero (no DTDs, no data blocks)
        assert cta[4:127] == bytes(123)

    def test_raises_if_cta_already_present(self, lg_g4):
        with pytest.raises(ValueError, match="already has a CTA block"):
            insert_cta_block(lg_g4)

    def test_resulting_edid_parses_with_cta_present(self):
        raw = self._base_only()
        edid = parse_edid(raw)
        result = insert_cta_block(edid)
        # Pin: result.cta is not None (round-trip through parse_edid)
        assert result.cta is not None
        assert result.cta.revision == 3


# ═══════════════════════════════════════════════════════════════════════════════
# KILL5.C: modifier/cta.py + modifier/dtd.py + modifier/_common.py survivors
# (post-S20 targeted byte-level/edge-case pins)
# ═══════════════════════════════════════════════════════════════════════════════
#
# Mutations addressed below are categorized into:
#   ACTIONABLE — a focused unit test pins observable behavior
#   EQUIVALENT — documented below; no test is added because mutation cannot
#                change observable output.
#
# EQUIVALENT MUTATIONS (do not test — proven inert):
#
#   modifier/_common.py
#     L155 col 43-44  `ext_tag: int | None = None`  BitOr→Add
#       Reason: type annotation; PEP 604 union evaluated at class/function-def
#       time only for runtime-introspectable __annotations__ — does not affect
#       runtime control flow.  Survivor for all bool|None / int|None defaults.
#
#   modifier/cta.py
#     L117 col 18-19  `eotf_pq: bool | None = None`           BitOr→FloorDiv
#     L118 col 19-20  `eotf_hlg: bool | None = None`          BitOr→RShift
#     L147 col 21-22  `bt2020_rgb: bool | None = None`        BitOr→Pow
#     L149 col 17-18  `dci_p3: bool | None = None`            BitOr→RShift
#     L184 col 13-14  `bc: bool | None = None`                BitOr→LShift
#     L474 col 26-27  `it_overunderscan: int | None = None`   BitOr→FloorDiv
#       Reason: PEP 604 type annotations — same as above.
#
#     L391 col 49-50  `(header_byte & 0xE0) | ((length + 3) & 0x1F)` BitOr→BitXor
#       Reason: disjoint bit masks.  `(x & 0xE0)` covers bits 7:5 only, while
#       `(y & 0x1F)` covers bits 4:0 only — no bit position can be 1 in both
#       operands, so OR and XOR produce identical results for all inputs.
#
#     L499 col 32-33  `(old & ~0x03) | (ce_overunderscan & 0x03)` BitOr→BitXor
#       Reason: also disjoint masks.  `(old & ~0x03)` has bits 1:0 cleared and
#       `(ce_overunderscan & 0x03)` has only bits 1:0 possibly set.
#
#   modifier/dtd.py
#     L88 col 8-9  `(((v_front_porch >> 4) & 0x03) << 2)`  BitOr→BitXor
#       Reason: byte 11 packs h_fp[9:8] (bits 7:6), h_sync[9:8] (bits 5:4),
#       v_fp[5:4] (bits 3:2), v_sync[5:4] (bits 1:0) — every sub-expression
#       occupies a distinct 2-bit field, so OR and XOR are equivalent.
#
#     L205 col 17-18  `slot_index = -1`  USub→UAdd
#       Reason: `slot_index` is unconditionally reassigned inside the for-loop
#       because the preceding range check guarantees `0 <= index < num_dtds`
#       — `dtd_count == index` MUST match before `break`, so the initializer's
#       sign is never observed.


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / _common.can_fit_in_cta — L76 NumberReplacer (126)
# ─────────────────────────────────────────────────────────────────────────────

class TestCanFitInCtaBoundary126:
    """Only bytes 4 through 126 are available to the collection and descriptors."""

    @pytest.mark.parametrize("offset, room", [(4, 123), (120, 7), (126, 1), (127, 0)])
    def test_last_usable_byte(self, offset, room):
        blk = _make_cta_block(data_blocks=bytes(offset - 4))
        assert blk[2] == offset
        assert _can_fit_legacy(blk, room) is True
        assert _can_fit_legacy(blk, room + 1) is False
        assert _can_fit_legacy(blk, -1) is False

    def test_live_descriptor_reduces_capacity_by_eighteen(self):
        blk = bytearray(_make_cta_block())
        blk[4:22] = bytes([0x02, 0x3A]) + bytes(16)
        blk[127] = compute_checksum(bytes(blk))
        assert _can_fit_legacy(bytes(blk), 105) is True
        assert _can_fit_legacy(bytes(blk), 106) is False


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / _common.find_cta_data_block — L162 OrWithAnd
# ─────────────────────────────────────────────────────────────────────────────

class TestFindCtaDataBlockOrShortCircuit:
    """Pin OR semantics for the (size, tag) guard at L162."""

    def test_wrong_size_short_form_returns_none(self):
        # len != BLOCK_SIZE: the guard short-circuits and returns None
        # regardless of first byte.  Mutating `or` to `and` would require
        # BOTH conditions True, so a wrong-size block whose first byte is
        # 0x02 would slip past `and` and be processed → IndexError or wrong
        # behavior.  We pin the early-return.
        short = b"\x02\x03\x04\x00"
        assert find_cta_data_block(short, TAG_AUDIO) is None

    def test_correct_size_but_wrong_tag_byte_returns_none(self):
        # len == BLOCK_SIZE but block[0] != 0x02: original returns None.
        # Mutated `and` would require both conditions to be True for early
        # return — neither is, so it would proceed into the loop with a
        # non-CTA block.  Pin the early-return.
        ba = bytearray(BLOCK_SIZE)
        ba[0] = 0x70  # not 0x02
        ba[2] = 50  # plausible dtd_offset to encourage loop execution
        # Place an audio header at offset 4 so a buggy `and` form would
        # incorrectly find it.
        ba[4] = _db_header(TAG_AUDIO, 3)
        ba[5:8] = b"\x09\x7F\x07"
        assert find_cta_data_block(bytes(ba), TAG_AUDIO) is None

    def test_short_block_with_0x02_first_byte_returns_none(self):
        # len < BLOCK_SIZE but starts with 0x02 — original returns None
        # (size check first via OR short-circuit).  Mutated `and` would
        # evaluate len==BLOCK_SIZE False, block[0]!=0x02 False → AND False
        # → does NOT return None → falls through to read cta_raw[2] (which
        # may not exist).  Pin: returns None cleanly.
        short = bytes([0x02, 0x03, 0x04, 0x00])
        assert find_cta_data_block(short, TAG_AUDIO) is None


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / _common.find_hdmi_vsdb_header_offset — L133 Lt→IsNot
# ─────────────────────────────────────────────────────────────────────────────

class TestFindHdmiVsdbDtdOffsetGuard:
    """Pin `pos < dtd_offset` strict-less semantics at L133."""

    def test_dtd_offset_4_skips_scan(self):
        # dtd_offset = 4: loop never enters because pos starts at 4 and the
        # condition `4 < 4` is False.  A VSDB header byte placed at offset 4
        # must NOT be reported.  Mutated `pos is not dtd_offset` for non-
        # interned ints would continue looping past dtd_offset.
        ba = bytearray(BLOCK_SIZE)
        ba[0] = 0x02
        ba[1] = 0x03
        ba[2] = 4  # dtd_offset — no data block area
        ba[3] = 0x00
        # Put a *valid-looking* HDMI VSDB header at offset 4 (after dtd_offset).
        # With dtd_offset=4 the scan must NOT see it.
        ba[4] = _db_header(TAG_VSDB, 5)  # header tag=3 len=5 = 0x65
        ba[5] = 0x03  # OUI byte 0
        ba[6] = 0x0C  # OUI byte 1
        ba[7] = 0x00  # OUI byte 2
        ba[8] = 0x00
        ba[9] = 0x00
        ba[127] = compute_checksum(bytes(ba))
        assert find_hdmi_vsdb_header_offset(bytes(ba)) is None

    def test_pos_overshoot_dtd_offset_exits_loop(self):
        # Test where pos can overshoot dtd_offset due to a long inner block:
        # dtd_offset=10, with a header at offset 4 with length=10 → next pos
        # = 5+10 = 15, which is > dtd_offset.  Original `pos < dtd_offset`
        # exits; the HDMI VSDB further along must NOT be found.
        ba = bytearray(BLOCK_SIZE)
        ba[0] = 0x02
        ba[1] = 0x03
        ba[2] = 10  # dtd_offset
        ba[3] = 0x00
        # First "block" at offset 4: tag=AUDIO, length=10 → payload_end=15
        ba[4] = _db_header(TAG_AUDIO, 10)
        # Place HDMI VSDB starting at offset 15 (past dtd_offset)
        ba[15] = _db_header(TAG_VSDB, 5)
        ba[16] = 0x03
        ba[17] = 0x0C
        ba[18] = 0x00
        ba[127] = compute_checksum(bytes(ba))
        # Original: exits after first iteration (pos=15 > dtd_offset=10).
        # Mutated `is not`: 15 is not 10 → True → continues, finds VSDB at 15.
        with pytest.raises(ValueError, match="crosses collection boundary"):
            find_hdmi_vsdb_header_offset(bytes(ba))


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/cta.py add_audio_format — L333 BitAnd→Mod (channels-1)
# ─────────────────────────────────────────────────────────────────────────────

class TestAddAudioFormatChannelsBitAnd:
    """Pin `(channels-1) & 0x07` exactly (kills BitAnd→Mod at L333)."""

    @pytest.fixture
    def lg(self, lg_g4):
        # Drain audio descriptors down to 1 SAD so further adds have room.
        result = lg_g4
        for _ in range(len(lg_g4.cta.audio_data_block) - 1):
            result = remove_audio_format(result, 0)
        return result

    def _new_sad_byte0(self, edid_before, edid_after):
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        cta_before = edid_before.cta.raw
        cta_after = edid_after.cta.raw
        loc_before = find_cta_data_block(cta_before, TAG_AUDIO)
        if loc_before is None:
            # Newly-added ADB starts at offset 4
            loc_after = find_cta_data_block(cta_after, TAG_AUDIO)
            assert loc_after is not None
            return cta_after[loc_after[1]]
        h_off, p_off = loc_before
        old_len = cta_before[h_off] & 0x1F
        return cta_after[p_off + old_len]

    def test_channels_8_byte0_low3_is_7(self, lg):
        # channels=8 → channels-1=7; 7 & 0x07 == 7; 7 % 0x07 == 0.
        result = add_audio_format(
            lg, format_code=1, channels=8, sample_rates_khz=[48], bit_depths=[16],
        )
        sad0 = self._new_sad_byte0(lg, result)
        # & 0x07 = 7 (original); % 0x07 = 0 (mutated)
        assert sad0 & 0x07 == 7

    def test_channels_7_byte0_low3_is_6(self, lg):
        # channels=7 → 6; 6 & 7 == 6; 6 % 7 == 6 (same).  We still pin the
        # canonical value to detect off-by-one mutations.
        result = add_audio_format(
            lg, format_code=1, channels=7, sample_rates_khz=[48], bit_depths=[16],
        )
        sad0 = self._new_sad_byte0(lg, result)
        assert sad0 & 0x07 == 6

    def test_channels_1_byte0_low3_is_0(self, lg):
        # channels=1 → 0; 0 & 7 == 0; 0 % 7 == 0 (same value but pins
        # against AND→OR / AND→shift mutations).
        result = add_audio_format(
            lg, format_code=1, channels=1, sample_rates_khz=[48], bit_depths=[16],
        )
        sad0 = self._new_sad_byte0(lg, result)
        assert sad0 & 0x07 == 0


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/cta.py add_audio_format — L391 (length+3) & 0x1F vs %
# ─────────────────────────────────────────────────────────────────────────────

class TestAddAudioFormatHeaderLengthBoundary:
    """CTA-861-I §7.5.2 caps each ADB at 10 complete SADs (30 bytes)."""

    def _build_cta_with_adb(self, sads: bytes) -> bytes:
        """Build a 128-byte CTA block whose only data block is an ADB
        of length len(sads) bytes (raw)."""
        adb_len = len(sads)
        assert 0 < adb_len <= 31
        header = bytes([_db_header(TAG_AUDIO, adb_len)])
        return _make_cta_block(data_blocks=header + sads)

    def _build_edid_with_cta(self, cta: bytes):
        # Stitch a base + cta into a parseable 256-byte EDID.
        base = _make_base_block()
        raw = base + cta
        return parse_edid(raw)

    @pytest.mark.parametrize("length", [28, 29, 31])
    def test_misaligned_header_length_rejected(self, length):
        sads = (b"\x09\x7f\x07" * 9).ljust(length, b"\0")
        edid = self._build_edid_with_cta(self._build_cta_with_adb(sads))
        assert edid.cta.raw[4] == 0x20 | length
        with pytest.raises(ValueError, match="three-byte"):
            add_audio_format(edid, 1, 2, [48], bit_depths=[16])

    def test_header_length_30_and_31_exact_pin(self):
        data = b"\x09\x7f\x07" * 9
        doc = self._build_edid_with_cta(self._build_cta_with_adb(data))
        full = add_audio_format(doc, 1, 2, [48], bit_depths=[16])
        assert full.cta.raw[4:35] == b"\x3e" + data + b"\x09\x04\x01"
        another = add_audio_format(full, 1, 2, [48], bit_depths=[16])
        assert another.cta.raw[4:35] == full.cta.raw[4:35]
        assert another.cta.raw[35:39] == b"\x23\x09\x04\x01"
        # 31 is legal for video, whose descriptors are single bytes.
        video = self._build_edid_with_cta(_make_cta_block(data_blocks=b"\x5e" + bytes(range(1, 31))))
        added = add_video_mode(video, 31)
        assert added.cta.raw[4:36] == b"\x5f" + bytes(range(1, 32))


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/dtd.py _find_empty_base_slot — L159 Eq→GtE
# ─────────────────────────────────────────────────────────────────────────────

class TestFindEmptyBaseSlotEqualityPin:
    """Pin equality semantics of empty-slot detection (L159)."""

    def test_lg_g4_all_slots_occupied_raises_no_empty(self, lg_g4):
        # POST-S25-FIX: LG G4's slot 2 is Range Limits (0xFD) and
        # slot 3 is Monitor Name (0xFC), both non-DTD descriptors with
        # bytes 0-1 = 00 00 but byte 3 set. _find_empty_base_slot now
        # requires all 18 bytes zero, so it correctly returns None and
        # add_detailed_timing raises ValueError. Pre-fix the buggy
        # finder returned slot 2 and silently overwrote Range Limits
        # (and on subsequent adds the Monitor Name — the S25 GUI bug).
        before_count = _count_base_dtds(lg_g4.base.raw)
        before_slot2 = bytes(lg_g4.base.raw[90:90 + _DESC_SIZE])
        before_slot3 = bytes(lg_g4.base.raw[108:108 + _DESC_SIZE])
        before_monitor_name = lg_g4.base.monitor_name
        import pytest as _pytest
        with _pytest.raises(ValueError, match="No empty descriptor slot"):
            add_detailed_timing(
                lg_g4,
                pixel_clock_khz=148500,
                h_active=1920, h_blanking=280,
                h_front_porch=88, h_sync_width=44,
                v_active=1080, v_blanking=45,
                v_front_porch=4, v_sync_width=5,
                h_sync_positive=True, v_sync_positive=True,
                interlaced=False,
                target="base",
            )
        # Pin: input EDID unchanged by the failed call. Range Limits
        # and Monitor Name still in place; DTD count unchanged.
        assert bytes(lg_g4.base.raw[90:90 + _DESC_SIZE]) == before_slot2
        assert bytes(lg_g4.base.raw[108:108 + _DESC_SIZE]) == before_slot3
        assert lg_g4.base.monitor_name == before_monitor_name
        assert _count_base_dtds(lg_g4.base.raw) == before_count


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/dtd.py _remove_dtd_base — L379 Add→BitAnd, NotEq→GtE
# ─────────────────────────────────────────────────────────────────────────────

def _make_base_with_two_dtds(dtd0_bytes: bytes, dtd1_bytes: bytes) -> bytes:
    """Build a 128-byte base block carrying two DTDs at slots 0 and 1.

    Other slots are zero-filled.  Includes header, manufacturer/model bytes,
    EDID version, extension count = 0, valid checksum.
    """
    assert len(dtd0_bytes) == _DESC_SIZE
    assert len(dtd1_bytes) == _DESC_SIZE
    ba = bytearray(_make_base_block())
    ba[126] = 0  # no extensions
    ba[54:54 + _DESC_SIZE] = dtd0_bytes
    ba[72:72 + _DESC_SIZE] = dtd1_bytes
    # Slots 2 and 3 zeroed
    ba[90:90 + _DESC_SIZE] = b"\x00" * _DESC_SIZE
    ba[108:108 + _DESC_SIZE] = b"\x00" * _DESC_SIZE
    ba[127] = compute_checksum(bytes(ba))
    return bytes(ba)


class TestRemoveDtdBaseOffPlusOneActuallyAddsOne:
    """Pin `base_raw[off + 1]` (not `off & 1`) at L379."""

    def test_dtd_with_pixel_clock_lo_zero_still_counted(self):
        """DTD whose pixel_clock_lo == 0 (multiple of 2560 kHz) is recognized.

        Mutated `off & 1` reads base_raw[0] every iteration (since off is
        always even).  base_raw[0] = 0x00 (EDID header), so the OR collapses
        to `base_raw[off] != 0` alone.  For a DTD with pixel_clock_lo == 0
        (e.g. pixel_clock == 2560 kHz → pc_val 256 → lo 0, hi 1), the
        mutated form fails to count it → _remove_dtd_base raises out-of-range.
        """
        # DTD encoded with pixel_clock=2560 kHz (pc_val=256, lo=0, hi=1)
        dtd_hi = _encode_dtd(
            pixel_clock_khz=2560,
            h_active=640, h_blanking=160,
            h_front_porch=8, h_sync_width=64,
            v_active=480, v_blanking=20,
            v_front_porch=2, v_sync_width=3,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd_hi[0] == 0  # pixel_clock_lo == 0 (key precondition)
        assert dtd_hi[1] == 1
        # Slot 0: an ordinary DTD with non-zero pixel_clock_lo
        dtd_lo = _encode_dtd(
            pixel_clock_khz=148500,  # pc_val=14850=0x3A02 → lo=0x02
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        raw = _make_base_with_two_dtds(dtd_lo, dtd_hi)
        edid = parse_edid(raw)
        # _count_base_dtds (unmutated) sees 2 DTDs.
        assert _count_base_dtds(raw) == 2
        # Remove the second DTD (index 1).
        result = _remove_dtd_base_fn(edid, 1)
        # Pin: slot 1 is now all zeros (DTD removed).
        assert result.base.raw[72:72 + _DESC_SIZE] == b"\0\0\0\x10" + bytes(14)
        # Pin: slot 0 untouched.
        assert result.base.raw[54:54 + _DESC_SIZE] == dtd_lo


class TestRemoveDtdBaseNotEqualGuardsEmptySlots:
    """Pin `!= 0` (strict) at L379 — kills NotEq→GtE."""

    def test_remove_targets_slot_2_when_dtd_skips_slot_1(self):
        """DTDs at slots 0 and 2 with empty slot 1.

        Original `!= 0`: skips slot 1 (it's empty 0,0); index=1 maps to slot 2.
        Mutated `>= 0`: every byte is >= 0 → all slots count as DTDs →
        index=1 maps to slot 1 (the EMPTY slot, wrong).  We pin that slot 2
        was the target by checking slot 2 became zero and slot 0 unchanged.
        """
        dtd0 = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        dtd2 = _encode_dtd(
            pixel_clock_khz=74250,
            h_active=1280, h_blanking=370,
            h_front_porch=110, h_sync_width=40,
            v_active=720, v_blanking=30,
            v_front_porch=5, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        # Build base with DTD at slot 0 and slot 2 (skip slot 1)
        ba = bytearray(_make_base_block())
        ba[126] = 0
        ba[54:54 + _DESC_SIZE] = dtd0
        ba[72:72 + _DESC_SIZE] = b"\x00" * _DESC_SIZE  # empty
        ba[90:90 + _DESC_SIZE] = dtd2
        ba[108:108 + _DESC_SIZE] = b"\x00" * _DESC_SIZE
        ba[127] = compute_checksum(bytes(ba))
        raw = bytes(ba)
        edid = parse_edid(raw)
        # _count_base_dtds (unmutated) sees 2 DTDs.
        assert _count_base_dtds(raw) == 2
        result = _remove_dtd_base_fn(edid, 1)
        # Pin: slot 2 is now zero (removed second DTD).
        assert result.base.raw[90:90 + _DESC_SIZE] == b"\0\0\0\x10" + bytes(14)
        # Pin: slot 0 untouched (original DTD intact).
        assert result.base.raw[54:54 + _DESC_SIZE] == dtd0
        # Pin: slot 1 still zero (was already zero — confirms it wasn't
        # replaced by a "removed" zero block).
        assert result.base.raw[72:72 + _DESC_SIZE] == b"\0\0\0\x10" + bytes(14)


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/dtd.py add_detailed_timing — L295 target == "cta" Eq→Is
# ─────────────────────────────────────────────────────────────────────────────

class TestAddDetailedTimingTargetEquality:
    """Pin equality (==) over identity (is) for target string at L295."""

    def _cta_with_room(self, edid):
        """Lower dtd_offset to leave room for a new DTD in CTA."""
        from edid_wizard.modifier._common import (
            find_cta_block_index,
            rebuild_cta_edid,
        )
        cta_idx = find_cta_block_index(edid)
        cta = bytearray(edid.cta.raw)
        cta[2] = 89  # Last complete record before the old boundary at 90.
        for i in range(89, 127):
            cta[i] = 0
        cta[127] = compute_checksum(bytes(cta))
        return rebuild_cta_edid(edid, cta_idx, bytes(cta))

    def test_target_cta_value_equality_not_identity(self, lg_g4):
        # Construct a non-interned "cta" string via join; `==` returns True,
        # but `is` returns False for non-interned strings.  Original must
        # dispatch to _add_dtd_cta; mutated would skip both branches and
        # raise "Invalid target".
        edid = self._cta_with_room(lg_g4)
        non_interned_target = "".join(["c", "t", "a"])
        # Confirm interning state matches our expectation in this interpreter
        # (Python could intern; if it does, this test still passes meaningfully
        # under the original code).
        before_dtd_offset = edid.cta.raw[2]
        # Sanity: cta block has room
        result = add_detailed_timing(
            edid,
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True,
            interlaced=False,
            target=non_interned_target,
        )
        # Pin: the DTD was inserted into the CTA block (not the base block).
        # First DTD lands at dtd_offset; pixel clock LE = 0x02, 0x3A.
        assert result.cta.raw[before_dtd_offset] == 0x02
        assert result.cta.raw[before_dtd_offset + 1] == 0x3A


# ─────────────────────────────────────────────────────────────────────────────
# KILL5.C / modifier/dtd.py set_detailed_timing — L208 NumberReplacer (0→1)
# ─────────────────────────────────────────────────────────────────────────────

class TestSetDetailedTimingFirstByteZeroPin:
    """Pin `base_raw[off] != 0` (NOT `!= 1`) at L208."""

    def test_dtd_with_pixel_clock_lo_one_still_recognized(self):
        """DTD whose pixel_clock_lo == 1 must be recognized as a DTD.

        Original: `base_raw[off] != 0` → 1 != 0 → True → counted.
        Mutated:  `base_raw[off] != 1` → 1 != 1 → False; if pixel_clock_hi
        is also 0 the entire OR is False → DTD skipped → wrong slot mapped
        for the requested index.
        """
        # DTD with pc_val=1 → pixel_clock=10 kHz, lo=1, hi=0
        dtd0_lo_one = _encode_dtd(
            pixel_clock_khz=10,
            h_active=640, h_blanking=160,
            h_front_porch=8, h_sync_width=64,
            v_active=480, v_blanking=20,
            v_front_porch=2, v_sync_width=3,
            h_sync_positive=False, v_sync_positive=False, interlaced=False,
        )
        assert dtd0_lo_one[0] == 1  # pixel_clock_lo == 1 (key precondition)
        assert dtd0_lo_one[1] == 0  # pixel_clock_hi == 0
        dtd1 = _encode_dtd(
            pixel_clock_khz=148500,
            h_active=1920, h_blanking=280,
            h_front_porch=88, h_sync_width=44,
            v_active=1080, v_blanking=45,
            v_front_porch=4, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
        )
        raw = _make_base_with_two_dtds(dtd0_lo_one, dtd1)
        edid = parse_edid(raw)
        # Replace DTD index 0 with a 720p timing.  Original: slot 0 (the
        # lo=1 DTD) is replaced.  Mutated: slot 0 is skipped, index 0 maps
        # to slot 1 → wrong slot rewritten.
        result = set_detailed_timing(
            edid, 0,
            pixel_clock_khz=74250,  # pc_val=7425=0x1D01 → lo=0x01, hi=0x1D
            h_active=1280, h_blanking=370,
            h_front_porch=110, h_sync_width=40,
            v_active=720, v_blanking=30,
            v_front_porch=5, v_sync_width=5,
            h_sync_positive=True, v_sync_positive=True, interlaced=False,
            h_image_size_mm=0, v_image_size_mm=0,
        )
        # Pin: slot 0 now has the 720p DTD (pixel_clock high byte 0x1D).
        assert result.base.raw[54] == 0x01
        assert result.base.raw[55] == 0x1D
        # Pin: slot 1 retains the 1080p DTD untouched.
        assert result.base.raw[72:72 + _DESC_SIZE] == dtd1


# ═══════════════════════════════════════════════════════════════════════════════
# KILL6.B: Final pass on modifier/* post-KILL5 survivors
# ═══════════════════════════════════════════════════════════════════════════════
#
# After KILL5.C/D, 24 modifier/* survivors remained.  Per-survivor analysis:
#
# ── ACTIONABLE (tests below) ────────────────────────────────────────────────
#
#   modifier/cta.py L333 col 25-26  `(format_code & 0x0F) << 3`  BitAnd→Mod
#     format_code is validated 1..15.  For 1..14: x & 0x0F == x and x % 0x0F == x
#     (same).  For format_code == 15: 15 & 0x0F == 15 but 15 % 0x0F == 0 →
#     SAD byte 0 differs by 0x78.  See TestAddAudioFormatFormatCode15Pin.
#
#   modifier/base.py L148 col 46-48  `ba[offset + 3] == 0xFD`  Eq→LtE
#     Original matches only descriptors whose type byte is exactly 0xFD.
#     Mutated `<= 0xFD` matches any non-DTD descriptor with type ≤ 0xFD
#     (e.g. 0xFC display name).  Killed by a base block where slot 0 is a
#     display-name descriptor (type 0xFC) preceding the actual 0xFD slot.
#     See TestSetDisplayRangeLimitsFcBeforeFd.
#
# ── EQUIVALENT (no test added — rigorously proven inert) ────────────────────
#
#   A. PEP 604 type-annotation operator mutations under
#      `from __future__ import annotations`
#
#      All six modifier/*.py source files contain `from __future__ import
#      annotations` at the top, so EVERY annotation (parameter, return,
#      variable) is stored as a STRING in __annotations__ and never
#      evaluated at module-import or call-time unless code explicitly calls
#      typing.get_type_hints().  Mutating the `|` in any `T | None = None`
#      annotation only changes the source string; the AST `BinOp` lives
#      inside an annotation context and is never executed.  Confirmed inert:
#
#        modifier/_common.py L155:43-44  ext_tag: int | None = None    BitOr→Add
#        modifier/base.py    L280:19-20  green_x: float | None = None  BitOr→LShift
#        modifier/base.py    L333:25-26  screen_width_cm: int|None     BitOr→Add
#        modifier/base.py    L338:26-27  dpms_active_off: bool|None    BitOr→Div
#        modifier/cta.py     L117:18-19  eotf_pq: bool | None = None   BitOr→FloorDiv
#        modifier/cta.py     L118:19-20  eotf_hlg: bool | None = None  BitOr→RShift
#        modifier/cta.py     L147:21-22  bt2020_rgb: bool|None = None  BitOr→Pow
#        modifier/cta.py     L149:17-18  dci_p3: bool | None = None    BitOr→RShift
#        modifier/cta.py     L184:13-14  bc: bool | None = None        BitOr→LShift
#        modifier/displayid.py L98:22-23  manufacturer: str|None       BitOr→RShift
#        modifier/displayid.py L178:17-18 v_blank: int | None = None   BitOr→Mod
#        modifier/hdmi.py    L337:19-20  dc_30bit: bool|None = None    BitOr→Div
#        modifier/hdmi.py    L337:19-20  dc_30bit: bool|None = None    BitOr→Mod
#        modifier/hdmi.py    L386:16-17  photo: bool | None = None     BitOr→Pow
#        modifier/hdmi.py    L415:29-30  interlaced_audio_ms: int|None BitOr→Mul
#
#      Existence proof: `python -c "import edid_wizard.modifier.cta"` works
#      regardless of how the annotation BinOp would evaluate at runtime,
#      because `from __future__ import annotations` is in PEP 563 mode.
#
#   B. Disjoint-bitmask BitOr→BitXor / BitOr→Add equivalences
#
#      modifier/cta.py L391 col 49-50
#        `(header_byte & 0xE0) | ((length + 3) & 0x1F)`        BitOr→BitXor
#        `(header_byte & 0xE0)` covers bits 7:5 only.
#        `((length + 3) & 0x1F)` covers bits 4:0 only.
#        Bit positions are pairwise disjoint → a OR b == a XOR b for all
#        operand values.  Mutmut already flagged this as a survivor — the
#        equivalence is mathematical, not test-coverage-related.
#
#      modifier/base.py L258 col 36-37
#        `(aspect_code << 6) | (refresh_rate - 60)`             BitOr→BitXor
#        aspect_code ∈ {0,1,2,3} → (<< 6) ∈ {0x00,0x40,0x80,0xC0} (bits 7:6).
#        refresh_rate ∈ [60..123] → (refresh_rate - 60) ∈ [0..63] (bits 5:0).
#        Disjoint bit fields → OR ≡ XOR for ALL valid (aspect, refresh) pairs.
#
#      modifier/displayid.py L31 col 26-27
#        `(c1 << 10) | (c2 << 5) | c3`                          BitOr→Add
#        Manufacturer chars validated isupper()+isalpha() so c{1,2,3} ∈ [1..26]
#        (5-bit values).  c1 << 10 ⊆ bits 14:10; c2 << 5 ⊆ bits 9:5; c3 ⊆
#        bits 4:0.  Three disjoint 5-bit windows → OR == Add (no carry can
#        propagate across the gaps).  Furthermore the col 26-27 mutation
#        targets the FIRST `|`, and bits 14:10 vs bits 9:5 are disjoint so
#        a OR b == a + b regardless of c3.
#
#      modifier/dtd.py L88 col 8-9
#        `(((v_front_porch >> 4) & 0x03) << 2)`                 BitOr→BitXor
#        Byte 11 packs four 2-bit fields: bits 7:6 (h_fp[9:8]),
#        bits 5:4 (h_sync[9:8]), bits 3:2 (v_fp[5:4]), bits 1:0 (v_sync[5:4]).
#        Each operand is masked & 0x03 then shifted to a distinct 2-bit
#        window → pairwise-disjoint → OR ≡ XOR.
#
#   C. Control-flow invariants
#
#      modifier/_common.py L133 col 35-36
#        `while pos < dtd_offset and pos < BLOCK_SIZE:`         Lt→IsNot
#        Target is the SECOND `<` (pos < BLOCK_SIZE).  Loop body
#        unconditionally executes `if payload_end > BLOCK_SIZE: break`
#        before assigning `pos = payload_end`, so `pos` can never exceed
#        BLOCK_SIZE (it reaches at most BLOCK_SIZE itself when payload_end
#        == 128 exactly).  For pos == 128: original False, mutated `128 is
#        not 128` → False (CPython interns small int 128, but identity also
#        holds because BLOCK_SIZE is a module-level constant referencing the
#        same int object).  For pos < 128: both True.  pos > 128 is
#        unreachable.  Therefore the two operators are observationally
#        identical on every reachable input.
#
#      modifier/dtd.py L205 col 17-18
#        `slot_index = -1`                                       USub→UAdd
#        The preceding `if not (0 <= index < num_dtds): raise` ensures
#        `dtd_count == index` is reached on some slot, unconditionally
#        reassigning slot_index.  The initial value is never observed
#        outside the loop; sign is irrelevant.  (Already noted KILL5.C.)
#
#      modifier/dtd.py L209 col 25-27
#        `if dtd_count == index:`                                Eq→GtE
#        dtd_count is a monotonically-increasing counter starting at 0;
#        index is bounds-checked `0 <= index < num_dtds` above.  Because
#        dtd_count increments by 1 (never skips values) and the loop
#        `break`s on the first match, `>=` and `==` both fire at exactly
#        the same iteration: the first one where dtd_count reaches index.
#        For index=0: both fire at first DTD slot.  For index=k>0: both
#        fire on the (k+1)-th DTD slot since dtd_count crosses 0,1,...,k.
#        Equivalent for ALL valid (num_dtds, index) tuples.
#
# Net: 2 actionable tests + 22 rigorously documented equivalents = 24/24.


class TestAddAudioFormatFormatCode15Pin:
    """KILL6.B: Pin `format_code & 0x0F` for format_code=15 (cta.py L333)."""

    def test_format_code_15_byte0_high4_is_15(self, lg_g4):
        # Drain audio descriptors so we have room for one more.
        edid = lg_g4
        for _ in range(len(lg_g4.cta.audio_data_block) - 1):
            edid = remove_audio_format(edid, 0)

        # Snapshot existing ADB to find where the new SAD will be written.
        from edid_wizard.modifier._common import TAG_AUDIO, find_cta_data_block
        cta_before = edid.cta.raw
        loc_before = find_cta_data_block(cta_before, TAG_AUDIO)
        assert loc_before is not None
        h_off_before, p_off_before = loc_before
        old_len = cta_before[h_off_before] & 0x1F

        # format_code=15 is the upper boundary.  Original: 15 & 0x0F == 15.
        # Mutated: 15 % 0x0F == 0.  SAD byte 0 differs by exactly 15 << 3 = 0x78.
        result = add_audio_format(
            edid, format_code=15, channels=2, sample_rates_khz=[48], format_code_extension=7,
        )
        new_sad0 = result.cta.raw[p_off_before + old_len]
        # Original byte0 = (15 << 3) | (2-1) = 0x78 | 0x01 = 0x79
        # Mutated  byte0 = ( 0 << 3) | (2-1) = 0x00 | 0x01 = 0x01
        assert new_sad0 == 0x79
        # Explicit high-nibble pin so the test cannot be satisfied by the
        # low 3 bits alone.
        assert (new_sad0 >> 3) & 0x0F == 15


class TestSetDisplayRangeLimitsFcBeforeFd:
    """KILL6.B: Pin exact == 0xFD descriptor-type match (base.py L148).

    Construct a base block where slot 0 is a Display-Name descriptor
    (type byte 0xFC) and slot 1 is the Display-Range-Limits descriptor
    (type byte 0xFD).  Mutation `ba[offset + 3] <= 0xFD` matches at slot 0
    (because 0xFC <= 0xFD), causing the writer to clobber slot 0's bytes
    instead of slot 1.  Original `==` correctly skips slot 0.
    """

    def _make_base_with_fc_then_fd(self) -> bytes:
        ba = bytearray(_make_base_block())
        ba[126] = 0  # no extensions
        # Slot 0: Display Name descriptor (type 0xFC)
        #   bytes [54..71]: 00 00 00 FC 00 <13 bytes name padded with 0x20 / 0x0A>
        slot0 = bytearray(_DESC_SIZE)
        slot0[3] = 0xFC
        slot0[5] = ord('N')
        slot0[6] = 0x0A  # terminator
        for i in range(7, 18):
            slot0[i] = 0x20
        ba[54:54 + _DESC_SIZE] = bytes(slot0)
        # Slot 1: Display Range Limits descriptor (type 0xFD)
        #   bytes [72..89]: 00 00 00 FD <14 bytes data>
        slot1 = bytearray(_DESC_SIZE)
        slot1[3] = 0xFD
        slot1[4] = 0x00       # range limit offsets
        slot1[5] = 50         # min_v_rate_hz (current value)
        slot1[6] = 75         # max_v_rate_hz
        slot1[7] = 30         # min_h_rate_khz
        slot1[8] = 80         # max_h_rate_khz
        slot1[9] = 30         # max_pixel_clock_mhz / 10
        slot1[10] = 0x01      # CVT not supported sentinel
        for i in range(11, 18):
            slot1[i] = 0x20
        ba[72:72 + _DESC_SIZE] = bytes(slot1)
        # Slots 2 and 3 zeroed (already)
        ba[127] = compute_checksum(bytes(ba))
        return bytes(ba)

    def test_min_v_rate_writes_to_slot1_not_slot0(self):
        raw = self._make_base_with_fc_then_fd()
        edid = parse_edid(raw)
        before_slot0 = bytes(edid.base.raw[54:54 + _DESC_SIZE])

        result = set_display_range_limits(edid, min_v_rate_hz=42)

        # Original code: writes byte 72+5 = 77 with value 42.
        # Mutated `<=`: matches at slot 0 → writes byte 54+5 = 59 with 42,
        # corrupting the FC descriptor's name area.
        assert result.base.raw[72 + 5] == 42
        # Slot 0 (FC descriptor) MUST be untouched — pin every byte.
        assert bytes(result.base.raw[54:54 + _DESC_SIZE]) == before_slot0

    def test_max_v_rate_writes_to_slot1_not_slot0(self):
        raw = self._make_base_with_fc_then_fd()
        edid = parse_edid(raw)
        before_slot0 = bytes(edid.base.raw[54:54 + _DESC_SIZE])

        result = set_display_range_limits(edid, max_v_rate_hz=144)

        # Original: byte 72+6 = 78 ← 144.
        # Mutated:  byte 54+6 = 60 ← 144 (corrupts FC name area).
        assert result.base.raw[72 + 6] == 144
        assert bytes(result.base.raw[54:54 + _DESC_SIZE]) == before_slot0
