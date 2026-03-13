"""
EDID parser — Base Block, CTA-861 / HF-VSDB, and DisplayID extensions.

Safety: This module is read-only. It never writes to hardware or files.
All parsing is defensive (validates checksums and structure).
"""

from __future__ import annotations

from ._common import BLOCK_SIZE, EDID_HEADER, OUI_HDMI, OUI_HF_VSDB, TAG_VSDB, compute_checksum, validate_checksum
from .base import parse_base_block
from .cta import parse_cta_block, resolve_vic
from .displayid import parse_displayid_block
from .models import (
    AmdVsdb,
    BaseBlock,
    BaseBlockFeatures,
    Chromaticity,
    ColorimetryData,
    Cta3dStructure,
    CtaBlock,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdBlock,
    DisplayIdDataBlock,
    DisplayIdDisplayParams,
    DisplayIdEnumeratedTiming,
    DisplayIdEotf,
    DisplayIdInterfaceFeatures,
    DisplayIdProductIdentity,
    DisplayIdTiming,
    DisplayRangeLimits,
    DolbyVisionProfile,
    DolbyVisionVsdb,
    EdidData,
    HdmiVsdb,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    HfVsdb,
    ShortAudioDescriptor,
    ShortVideoDescriptor,
    SpeakerAllocation,
    StandardTiming,
    VicResolution,
    VideoCapability,
    VideoInputDefinition,
    Y420CapabilityMap,
)

__all__ = [
    "BLOCK_SIZE",
    "EDID_HEADER",
    "OUI_HDMI",
    "OUI_HF_VSDB",
    "TAG_VSDB",
    "compute_checksum",
    "validate_checksum",
    "parse_base_block",
    "parse_cta_block",
    "parse_displayid_block",
    "AmdVsdb",
    "BaseBlock",
    "BaseBlockFeatures",
    "Chromaticity",
    "ColorimetryData",
    "Cta3dStructure",
    "CtaBlock",
    "DetailedTiming",
    "DisplayDescriptor",
    "DisplayIdBlock",
    "DisplayIdDataBlock",
    "DisplayIdDisplayParams",
    "DisplayIdEnumeratedTiming",
    "DisplayIdEotf",
    "DisplayIdInterfaceFeatures",
    "DisplayIdProductIdentity",
    "DisplayIdTiming",
    "DisplayRangeLimits",
    "DolbyVisionProfile",
    "DolbyVisionVsdb",
    "EdidData",
    "HdmiVsdb",
    "HdrDynamicMetadata",
    "HdrStaticMetadata",
    "HfVsdb",
    "ShortAudioDescriptor",
    "ShortVideoDescriptor",
    "SpeakerAllocation",
    "StandardTiming",
    "VicResolution",
    "VideoCapability",
    "VideoInputDefinition",
    "Y420CapabilityMap",
    "resolve_vic",
    "parse_edid",
    "load_edid_file",
]

# ---------------------------------------------------------------------------
# Top-level EDID parser
# ---------------------------------------------------------------------------


def parse_edid(data: bytes) -> EdidData:
    """
    Parse a complete EDID binary (one or more 128-byte blocks).

    Raises ValueError if data length is not a multiple of 128,
    or if the base block is invalid.
    """
    if len(data) % BLOCK_SIZE != 0:
        raise ValueError(
            f"EDID data length {len(data)} is not a multiple of {BLOCK_SIZE}"
        )

    num_blocks = len(data) // BLOCK_SIZE
    if num_blocks < 1:
        raise ValueError(
            f"EDID data length {len(data)} is not a multiple of {BLOCK_SIZE}"
        )

    base_raw = data[:BLOCK_SIZE]
    base = parse_base_block(base_raw)

    cta: CtaBlock | None = None
    displayid: DisplayIdBlock | None = None
    extra_blocks: list[bytes] = []
    warnings: list[str] = []

    actual_extensions = num_blocks - 1
    if base.extension_count != actual_extensions:
        warnings.append(
            f"Extension count mismatch: base block declares "
            f"{base.extension_count}, but {actual_extensions} extension "
            f"block(s) present in binary"
        )

    for i in range(1, num_blocks):
        block = data[i * BLOCK_SIZE:(i + 1) * BLOCK_SIZE]
        tag = block[0]

        if tag == 0x02 and cta is None:
            try:
                cta = parse_cta_block(block)
            except ValueError:
                extra_blocks.append(block)
        elif tag == 0x70 and displayid is None:
            try:
                displayid = parse_displayid_block(block)
            except ValueError:
                extra_blocks.append(block)
        else:
            extra_blocks.append(block)

    if cta is not None:
        warnings.extend(cta.parse_warnings)
    if displayid is not None:
        warnings.extend(displayid.parse_warnings)

    return EdidData(
        raw=data,
        base=base,
        cta=cta,
        displayid=displayid,
        extra_blocks=extra_blocks,
        parse_warnings=warnings,
    )


def load_edid_file(path: str) -> EdidData:
    """Load and parse an EDID binary file from disk."""
    with open(path, "rb") as f:
        data = f.read()
    return parse_edid(data)
