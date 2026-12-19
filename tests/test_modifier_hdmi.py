"""Tests for HDMI VSDB and HF-VSDB modifier functions."""

from __future__ import annotations

import pytest

from edid_wizard.modifier._common import (
    BLOCK_SIZE,
    compute_checksum,
    find_cta_block_index,
    rebuild_cta_edid,
)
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
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_vrr_range,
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
        raw[0:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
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
        assert result.cta.hf_vsdb.dsc_max_slices_code == 5
        assert result.cta.hf_vsdb.dsc_max_slices == 8

    def test_set_slices_zero(self, lg_g4):
        result = set_dsc_max_slices(lg_g4, 0)
        assert result.cta.hf_vsdb.dsc_max_slices == 0

    def test_set_slices_max(self, lg_g4):
        result = set_dsc_max_slices(lg_g4, 7)
        assert result.cta.hf_vsdb.dsc_max_slices_code == 7
        assert result.cta.hf_vsdb.dsc_max_slices == 16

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
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 32 * 1024

    def test_set_chunk_bytes_zero(self, lg_g4):
        result = set_dsc_max_chunk_bytes(lg_g4, 0)
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 1024
        assert result.raw == set_dsc_max_chunk_bytes(lg_g4, 1).raw

    def test_set_chunk_bytes_max(self, lg_g4):
        result = set_dsc_max_chunk_bytes(lg_g4, 64)
        assert result.cta.hf_vsdb.dsc_max_chunk_bytes == 64 * 1024

    def test_chunk_bytes_too_high(self, lg_g4):
        with pytest.raises(ValueError, match="0-64"):
            set_dsc_max_chunk_bytes(lg_g4, 65)

    def test_chunk_bytes_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-64"):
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
        with pytest.raises(ValueError, match="0-9"):
            set_dsc_frl_rate(lg_g4, 10)

    def test_rate_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-9"):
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
            set_hdmi_physical_address(lg_g4, "z.b.c.d")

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
        result = set_hdmi_deep_color(lg_g4, dc_30bit=True, dc_36bit=True, dc_48bit=True, dc_y444=True)
        assert result.cta.hdmi_vsdb.dc_30bit is True
        assert result.cta.hdmi_vsdb.dc_36bit is True
        assert result.cta.hdmi_vsdb.dc_48bit is True
        assert result.cta.hdmi_vsdb.dc_y444 is True


class TestSetHdmiTmdsClock:
    def test_set_clock(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 300)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 300

    def test_set_clock_zero(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 0)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 0

    def test_set_clock_max(self, lg_g4):
        result = set_hdmi_tmds_clock(lg_g4, 340)
        assert result.cta.hdmi_vsdb.max_tmds_clock_mhz == 340

    def test_not_multiple_of_5(self, lg_g4):
        with pytest.raises(ValueError, match="multiple of 5"):
            set_hdmi_tmds_clock(lg_g4, 341)

    def test_out_of_range(self, lg_g4):
        with pytest.raises(ValueError, match="0-340"):
            set_hdmi_tmds_clock(lg_g4, 345)

    def test_negative(self, lg_g4):
        with pytest.raises(ValueError, match="0-340"):
            set_hdmi_tmds_clock(lg_g4, -5)


class TestSetHdmiContentTypes:
    def test_enable_game(self, lg_g4):
        result = set_hdmi_content_types(lg_g4, game=True)
        assert result.cta.hdmi_vsdb.content_type_game is True

    def test_enable_all(self, lg_g4):
        result = set_hdmi_content_types(lg_g4, graphics=True, photo=True, cinema=True, game=True)
        assert result.cta.hdmi_vsdb.content_type_graphics is True
        assert result.cta.hdmi_vsdb.content_type_photo is True
        assert result.cta.hdmi_vsdb.content_type_cinema is True
        assert result.cta.hdmi_vsdb.content_type_game is True

    def test_disable_all(self, lg_g4):
        # First enable, then disable
        enabled = set_hdmi_content_types(lg_g4, graphics=True, photo=True, cinema=True, game=True)
        result = set_hdmi_content_types(enabled, graphics=False, photo=False, cinema=False, game=False)
        assert result.cta.hdmi_vsdb.content_type_graphics is False
        assert result.cta.hdmi_vsdb.content_type_photo is False
        assert result.cta.hdmi_vsdb.content_type_cinema is False
        assert result.cta.hdmi_vsdb.content_type_game is False

    def test_none_preserves(self, lg_g4):
        enabled = set_hdmi_content_types(lg_g4, game=True)
        result = set_hdmi_content_types(enabled)
        assert result.cta.hdmi_vsdb.content_type_game is True


class TestSetHdmiLatency:
    @pytest.fixture
    def edid(self, lg_g4):
        from tests.hdmi_lab import room_for_latency

        return room_for_latency(lg_g4)

    def test_full_lg_has_space_for_only_one_more_byte(self, lg_g4):
        before = bytes(lg_g4.raw)
        with pytest.raises(ValueError, match="Not enough space"):
            set_hdmi_latency(lg_g4, video_ms=20, audio_ms=30)
        assert lg_g4.raw == before

    def test_set_progressive_latency(self, edid):
        result = set_hdmi_latency(edid, video_ms=40, audio_ms=60)
        assert result.cta.hdmi_vsdb.video_latency_ms == 40
        assert result.cta.hdmi_vsdb.audio_latency_ms == 60

    def test_set_interlaced_latency(self, edid):
        result = set_hdmi_latency(
            edid,
            interlaced_video_ms=80,
            interlaced_audio_ms=100,
        )
        assert result.cta.hdmi_vsdb.interlaced_video_latency_ms == 80
        assert result.cta.hdmi_vsdb.interlaced_audio_latency_ms == 100

    def test_set_all_latency(self, edid):
        result = set_hdmi_latency(
            edid,
            video_ms=20,
            audio_ms=40,
            interlaced_video_ms=60,
            interlaced_audio_ms=80,
        )
        assert result.cta.hdmi_vsdb.video_latency_ms == 20
        assert result.cta.hdmi_vsdb.audio_latency_ms == 40
        assert result.cta.hdmi_vsdb.interlaced_video_latency_ms == 60
        assert result.cta.hdmi_vsdb.interlaced_audio_latency_ms == 80

    def test_latency_zero(self, edid):
        result = set_hdmi_latency(edid, video_ms=0, audio_ms=0)
        assert result.cta.hdmi_vsdb.video_latency_ms == 0
        assert result.cta.hdmi_vsdb.audio_latency_ms == 0

    def test_latency_max(self, edid):
        result = set_hdmi_latency(edid, video_ms=500, audio_ms=500)
        assert result.cta.hdmi_vsdb.video_latency_ms == 500
        assert result.cta.hdmi_vsdb.audio_latency_ms == 500

    def test_latency_out_of_range(self, edid):
        with pytest.raises(ValueError, match="0-500"):
            set_hdmi_latency(edid, video_ms=502)

    def test_latency_not_multiple_of_2(self, edid):
        with pytest.raises(ValueError, match="multiple of 2"):
            set_hdmi_latency(edid, video_ms=41)

    def test_no_args_returns_unchanged(self, edid):
        result = set_hdmi_latency(edid)
        assert result.raw == edid.raw


# ---------------------------------------------------------------------------
# Documented EQUIVALENT mutants (post-S20) in edid_wizard/modifier/hdmi.py
# ---------------------------------------------------------------------------
#
# All 7 surviving mutants reported for modifier/hdmi.py target PEP 604
# `X | None` type annotations on keyword-only parameters. These unions are
# constructed once at function-definition time (yielding `types.UnionType`
# instances) and are never introspected by the modifier bodies, which
# branch purely on `is None`. Mutating the `|` operator in the annotation
# replaces the union-construction operator with a numeric/bitwise op, but
# since the annotation result is discarded by the runtime, the modifier's
# observable behavior is unchanged for every legal input.
#
# set_hdmi_content_types (2):
#   L386:16-17  `photo: bool | None = None`  BitOr -> Pow
#   L388:15-16  `game:  bool | None = None`  BitOr -> Div
#
# set_hdmi_deep_color (2):
#   L337:19-20  `dc_30bit: bool | None = None`  BitOr -> Div
#   L337:19-20  `dc_30bit: bool | None = None`  BitOr -> Mod
#
# set_hdmi_latency (3):
#   L414:29-30  `interlaced_video_ms: int | None = None`  BitOr -> Mod
#   L415:29-30  `interlaced_audio_ms: int | None = None`  BitOr -> Mul
#   L415:29-30  `interlaced_audio_ms: int | None = None`  BitOr -> Mod


# ---------------------------------------------------------------------------
# R-S25-NARROW-DISCRIMINATION Wave A.3-A.6 regression tests
# ---------------------------------------------------------------------------
#
# Historical bug shape (from .tmp/audit-narrow-discrimination.json, findings
# 1-4 in scope hdmi.py): four VSDB setters skipped `_require_payload_len`
# while their sibling setters (set_allm, set_dsc_1p2, set_fapa, ...) all
# enforce it. find_hf_vsdb_header_offset / find_hdmi_vsdb_header_offset
# accept any VSDB with `length >= 3` (just enough for the 3-byte OUI), so a
# malformed length-3 VSDB satisfied the finder while the mutator wrote
# payload bytes 3..9 — past the declared end of the VSDB and INTO the
# adjacent CTA data block. Checksum was recomputed, producing a
# fresh-checksum-valid EDID with silently corrupted neighbor block bytes.
#
# These tests pin the *literal* repro shape from the audit (short VSDB
# header + adjacent TAG_AUDIO data block) and assert that each of the four
# setters now raises ValueError("... too short ...") instead of silently
# corrupting the neighbor block.


# Audit-literal CTA byte offsets shared by all repros:
#   [0] = 0x02                  CTA-861 extension tag
#   [1] = 0x03                  revision
#   [2] = 30                    dtd_offset (past both data blocks, in
#                               padding zone — matches audit "e.g. 30")
#   [3] = 0x00                  flags
#   [4] = 0x63 (TAG_VSDB<<5|3)  short VSDB header (length=3, only OUI fits)
#   [5..7] = OUI                D8 5D C4 (HF-VSDB) or 03 0C 00 (HDMI VSDB)
#   [8] = 0x23 (TAG_AUDIO<<5|3) ADJACENT data block — bytes the buggy
#                               mutator would overshoot into
#   [9..11] = SAD bytes         arbitrary audio descriptor (0x09 0x7F 0x07)
#   [12..29] = 0x00             padding before dtd region
#   [30..126] = 0x00            empty dtd region
#   [127] = checksum

_ADJACENT_AUDIO_HEADER = 0x23
_ADJACENT_SAD = (0x09, 0x7F, 0x07)


def _build_short_vsdb_cta(oui: bytes) -> bytes:
    """
    Build a 128-byte CTA-861 block carrying a length-3 VSDB (header + OUI
    only) immediately followed by a TAG_AUDIO data block. This is the
    literal audit repro shape for the unbounded length_field bug class.
    """
    if len(oui) != 3:
        raise ValueError("OUI must be exactly 3 bytes")
    block = bytearray(BLOCK_SIZE)
    block[0] = 0x02  # CTA-861 extension tag
    block[1] = 0x03  # revision 3
    block[2] = 30  # dtd_offset (matches audit repro: past the two blocks)
    block[3] = 0x00  # flags
    # Short VSDB: tag=TAG_VSDB(3), length=3 -> header byte 0x63
    block[4] = (3 << 5) | 3
    block[5:8] = oui
    # Adjacent data block: TAG_AUDIO(1), length=3 -> header byte 0x23
    block[8] = _ADJACENT_AUDIO_HEADER
    block[9:12] = bytes(_ADJACENT_SAD)
    # Bytes 12..126 are zero padding; byte 127 holds the checksum.
    block[127] = compute_checksum(bytes(block))
    return bytes(block)


def _splice_cta(edid, new_cta: bytes):
    """Replace the parsed EDID's CTA block with new_cta and re-parse."""
    cta_block_index = find_cta_block_index(edid)
    if cta_block_index is None:
        return None
    return rebuild_cta_edid(edid, cta_block_index, new_cta)


# OUI constants (audit-literal, little-endian as stored in the block).
_OUI_HF_VSDB = bytes([0xD8, 0x5D, 0xC4])
_OUI_HDMI_VSDB = bytes([0x03, 0x0C, 0x00])


class TestHdmiVsdbLengthFieldUnboundedRegression:
    """
    Wave A.3-A.6: pin the historical 'length_field_unbounded' bug.

    Pre-fix, each of the four setters below would silently overshoot a
    malformed short VSDB's declared payload boundary and corrupt the
    adjacent TAG_AUDIO data block, then return a fresh-checksum-valid
    EDID. Post-fix, each setter raises ValueError before any write.
    """

    # --- HF-VSDB setters (audit findings 1, 2, 3) -----------------------

    def test_set_max_frl_rate_raises_on_short_hf_vsdb(self, lg_g4):
        """Audit finding 1: set_max_frl_rate writes payload byte 6 (needs
        len >= 7). Short HF-VSDB (length=3) would overshoot into the
        adjacent audio block's third SAD byte."""
        if lg_g4.cta is None:
            pytest.skip("lg_g4 fixture has no CTA block")
        short_cta = _build_short_vsdb_cta(_OUI_HF_VSDB)
        edid = _splice_cta(lg_g4, short_cta)
        assert edid is not None and edid.cta is not None
        # Parser rejects the short HF-VSDB payload but the raw-byte finder
        # still locates it (length=3 >= OUI fit).
        assert edid.cta.hf_vsdb is None

        snapshot = bytes(edid.raw)
        with pytest.raises(ValueError, match="too short"):
            set_max_frl_rate(edid, 5)
        # Adjacent audio data block bytes (header + SADs) must be
        # untouched on the input EDID — proving the raise happened before
        # any corruption.
        assert edid.raw == snapshot
        cta_start = find_cta_block_index(edid) * BLOCK_SIZE
        assert edid.raw[cta_start + 8] == _ADJACENT_AUDIO_HEADER
        assert tuple(edid.raw[cta_start + 9 : cta_start + 12]) == _ADJACENT_SAD

    def test_set_vrr_range_raises_on_short_hf_vsdb(self, lg_g4):
        """Audit finding 2: set_vrr_range writes payload bytes 8 and 9
        (needs len >= 10). Short HF-VSDB would overshoot well past the
        VSDB end."""
        if lg_g4.cta is None:
            pytest.skip("lg_g4 fixture has no CTA block")
        short_cta = _build_short_vsdb_cta(_OUI_HF_VSDB)
        edid = _splice_cta(lg_g4, short_cta)
        assert edid is not None and edid.cta is not None
        assert edid.cta.hf_vsdb is None

        snapshot = bytes(edid.raw)
        with pytest.raises(ValueError, match="too short"):
            set_vrr_range(edid, 48, 120)
        assert edid.raw == snapshot
        cta_start = find_cta_block_index(edid) * BLOCK_SIZE
        assert edid.raw[cta_start + 8] == _ADJACENT_AUDIO_HEADER
        assert tuple(edid.raw[cta_start + 9 : cta_start + 12]) == _ADJACENT_SAD

    def test_set_max_tmds_character_rate_raises_on_short_hf_vsdb(self, lg_g4):
        """Audit finding 3: set_max_tmds_character_rate writes payload
        byte 4 (needs len >= 5). Short HF-VSDB would overshoot into the
        adjacent audio block's header byte (0x23), reframing it as a
        TAG_VIDEO block of length 24 on reparse."""
        if lg_g4.cta is None:
            pytest.skip("lg_g4 fixture has no CTA block")
        short_cta = _build_short_vsdb_cta(_OUI_HF_VSDB)
        edid = _splice_cta(lg_g4, short_cta)
        assert edid is not None and edid.cta is not None
        assert edid.cta.hf_vsdb is None

        snapshot = bytes(edid.raw)
        with pytest.raises(ValueError, match="too short"):
            set_max_tmds_character_rate(edid, 600)
        assert edid.raw == snapshot
        cta_start = find_cta_block_index(edid) * BLOCK_SIZE
        assert edid.raw[cta_start + 8] == _ADJACENT_AUDIO_HEADER
        assert tuple(edid.raw[cta_start + 9 : cta_start + 12]) == _ADJACENT_SAD

    # --- HDMI VSDB setter (audit finding 4) -----------------------------

    def test_set_hdmi_physical_address_raises_on_short_hdmi_vsdb(self, lg_g4):
        """Audit finding 4: set_hdmi_physical_address writes payload
        bytes 3 and 4 (needs len >= 5). Short HDMI VSDB (length=3) is
        directly reachable through the public API because _parse_hdmi_vsdb
        does NOT raise on length<5 — it gates per-field reads, so
        edid.cta.hdmi_vsdb is non-None even with a length-3 payload. The
        buggy mutator would have overwritten the adjacent audio block's
        header byte and first SAD."""
        if lg_g4.cta is None:
            pytest.skip("lg_g4 fixture has no CTA block")
        short_cta = _build_short_vsdb_cta(_OUI_HDMI_VSDB)
        edid = _splice_cta(lg_g4, short_cta)
        assert edid is not None and edid.cta is not None
        # A three-byte OUI alone is not enough to read a physical address.
        assert edid.cta.hdmi_vsdb is None

        snapshot = bytes(edid.raw)
        with pytest.raises(ValueError, match="too short"):
            set_hdmi_physical_address(edid, "1.0.0.0")
        # Adjacent audio block bytes intact on the input EDID.
        assert edid.raw == snapshot
        cta_start = find_cta_block_index(edid) * BLOCK_SIZE
        assert edid.raw[cta_start + 8] == _ADJACENT_AUDIO_HEADER
        assert tuple(edid.raw[cta_start + 9 : cta_start + 12]) == _ADJACENT_SAD
