"""Shared constants and checksum helpers for EDID parsing."""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

EDID_HEADER = bytes([0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00])
BLOCK_SIZE = 128

# CTA-861 data block tags
TAG_VSDB = 3  # Vendor-Specific Data Block

# OUIs as they appear in the binary payload (stored LSB-first / little-endian).
# HDMI Licensing LLC: registered OUI 00-0C-03, stored as 03 0C 00
OUI_HDMI = bytes([0x03, 0x0C, 0x00])
# HDMI Forum: registered OUI C4-5D-D8, stored as D8 5D C4
OUI_HF_VSDB = bytes([0xD8, 0x5D, 0xC4])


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
