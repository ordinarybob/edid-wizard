"""Tests for HDMI VSDB and HF-VSDB modifier functions."""

from __future__ import annotations

import pytest

from edid_wizard.modifier.hdmi import (
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_latency,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
)

# ---------------------------------------------------------------------------
# HF-VSDB extension tests
# ---------------------------------------------------------------------------


class TestSetFapa:
    def test_enable_fapa(self, lg_g4):
        result = set_fapa(lg_g4, True)
        assert result.cta.hf_vsdb.fapa is True

    def test_disable_fapa(self, lg_g4):
        result = set_fapa(lg_g4, False)
        assert result.cta.hf_vsdb.fapa is False

    def test_round_trip_enable_disable(self, lg_g4):
        enabled = set_fapa(lg_g4, True)
        disabled = set_fapa(enabled, False)
        assert disabled.cta.hf_vsdb.fapa is False

    def test_preserves_allm(self, lg_g4):
        """Toggling FAPA should not affect ALLM (same byte, different bit)."""
        original_allm = lg_g4.cta.hf_vsdb.allm
        result = set_fapa(lg_g4, not lg_g4.cta.hf_vsdb.fapa)
        assert result.cta.hf_vsdb.allm == original_allm

    def test_no_cta_raises(self):
        from edid_wizard.parser import parse_edid

        # Minimal 128-byte base-only EDID (no CTA block)
        raw = bytearray(128)
        raw[0:8] = b"\x00\xFF\xFF\xFF\xFF\xFF\xFF\x00"
        raw[18] = 0x01  # EDID version 1
        raw[19] = 0x04  # revision 4
        raw[126] = 0  # 0 extensions
        from edid_wizard.parser._common import compute_checksum

        raw[127] = compute_checksum(bytes(raw))
        edid = parse_edid(bytes(raw))
        with pytest.raises(ValueError, match="No CTA"):
            set_fapa(edid, True)


class TestSetDscMaxSlices:
    def test_set_slices(self, lg_g4):
        result = set_dsc_max_slices(lg_g4, 5)
        assert result.cta.hf_vsdb.dsc_max_slices == 5

    def test_set_slices_zero(self, lg_g4):
        result = set_dsc_max_slices(lg_g4, 0)
        assert result.cta.hf_vsdb.dsc_max_slices == 0

    def test_set_slices_max(self, lg_g4):
        result = set_dsc_max_slices(lg_g4, 7)
        assert result.cta.hf_vsdb.dsc_max_slices == 7

    def test_slices_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-7"):
            set_dsc_max_slices(lg_g4, 8)

    def test_slices_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-7"):
            set_dsc_max_slices(lg_g4, -1)

    def test_preserves_dsc_frl_rate(self, lg_g4):
        """Changing slices (byte 11 low nibble) should preserve FRL rate (high nibble)."""
        original_frl = lg_g4.cta.hf_vsdb.dsc_frl_rate
        result = set_dsc_max_slices(lg_g4, 7)
        assert result.cta.hf_vsdb.dsc_frl_rate == original_frl


class TestSetDscMaxChunkBytes:
    def test_set_chunk_bytes(self, lg_g4):
        result = set_dsc_max_chunk_bytes(lg_g4, 32)
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 32

    def test_set_chunk_bytes_zero(self, lg_g4):
        result = set_dsc_max_chunk_bytes(lg_g4, 0)
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 0

    def test_set_chunk_bytes_max(self, lg_g4):
        result = set_dsc_max_chunk_bytes(lg_g4, 63)
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 63

    def test_chunk_bytes_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-63"):
            set_dsc_max_chunk_bytes(lg_g4, 64)

    def test_chunk_bytes_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-63"):
            set_dsc_max_chunk_bytes(lg_g4, -1)


class TestSetDscFrlRate:
    def test_set_rate(self, lg_g4):
        result = set_dsc_frl_rate(lg_g4, 3)
        assert result.cta.hf_vsdb.dsc_frl_rate == 3

    def test_set_rate_zero(self, lg_g4):
        result = set_dsc_frl_rate(lg_g4, 0)
        assert result.cta.hf_vsdb.dsc_frl_rate == 0

    def test_set_rate_six(self, lg_g4):
        result = set_dsc_frl_rate(lg_g4, 6)
        assert result.cta.hf_vsdb.dsc_frl_rate == 6

    def test_rate_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-6"):
            set_dsc_frl_rate(lg_g4, 7)

    def test_rate_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-6"):
            set_dsc_frl_rate(lg_g4, -1)

    def test_preserves_dsc_max_slices(self, lg_g4):
        """Changing FRL rate (byte 11 high nibble) should preserve slices (low nibble)."""
        original_slices = lg_g4.cta.hf_vsdb.dsc_max_slices
        result = set_dsc_frl_rate(lg_g4, 2)
        assert result.cta.hf_vsdb.dsc_max_slices == original_slices


# ---------------------------------------------------------------------------
# HDMI VSDB (1.4) modifier tests
# ---------------------------------------------------------------------------


class TestSetHdmiPhysicalAddress:
    def test_set_address(self, lg_g4):
        result = set_hdmi_physical_address(lg_g4, "1.2.3.4")
        assert result.cta.hdmi_vsdb.source_physical_address == "1.2.3.4"

    def test_set_address_zeros(self, lg_g4):
        result = set_hdmi_physical_address(lg_g4, "0.0.0.0")
        assert result.cta.hdmi_vsdb.source_physical_address == "0.0.0.0"

    def test_set_address_max(self, lg_g4):
        result = set_hdmi_physical_address(lg_g4, "15.15.15.15")
        assert result.cta.hdmi_vsdb.source_physical_address == "15.15.15.15"

    def test_set_address_round_trip(self, lg_g4):
        result = set_hdmi_physical_address(lg_g4, "2.0.0.0")
        result2 = set_hdmi_physical_address(result, "1.0.0.0")
        assert result2.cta.hdmi_vsdb.source_physical_address == "1.0.0.0"

    def test_invalid_format_too_few(self, lg_g4):
        with pytest.raises(ValueError, match="X.Y.Z.W"):
            set_hdmi_physical_address(lg_g4, "1.2.3")

    def test_invalid_format_too_many(self, lg_g4):
        with pytest.raises(ValueError, match="X.Y.Z.W"):
            set_hdmi_physical_address(lg_g4, "1.2.3.4.5")

    def test_invalid_format_non_numeric(self, lg_g4):
        with pytest.raises(ValueError, match="integers"):
            set_hdmi_physical_address(lg_g4, "a.b.c.d")

    def test_component_out_of_range(self, lg_g4):
        with pytest.raises(ValueError, match="0-15"):
            set_hdmi_physical_address(lg_g4, "16.0.0.0")

    def test_component_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-15"):
            set_hdmi_physical_address(lg_g4, "-1.0.0.0")


class TestSetHdmiDeepColor:
    def test_enable_dc_30(self, lg_g4):
        result = set_hdmi_deep_color(lg_g4, dc_30bit=True)
        assert result.cta.hdmi_vsdb.dc_30bit is True

    def test_disable_dc_30(self, lg_g4):
        result = set_hdmi_deep_color(lg_g4, dc_30bit=False)
        assert result.cta.hdmi_vsdb.dc_30bit is False

    def test_enable_dc_48(self, lg_g4):
        result = set_hdmi_deep_color(lg_g4, dc_48bit=True)
        assert result.cta.hdmi_vsdb.dc_48bit is True

    def test_toggle_y444_preserves_others(self, lg_g4):
        """Toggling dc_y444 should preserve dc_30, dc_36, dc_48."""
        original_30 = lg_g4.cta.hdmi_vsdb.dc_30bit
        original_36 = lg_g4.cta.hdmi_vsdb.dc_36bit
        original_48 = lg_g4.cta.hdmi_vsdb.dc_48bit
        result = set_hdmi_deep_color(lg_g4, dc_y444=False)
        assert result.cta.hdmi_vsdb.dc_y444 is False
        assert result.cta.hdmi_vsdb.dc_30bit == original_30
        assert result.cta.hdmi_vsdb.dc_36bit == original_36
        assert result.cta.hdmi_vsdb.dc_48bit == original_48

    def test_none_preserves_all(self, lg_g4):
        """Passing no flags should preserve all values."""
        result = set_hdmi_deep_color(lg_g4)
        assert result.cta.hdmi_vsdb.dc_30bit == lg_g4.cta.hdmi_vsdb.dc_30bit
        assert result.cta.hdmi_vsdb.dc_36bit == lg_g4.cta.hdmi_vsdb.dc_36bit
        assert result.cta.hdmi_vsdb.dc_48bit == lg_g4.cta.hdmi_vsdb.dc_48bit
        assert result.cta.hdmi_vsdb.dc_y444 == lg_g4.cta.hdmi_vsdb.dc_y444

    def test_set_multiple_flags(self, lg_g4):
        result = set_hdmi_deep_color(
            lg_g4, dc_30bit=True, dc_36bit=True, dc_48bit=True, dc_y444=True
        )
        assert result.cta.hdmi_vsdb.dc_30bit is True
        assert result.cta.hdmi_vsdb.dc_36bit is True
        assert result.cta.hdmi_vsdb.dc_48bit is True
        assert result.cta.hdmi_vsdb.dc_y444 is True


class TestSetHdmiTmdsClock:
    def test_set_clock(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 600)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 600

    def test_set_clock_zero(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 0)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 0

    def test_set_clock_max(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 1275)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 1275

    def test_not_multiple_of_5(self, lg_g4):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_hdmi_tmds_clock(lg_g4, 341)

    def test_out_of_range(self, lg_g4):
        with pytest.raises(ValueError, match="0-1275"):
            set_hdmi_tmds_clock(lg_g4, 1280)

    def test_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-1275"):
            set_hdmi_tmds_clock(lg_g4, -5)


class TestSetHdmiContentTypes:
    def test_enable_game(self, lg_g4):
        result = set_hdmi_content_types(lg_g4, game=True)
        assert result.cta.hdmi_vsdb.content_type_game is True

    def test_enable_all(self, lg_g4):
        result = set_hdmi_content_types(
            lg_g4, graphics=True, photo=True, cinema=True, game=True
        )
        assert result.cta.hdmi_vsdb.content_type_graphics is True
        assert result.cta.hdmi_vsdb.content_type_photo is True
        assert result.cta.hdmi_vsdb.content_type_cinema is True
        assert result.cta.hdmi_vsdb.content_type_game is True

    def test_disable_all(self, lg_g4):
        # First enable, then disable
        enabled = set_hdmi_content_types(
            lg_g4, graphics=True, photo=True, cinema=True, game=True
        )
        result = set_hdmi_content_types(
            enabled, graphics=False, photo=False, cinema=False, game=False
        )
        assert result.cta.hdmi_vsdb.content_type_graphics is False
        assert result.cta.hdmi_vsdb.content_type_photo is False
        assert result.cta.hdmi_vsdb.content_type_cinema is False
        assert result.cta.hdmi_vsdb.content_type_game is False

    def test_none_preserves(self, lg_g4):
        enabled = set_hdmi_content_types(lg_g4, game=True)
        result = set_hdmi_content_types(enabled)
        assert result.cta.hdmi_vsdb.content_type_game is True


class TestSetHdmiLatency:
    def test_set_progressive_latency(self, lg_g4):
        result = set_hdmi_latency(lg_g4, video_ms=40, audio_ms=60)
        assert result.cta.hdmi_vsdb.video_latency_ms == 40
        assert result.cta.hdmi_vsdb.audio_latency_ms == 60

    def test_set_interlaced_latency(self, lg_g4):
        result = set_hdmi_latency(
            lg_g4,
            interlaced_video_ms=80,
            interlaced_audio_ms=100,
        )
        assert result.cta.hdmi_vsdb.interlaced_video_latency_ms == 80
        assert result.cta.hdmi_vsdb.interlaced_audio_latency_ms == 100

    def test_set_all_latency(self, lg_g4):
        result = set_hdmi_latency(
            lg_g4,
            video_ms=20,
            audio_ms=40,
            interlaced_video_ms=60,
            interlaced_audio_ms=80,
        )
        assert result.cta.hdmi_vsdb.video_latency_ms == 20
        assert result.cta.hdmi_vsdb.audio_latency_ms == 40
        assert result.cta.hdmi_vsdb.interlaced_video_latency_ms == 60
        assert result.cta.hdmi_vsdb.interlaced_audio_latency_ms == 80

    def test_latency_zero(self, lg_g4):
        result = set_hdmi_latency(lg_g4, video_ms=0, audio_ms=0)
        assert result.cta.hdmi_vsdb.video_latency_ms == 0
        assert result.cta.hdmi_vsdb.audio_latency_ms == 0

    def test_latency_max(self, lg_g4):
        result = set_hdmi_latency(lg_g4, video_ms=500, audio_ms=500)
        assert result.cta.hdmi_vsdb.video_latency_ms == 500
        assert result.cta.hdmi_vsdb.audio_latency_ms == 500

    def test_latency_out_of_range(self, lg_g4):
        with pytest.raises(ValueError, match="0-500"):
            set_hdmi_latency(lg_g4, video_ms=502)

    def test_latency_not_multiple_of_2(self, lg_g4):
        with pytest.raises(ValueError, match="multiple of 2"):
            set_hdmi_latency(lg_g4, video_ms=41)

    def test_no_args_returns_unchanged(self, lg_g4):
        result = set_hdmi_latency(lg_g4)
        assert result.raw == lg_g4.raw
