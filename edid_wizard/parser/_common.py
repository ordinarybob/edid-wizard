"""Shared constants and checksum helpers for EDID parsing."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
from ..layout import BLOCK_SIZE as BLOCK_SIZE
from ..layout import EDID_HEADER as EDID_HEADER

SRGB_CHROMATICITY = bytes.fromhex("ee 91 a3 54 4c 99 26 0f 50 54")

# CTA-861 data block tags
TAG_AUDIO = 1     # Audio Data Block
TAG_VIDEO = 2     # Video Data Block
TAG_VSDB = 3      # Vendor-Specific Data Block
TAG_SPEAKER = 4   # Speaker Allocation Data Block
TAG_EXTENDED = 7  # Use Extended Tag Code

# OUIs as they appear in the binary payload (stored LSB-first / little-endian).
# HDMI Licensing LLC: registered OUI 00-0C-03, stored as 03 0C 00
OUI_HDMI = bytes([0x03, 0x0C, 0x00])
# HDMI Forum: registered OUI C4-5D-D8, stored as D8 5D C4
OUI_HF_VSDB = bytes([0xD8, 0x5D, 0xC4])

# Sample rate values corresponding to bits 0-6 of SAD byte 1
SAMPLE_RATES_KHZ: list[float] = [32, 44.1, 48, 88.2, 96, 176.4, 192]
BIT_DEPTHS = (16, 20, 24)

# CTA-861-I §7.5.3 Table 80 field names, including legacy RLC/RRC and TpLS/TpRS.
# CTA revision 3 alone cannot identify a speaker-table edition.
SPEAKERS = (
    "fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "rlc_rrc", "flw_frw",
    "tpfl_tpfr", "tpc", "tpfc", "ls_rs", "lfe2", "tpbc", "sil_sir", "tpsil_tpsir",
    "tpbl_tpbr", "btfc", "btfl_btfr", "tpls_tprs",
)

# CTA-861.7 Annex V uses LS/RS (bit 11) for surrounds. The corrected edid-decode
# CTA-861-J SADB map instead reads bits 3/6 as LS/RS and BL/BR. Its 5.1 and 7.1
# wire masks match the legacy presets. This remapping does not apply to the RCDB.
# Keep existing "5.1"/"7.1"/"legacy-5.1"/"legacy-7.1" wire masks intact for
# standards/audio compatibility; expose explicit Linux/CTA-861-J and Annex V aliases.
SPEAKER_LAYOUTS = {
    "stereo": ("fl_fr",),
    "5.1": ("fl_fr", "lfe", "fc", "ls_rs"),
    "7.1": ("fl_fr", "lfe", "fc", "ls_rs", "bl_br"),
    "legacy-5.1": ("fl_fr", "lfe", "fc", "bl_br"),
    "legacy-7.1": ("fl_fr", "lfe", "fc", "bl_br", "rlc_rrc"),
    "linux-5.1": ("fl_fr", "lfe", "fc", "bl_br"),
    "linux-7.1": ("fl_fr", "lfe", "fc", "bl_br", "rlc_rrc"),
    "4.0": ("fl_fr", "bl_br"),
    "5.0": ("fl_fr", "fc", "bl_br"),
    "7.0": ("fl_fr", "fc", "bl_br", "rlc_rrc"),
    "annex-v-5.1": ("fl_fr", "lfe", "fc", "ls_rs"),
    "annex-v-7.1": ("fl_fr", "lfe", "fc", "ls_rs", "bl_br"),
}

SPEAKER_LAYOUT_LABELS: dict[str, str] = {
    "stereo": "2.0 Stereo (FL/FR)",
    "5.1": "5.1 Surround — CTA-861.7 Annex V (uses bit 11 LS/RS; Linux ASoC may omit surrounds)",
    "7.1": "7.1 Surround — CTA-861.7 Annex V (uses bit 11 LS/RS; Linux ASoC downgrades to 6 channels)",
    "legacy-5.1": "5.1 Surround — CTA-861-J / Linux ASoC compatible (0x0F)",
    "legacy-7.1": "7.1 Surround — CTA-861-J / Linux ASoC compatible (0x4F)",
    "linux-5.1": "5.1 Surround — CTA-861-J / Linux ASoC (0x0F)",
    "linux-7.1": "7.1 Surround — CTA-861-J / Linux ASoC (0x4F)",
    "4.0": "4.0 Quadraphonic (FL/FR + surround/back pair)",
    "5.0": "5.0 Surround (FL/FR, FC + surround/back pair)",
    "7.0": "7.0 Surround (FL/FR, FC + surround/rear pairs)",
    "annex-v-5.1": "5.1 Surround — CTA-861.7 Annex V (bit 11 LS/RS, 0x0807)",
    "annex-v-7.1": "7.1 Surround — CTA-861.7 Annex V (bit 11 LS/RS, 0x080F)",
}

# CTA-861.7 Table 42. Location IDs name individual speakers, independently
# of the paired positions encoded by the speaker allocation mask.
SPEAKER_IDS = {
    0: "Front left", 1: "Front right", 2: "Front center", 3: "Subwoofer 1",
    4: "Back left", 5: "Back right", 6: "Front left of center", 7: "Front right of center",
    8: "Back center", 9: "Subwoofer 2", 10: "Side left", 11: "Side right",
    12: "Top front left", 13: "Top front right", 14: "Top front center", 15: "Top center",
    16: "Top back left", 17: "Top back right", 18: "Top side left", 19: "Top side right",
    20: "Top back center", 21: "Bottom front center", 22: "Bottom front left", 23: "Bottom front right",
    24: "Front left wide", 25: "Front right wide", 26: "Left surround", 27: "Right surround",
    31: "Unnamed (coordinates required)",
}

# The low three bits of SAD byte 3 change meaning with the coding extension.
_AAC_FRAME_LENGTHS = {"frame_length_960": 2, "frame_length_1024": 4}
AUDIO_CODEC_FLAGS = {
    4: _AAC_FRAME_LENGTHS,
    5: _AAC_FRAME_LENGTHS,
    6: {**_AAC_FRAME_LENGTHS, "system_h": 1},
    8: {**_AAC_FRAME_LENGTHS, "explicit_mps": 1},
    10: {**_AAC_FRAME_LENGTHS, "explicit_mps": 1},
    11: {"low_complexity": 1, "baseline": 2},
}

# CTA-861-I Table 41. Extension codes 1–3 are obsolete, 9 is reserved.
AUDIO_EXTENSION_NAMES = {
    4: "MPEG-4 HE AAC",
    5: "MPEG-4 HE AAC v2",
    6: "MPEG-4 AAC LC",
    7: "DRA",
    8: "MPEG-4 HE AAC + MPEG Surround",
    10: "MPEG-4 AAC LC + MPEG Surround",
    11: "MPEG-H 3D Audio",
    12: "AC-4",
    13: "LPCM 3D Audio",
    14: "Auro-Cx",
    15: "MPEG-D USAC",
}


# Standard-timing aspect-ratio 2-bit code (b1 bits 7..6) → display string.
# Single source of truth shared by parser and modifier.
ASPECT_RATIO_BY_CODE: dict[int, str] = {
    0: "16:10",
    1: "4:3",
    2: "5:4",
    3: "16:9",
}


# Audio format code names (CTA-861-I Table 39).
# Single source of truth shared by cli.py and gui.py rendering.
AUDIO_FORMAT_NAMES: dict[int, str] = {
    1: "LPCM",
    2: "AC-3",
    3: "MPEG-1",
    4: "MP3",
    5: "MPEG2",
    6: "AAC LC",
    7: "DTS",
    8: "ATRAC",
    9: "One Bit Audio",
    10: "Enhanced AC-3",
    11: "DTS-HD",
    12: "MAT (TrueHD)",
    13: "DST",
    14: "WMA Pro",
    15: "Extension",
}


# Established timing bit map: (byte_offset, bit, label)
# Spec data shared by parser and modifier — single source of truth.
ESTABLISHED_TIMINGS: list[tuple[int, int, str]] = [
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


# ---------------------------------------------------------------------------
# Checksum helpers
# ---------------------------------------------------------------------------

def compute_checksum(block: bytes) -> int:
    """
    Compute the EDID checksum byte for a 128-byte block.

    The checksum byte is chosen so that sum(all 128 bytes) == 0 mod 256.
    """
    return (256 - sum(block[:127])) & 0xFF


def validate_checksum(block: bytes) -> bool:
    """Return True if the block checksum makes the block sum to 0 mod 256."""
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"Block must be {BLOCK_SIZE} bytes, got {len(block)}")
    return sum(block) & 0xFF == 0


# Back-compat shim: validate_complete_edid lives in edid_wizard._invariants
# (W4-A). Re-export here so test_parser/test_backup imports don't churn.
from edid_wizard._invariants import validate_complete_edid  # noqa: E402,F401
