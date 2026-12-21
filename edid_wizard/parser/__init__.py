"""
EDID parser — base, CTA-861, VTB-EXT, DI-EXT, LS-EXT and DisplayID blocks.

Safety: This module is read-only. It never writes to hardware or files.
All parsing is defensive (validates checksums and structure).
"""

from __future__ import annotations

from ._common import (
    AUDIO_EXTENSION_NAMES,
    AUDIO_FORMAT_NAMES,
    BLOCK_SIZE,
    EDID_HEADER,
    ESTABLISHED_TIMINGS,
    OUI_HDMI,
    OUI_HF_VSDB,
    SAMPLE_RATES_KHZ,
    TAG_AUDIO,
    TAG_EXTENDED,
    TAG_SPEAKER,
    TAG_VIDEO,
    TAG_VSDB,
    compute_checksum,
    validate_checksum,
)
from .base import parse_base_block, parse_cvt_timing, parse_standard_timing, parse_vtb_block
from .cta import link_cta_records, parse_cta_block, resolve_vic
from .displayid import parse_displayid_block
from .displayinfo import parse_displayinfo_block
from .dpvl import parse_dpvl_block
from .localized import localized_issues, parse_localized_block
from .models import (
    AmdVsdb,
    BaseBlock,
    BaseBlockFeatures,
    Chromaticity,
    ColorimetryData,
    Cta3dStructure,
    CtaBlock,
    CtaRecord,
    CvtTiming,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdAdaptiveSync,
    DisplayIdBlock,
    DisplayIdBrightnessRange,
    DisplayIdCodeList,
    DisplayIdCtaRecord,
    DisplayIdDataBlock,
    DisplayIdDisplayParams,
    DisplayIdDisplayPort,
    DisplayIdEnumeratedTiming,
    DisplayIdEotf,
    DisplayIdInterfaceFeatures,
    DisplayIdProductIdentity,
    DisplayIdRange,
    DisplayIdTiledTopology,
    DisplayIdTiming,
    DisplayInfoBlock,
    DisplayInfoCurve,
    DisplayRangeLimits,
    DolbyVisionProfile,
    DolbyVisionVsdb,
    DpvlBlock,
    EdidData,
    Extension,
    HdmiAudio,
    HdmiAudioDescriptor,
    HdmiVsdb,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    HfVsdb,
    LocalizedBlock,
    LocalizedTable,
    NativeVideoResolution,
    RoomConfiguration,
    ShortAudioDescriptor,
    ShortVideoDescriptor,
    SpeakerAllocation,
    SpeakerLocation,
    StandardTiming,
    VicResolution,
    VideoCapability,
    VideoInputDefinition,
    VtbBlock,
    Y420CapabilityMap,
)

__all__ = [
    "AUDIO_EXTENSION_NAMES",
    "AUDIO_FORMAT_NAMES",
    "BLOCK_SIZE",
    "EDID_HEADER",
    "ESTABLISHED_TIMINGS",
    "OUI_HDMI",
    "OUI_HF_VSDB",
    "SAMPLE_RATES_KHZ",
    "TAG_AUDIO",
    "TAG_EXTENDED",
    "TAG_SPEAKER",
    "TAG_VIDEO",
    "TAG_VSDB",
    "compute_checksum",
    "validate_checksum",
    "parse_base_block",
    "parse_cvt_timing",
    "parse_standard_timing",
    "parse_vtb_block",
    "CvtTiming",
    "VtbBlock",
    "LocalizedBlock",
    "LocalizedTable",
    "parse_localized_block",
    "parse_cta_block",
    "parse_displayid_block",
    "parse_displayinfo_block",
    "parse_dpvl_block",
    "AmdVsdb",
    "BaseBlock",
    "BaseBlockFeatures",
    "Chromaticity",
    "ColorimetryData",
    "Cta3dStructure",
    "CtaRecord",
    "HdmiAudio",
    "HdmiAudioDescriptor",
    "NativeVideoResolution",
    "RoomConfiguration",
    "SpeakerLocation",
    "CtaBlock",
    "DetailedTiming",
    "DisplayDescriptor",
    "DisplayIdBlock",
    "DisplayIdBrightnessRange",
    "DisplayIdDataBlock",
    "DisplayIdDisplayParams",
    "DisplayIdDisplayPort",
    "DisplayIdEnumeratedTiming",
    "DisplayIdEotf",
    "DisplayIdInterfaceFeatures",
    "DisplayIdProductIdentity",
    "DisplayIdTiledTopology",
    "DisplayIdRange",
    "DisplayIdAdaptiveSync",
    "DisplayIdCodeList",
    "DisplayIdCtaRecord",
    "DisplayIdTiming",
    "DisplayInfoBlock",
    "DisplayInfoCurve",
    "DisplayRangeLimits",
    "DolbyVisionProfile",
    "DolbyVisionVsdb",
    "DpvlBlock",
    "EdidData",
    "Extension",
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
    """Inspect a complete binary without losing damaged, repeated or unknown blocks."""
    from .._invariants import framing_errors
    from ..layout import physical_blocks

    data = bytes(data)
    blocks = physical_blocks(data)
    base = parse_base_block(blocks[0])
    warnings = framing_errors(data)
    warnings.extend(base.parse_warnings)
    cta = None
    cta_index = None
    displayid = None
    displayid_index = None
    extensions = []
    extra_blocks: list[bytes] = []
    for index, raw in enumerate(blocks[1:], 1):
        decoded: CtaBlock | DisplayIdBlock | DisplayInfoBlock | VtbBlock | LocalizedBlock | DpvlBlock | None = None
        error: str | None = None
        try:
            if raw[0] == 0x02:
                decoded = parse_cta_block(raw)
            elif raw[0] == 0x10:
                decoded = parse_vtb_block(raw, base.edid_revision)
            elif raw[0] == 0x40:
                decoded = parse_displayinfo_block(raw, base=base)
            elif raw[0] == 0x50:
                decoded = parse_localized_block(raw)
            elif raw[0] == 0x60 and (not raw[1] or raw[1] == 0x10 and raw[2] in (0, 0x10)):
                # A zero version is invalid. Preserve later layouts without interpreting their fields.
                decoded = parse_dpvl_block(raw)
            elif raw[0] == 0x70:
                decoded = parse_displayid_block(raw)
            elif not validate_checksum(raw):
                raise ValueError("Invalid extension checksum")
        except ValueError as exc:
            error = str(exc)
            label = f"Extension {index} (0x{raw[0]:02X})"
            if not any(w.startswith(label) for w in warnings):
                warnings.append(f"{label}: {error}")
        extensions.append(Extension(index, raw, decoded, error))
        if isinstance(decoded, (CtaBlock, DisplayIdBlock, DisplayInfoBlock, LocalizedBlock)):
            warnings.extend(f"Extension {index}: {w}" for w in decoded.parse_warnings)
        if isinstance(decoded, CtaBlock) and cta is None:
            cta, cta_index = decoded, index
        elif isinstance(decoded, DisplayIdBlock) and displayid is None:
            displayid, displayid_index = decoded, index
        else:
            extra_blocks.append(raw)
    link_cta_records(extensions)
    result = EdidData(
        raw=data,
        base=base,
        cta=cta,
        displayid=displayid,
        extra_blocks=extra_blocks,
        parse_warnings=warnings,
        extensions=tuple(extensions),
        cta_index=cta_index,
        displayid_index=displayid_index,
    )
    result.parse_warnings.extend(localized_issues(result))
    return result


def load_edid_file(path: str) -> EdidData:
    """Load and parse a binary EDID without reading an unbounded file."""
    from ..layout import MAX_EDID

    with open(path, "rb") as stream:
        return parse_edid(stream.read(MAX_EDID + 1))
