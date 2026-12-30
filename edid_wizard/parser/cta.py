"""CTA-861 extension block parser (HF-VSDB, HDMI VSDB, other data blocks)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from ..layout import Record, cta_descriptors, cta_records
from ..modes import VIC_TABLE
from ._common import (
    BLOCK_SIZE,
    OUI_HDMI,
    OUI_HF_VSDB,
    TAG_AUDIO,
    TAG_EXTENDED,
    TAG_SPEAKER,
    TAG_VIDEO,
    TAG_VSDB,
    validate_checksum,
)
from ._cta_audio import parse_audio_data_block as _parse_audio_data_block
from ._cta_audio import parse_hdmi_audio, parse_room_configuration, parse_speaker_locations
from ._cta_audio import parse_speaker_allocation as _parse_speaker_allocation
from ._cta_aux import (
    DOLBY_AUDIO_PREFIX,
    HDR10_PREFIX,
    parse_dolby_audio,
    parse_hdr10_plus,
    parse_infoframes,
    parse_product_information,
)
from ._cta_vesa import parse_display_device, parse_display_transfer
from .base import _parse_detailed_timing
from .models import (
    AmdVsdb,
    ColorimetryData,
    Cta3dStructure,
    CtaBlock,
    CtaRecord,
    DisplayIdBlock,
    DolbyVisionProfile,
    DolbyVisionVsdb,
    Extension,
    HdmiVsdb,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    HfVsdb,
    NativeVideoResolution,
    ShortVideoDescriptor,
    VicResolution,
    VideoCapability,
    Y420CapabilityMap,
)

EXT_TAG_VIDEO_CAPABILITY = 0x00
EXT_TAG_VSVDB = 0x01
EXT_TAG_COLORIMETRY = 0x05
EXT_TAG_HDR_STATIC = 0x06
EXT_TAG_HDR_DYNAMIC = 0x07
EXT_TAG_Y420_CAP_MAP = 0x0F

OUI_AMD = b"\x1a\0\0"
OUI_DOLBY = b"\x46\xd0\0"
# Linux cea_db_is_amd_vsdb bounds the entire payload, including the OUI.
AMD_DRM_MAX_LENGTH = 21

_VIC_TABLE = VIC_TABLE


def iter_vic_table() -> Iterator[tuple[int, tuple[int, int, float, bool]]]:
    """Yield (vic, (width, height, refresh_hz, interlaced)) in ascending VIC order.

    Public iteration accessor so callers do not have to reach for the table
    object directly.
    """
    for vic in sorted(VIC_TABLE):
        yield vic, VIC_TABLE[vic]


def resolve_vic(vic: int) -> VicResolution | None:
    """Look up a VIC code and return its resolution info, or None if unknown."""
    entry = VIC_TABLE.get(vic)
    if entry is None:
        return None
    width, height, refresh_hz, interlaced = entry
    return VicResolution(
        vic=vic,
        width=width,
        height=height,
        refresh_hz=refresh_hz,
        interlaced=interlaced,
    )


def _is_microsoft_display_vsdb(payload: bytes) -> bool:
    """Recognize Microsoft's 21-byte display usage declaration, versions 1–3."""
    return len(payload) == 21 and payload[:3] == b"\x5c\x12\xca" and payload[3] in (1, 2, 3)


_DYNAMIC_HDR_TYPES = {
    0x0001: "SMPTE ST 2094-10 (Annex R)",
    0x0002: "ETSI TS 103 433 (SL-HDR)",
    0x0003: "ITU-T H.265 Colour Remapping Information",
    0x0004: "SMPTE ST 2094-40 (Annex S / HDR10+)",
    0x0100: "Graphics Overlay Flag",
}

_CTA_TAG_NAMES = {
    TAG_AUDIO: "Audio Data Block",
    TAG_VIDEO: "Video Data Block",
    TAG_VSDB: "Vendor-Specific Data Block",
    TAG_SPEAKER: "Speaker Allocation Data Block",
    5: "VESA Display Transfer Characteristics",
    6: "Video Format Data Block",
    TAG_EXTENDED: "Extended CTA Data Block",
}

_CTA_EXTENDED_NAMES = {
    EXT_TAG_VIDEO_CAPABILITY: "Video Capability",
    EXT_TAG_VSVDB: "Vendor-Specific Video",
    2: "VESA Display Device",
    EXT_TAG_COLORIMETRY: "Colorimetry",
    EXT_TAG_HDR_STATIC: "HDR Static Metadata",
    EXT_TAG_HDR_DYNAMIC: "HDR Dynamic Metadata",
    8: "Native Video Resolution",
    13: "Video Format Preference",
    14: "YCbCr 4:2:0 Video",
    EXT_TAG_Y420_CAP_MAP: "YCbCr 4:2:0 Capability Map",
    17: "Vendor-Specific Audio",
    18: "HDMI Audio",
    19: "Room Configuration",
    20: "Speaker Location",
    0x20: "InfoFrame Data",
    0x21: "Product Information",
    0x22: "DisplayID Type VII Timing",
    0x23: "DisplayID Type VIII Timing",
    0x2A: "DisplayID Type X Timing",
    0x78: "HDMI Forum Extension Override",
    0x79: "HDMI Forum SCDB",
    0x7A: "HDMI Forum SBTM",
}


def _dynamic_hdr_label(code: int) -> str:
    name = _DYNAMIC_HDR_TYPES.get(code)
    return f"{code:#06x} ({name})" if name else f"{code:#06x}"


def _cta_record_name(tag: int, payload: bytes) -> str:
    if tag == TAG_EXTENDED and payload:
        code = payload[0]
        name = _CTA_EXTENDED_NAMES.get(code)
        return f"{name} (extended tag 0x{code:02X})" if name else f"Extended CTA tag 0x{code:02X}"
    return _CTA_TAG_NAMES.get(tag, f"CTA tag {tag}")


def _frl_rate_text(selector: int) -> str:
    if 0 <= selector < len(FRL_GBPS):
        return f"{FRL_GBPS[selector]} Gbit/s"
    return "reserved FRL rate"


def _parse_hdr_dynamic_metadata(payload: bytes) -> HdrDynamicMetadata:
    """Each CTA-861-I Table 99 length covers the 16-bit type and its optional data."""
    entries: list[tuple[int, bytes]] = []
    pos = 0
    while pos < len(payload):
        stop = pos + 1 + payload[pos]
        if payload[pos] < 2 or stop > len(payload):
            raise ValueError(f"Truncated HDR Dynamic Metadata type at payload byte {pos}")
        code = int.from_bytes(payload[pos + 1:pos + 3], "little")
        options = payload[pos + 3:stop]
        if (code in (1, 2, 4, 256) and not options) or (code == 3 and options):
            raise ValueError(f"Invalid HDR Dynamic Metadata flags for type {_dynamic_hdr_label(code)}")
        entries.append((code, options))
        pos = stop
    return HdrDynamicMetadata([code for code, _ in entries], bytes(payload), entries)


def dynamic_hdr_issues(metadata: HdrDynamicMetadata) -> Iterator[str]:
    """CTA-861-I Tables 55 and 99–103. Keep each issue tied to its exact descriptor."""
    for code, options in metadata.entries:
        if code not in (1, 2, 3, 4, 0x100):
            reason = "reserved metadata type"
        elif len(options) != (0 if code == 3 else 1):
            reason = "invalid support flag length"
        elif code == 2 and not options[0] & 0x0F:
            reason = "version must be nonzero"
        elif options and options[0] & (0x80 if code == 2 else 0xF0):
            reason = "reserved support flag bits"
        else:
            continue
        yield f"CTA dynamic HDR type {_dynamic_hdr_label(code)} ({options.hex() or 'no flags'}): {reason}"


# Aggregate Gbit/s before coding overhead. Both FRL fields use the same
# selectors. Linux drm_get_max_frl_rate maps HDMI 2.2 codes 7–9 to four
# lanes at 16, 20 and 24 Gbit/s respectively. Zero means no FRL.
FRL_GBPS = (0, 9, 18, 24, 32, 40, 48, 64, 80, 96)

# Linux DRM and libdisplay-info. The clock numerator is divided by
# KSliceAdjust for the actual pixel encoding. Keep the selector separately.
DSC_SLICES = ((0, 0), (1, 340), (2, 340), (4, 340), (8, 340), (8, 400), (12, 400), (16, 400))


# Offsets include the OUI (or the SCDB tag and its two reserved bytes).
HF_FLAGS = {
    "scdc_present": (5, 0x80), "rr_capable": (5, 0x40), "cable_status": (5, 0x20),
    "color_content_bpc": (5, 0x10), "scramble_low_rates": (5, 0x08),
    "independent_view": (5, 0x04), "dual_view": (5, 0x02), "osd_disparity": (5, 0x01),
    "uhd_vic": (6, 0x08), "dc_420_48bit": (6, 0x04), "dc_420_36bit": (6, 0x02), "dc_420_30bit": (6, 0x01),
    "fapa_end_extended": (7, 0x80), "qms": (7, 0x40), "m_delta": (7, 0x20), "cinema_vrr": (7, 0x10),
    "negative_mvrr": (7, 0x08), "fva": (7, 0x04), "allm": (7, 0x02), "fapa": (7, 0x01),
    "dsc_1p2": (10, 0x80), "dsc_native_420": (10, 0x40),
    "qms_tfr_max": (10, 0x20), "qms_tfr_min": (10, 0x10),
    "dsc_all_bpp": (10, 0x08), "dsc_16bpc": (10, 0x04), "dsc_12bpc": (10, 0x02), "dsc_10bpc": (10, 0x01),
}


def _hdmi_video(payload: bytes) -> tuple[int, int, int] | None:
    """Return video header offset, end of HDMI VIC list and end of 3D data."""
    flags = payload[7] if len(payload) >= 8 else 0
    if flags & 0x40 and not flags & 0x80:
        raise ValueError("HDMI interlaced latency requires progressive latency fields")
    offset = 8 + 2 * bool(flags & 128) + 2 * bool(flags & 64)
    if flags & 128 and len(payload) < offset:
        raise ValueError("HDMI VSDB latency fields truncated")
    if not flags & 32:
        return None
    if offset + 2 > len(payload):
        raise ValueError("HDMI VSDB video header truncated")
    lengths = payload[offset + 1]
    first_3d = offset + 2 + (lengths >> 5)
    end = first_3d + (lengths & 31)
    if end > len(payload):
        raise ValueError(f"HDMI VSDB 3D data extends beyond payload (need {end}, have {len(payload)})")
    return offset, first_3d, end


def _parse_3d_from_hdmi_vsdb(
    payload: bytes, warnings: list[str], *, individual: list[tuple[int, int, int]] | None = None,
) -> list[Cta3dStructure]:
    """HDMI 3D masks refer to the first 16 SVD positions."""
    try:
        video = _hdmi_video(payload)
    except ValueError as error:
        warnings.append(str(error))
        return []
    if video is None:
        return []
    offset, pos, end = video
    if not payload[offset] & 128:
        if pos != end:
            warnings.append("HDMI VSDB carries 3D data without the 3D presence flag")
        return []
    multi = (payload[offset] >> 5) & 3
    if multi == 3:
        warnings.append("HDMI VSDB multi-present 3D mode code 3 is reserved (valid codes: 0–2)")
        return []

    structures: list[Cta3dStructure] = []
    if multi:
        if pos + 2 > end:
            warnings.append("HDMI VSDB shared 3D structures field is truncated (need 2 bytes)")
            return []
        common = int.from_bytes(payload[pos:pos + 2], "big")
        pos += 2
        indices = [-1]
        if multi == 2:
            if pos + 2 > end:
                warnings.append("HDMI VSDB 3D video mode mask is truncated (need 2 bytes)")
                return []
            mask = int.from_bytes(payload[pos:pos + 2], "big")
            indices = [index for index in range(16) if mask & (1 << index)]
            pos += 2
        for index in indices:
            structures.extend(Cta3dStructure(index, bit, 0) for bit in range(16) if common & (1 << bit))
    while pos < end:
        index, code = divmod(payload[pos], 16)
        pos += 1
        detail = 0
        if code >= 8:
            if pos == end:
                warnings.append("HDMI VSDB per-VIC 3D entry truncated (structure>=8 needs 2 bytes, only 1 remaining)")
                break
            detail = payload[pos] >> 4
            pos += 1
        structures.append(Cta3dStructure(index, code, detail))
        if individual is not None:
            individual.append((index, code, detail))
    return structures


def forum_version_issue(version: int) -> str | None:
    """Only version 1 defines the Forum fields used by editing and link checks."""
    return None if version == 1 else f"Unsupported HDMI Forum version {version}"


def forum_selector_issues(hf: HfVsdb) -> list[str]:
    """Distinguish reserved FRL rates from slices outside the generic DRM table."""
    issues = []
    if hf.max_frl_rate >= len(FRL_GBPS):
        issues.append(
            f"Reserved FRL selector {hf.max_frl_rate} (valid: 0–{len(FRL_GBPS) - 1}, up to {FRL_GBPS[-1]} Gbit/s)"
        )
    if hf.dsc_frl_rate >= len(FRL_GBPS):
        issues.append(
            f"Reserved DSC FRL selector {hf.dsc_frl_rate} (valid: 0–{len(FRL_GBPS) - 1}, up to {FRL_GBPS[-1]} Gbit/s)"
        )
    if (hf.dsc_max_slices_code or 0) >= len(DSC_SLICES):
        max_slices, max_clock = DSC_SLICES[-1]
        issues.append(
            f"Unsupported DSC slice selector {hf.dsc_max_slices_code} "
            f"(valid: 0–{len(DSC_SLICES) - 1}, up to {max_slices} slices at {max_clock} MHz)"
        )
    return issues


def _parse_hf_vsdb(payload: bytes, *, require_v1: bool = False) -> HfVsdb:
    """Inspect either Forum layout. Require known field positions for edits and link limits."""
    if len(payload) < 3:
        raise ValueError(f"HF-VSDB payload too short: got {len(payload)} bytes (need at least 3 for OUI)")
    scdb = payload[0] == 0x79
    if not scdb and payload[:3] != OUI_HF_VSDB:
        raise ValueError(
            f"OUI mismatch: expected {OUI_HF_VSDB[::-1].hex('-').upper()}, "
            f"got {payload[:3][::-1].hex('-').upper()}"
        )
    if len(payload) < 7:
        raise ValueError(f"HF-VSDB payload too short: {len(payload)} bytes (need 7)")

    # drm_parse_hdmi_gaming_info treats a nonzero minimum with no maximum
    # as variable refresh up to the video mode's native rate.
    lo = payload[8] & 63 if len(payload) >= 9 else 0
    hi = ((payload[8] & 192) << 2) | payload[9] if len(payload) >= 10 else 0
    rate = payload[4] * 5
    frl = payload[6] >> 4
    selector = payload[11] & 15 if len(payload) >= 12 else None
    slices, clock = DSC_SLICES[selector] if selector is not None and selector < len(DSC_SLICES) else (0, 0)
    chunk = payload[12] & 63 if len(payload) >= 13 else None
    # An explicit zero is 1 KiB with active DSC. Missing bytes remain absent.
    kib = chunk + 1 if chunk is not None and (chunk or payload[10] & 128) else chunk
    result = HfVsdb(
        raw_payload=bytes(payload), version=payload[3], is_scdb=scdb, max_tmds_character_rate_mhz=rate,
        max_frl_rate=frl, vrr_min_hz=lo, vrr_max_hz=hi, vrr_enabled=1 <= lo <= 48 and (not hi or hi >= 100),
        vrr_min_present=len(payload) >= 9, vrr_max_present=len(payload) >= 10,
        dsc_1p2=False, scdc_present=False, dsc_max_slices=slices, dsc_max_slices_code=selector,
        dsc_clock_per_slice_mhz=clock, dsc_max_chunk_code=chunk, dsc_max_chunk_kib=kib,
        dsc_max_chunk_bytes=(kib or 0) * 1024, dsc_frl_rate=payload[11] >> 4 if len(payload) >= 12 else 0,
    )
    for key, (offset, mask) in HF_FLAGS.items():
        if len(payload) > offset:
            setattr(result, key, bool(payload[offset] & mask))
    if scdb and payload[1:3] != b"\0\0":
        result.issues.append("HDMI Forum SCDB reserved bytes are nonzero")
    if issue := forum_version_issue(result.version):
        if require_v1:
            raise ValueError(issue)
        result.issues.append(issue)
    if rate and not 340 < rate <= 600:
        result.issues.append(f"HDMI Forum TMDS character rate {rate} MHz outside 345–600 MHz")
    if not result.scdc_present:
        if rate > 340:
            result.issues.append(
                f"HDMI Forum TMDS rate {rate} MHz requires SCDC for scrambling above 340 MHz (enable SCDC present)"
            )
        if result.rr_capable:
            result.issues.append("HDMI Forum read requests require SCDC (enable SCDC present)")
        if result.scramble_low_rates:
            result.issues.append("HDMI Forum low-rate scrambling requires SCDC (enable SCDC present)")
        if frl:
            result.issues.append(
                f"FRL selector {frl} ({_frl_rate_text(frl)}) requires SCDC for link training (enable SCDC present)"
            )
    result.issues.extend(forum_selector_issues(result))
    minimum = 600 if frl >= 2 else 345
    if frl and rate < minimum:
        result.issues.append(
            f"FRL selector {frl} ({_frl_rate_text(frl)}) requires at least {minimum} MHz "
            f"Forum TMDS character rate, got {rate} MHz"
        )
    if result.dsc_frl_rate > frl:
        result.issues.append(
            f"DSC FRL rate exceeds the HDMI Forum FRL rate "
            f"({_frl_rate_text(result.dsc_frl_rate)} > {_frl_rate_text(frl)})"
        )
    # In the Forum record, the two QMS flags in byte 11 are independent.
    # Keep these as declaration issues so an inherited defect can be inspected or repaired.
    if result.dsc_1p2:
        if not frl:
            result.issues.append("DSC 1.2 requires a nonzero HDMI Forum FRL rate")
        if not result.dsc_frl_rate:
            result.issues.append("DSC 1.2 requires a nonzero DSC FRL rate")
        if not selector:
            result.issues.append("DSC 1.2 requires a nonzero slice selector")
    else:
        if len(payload) >= 11 and payload[10] & 0x4F:
            result.issues.append("DSC format flags require DSC 1.2")
        if result.dsc_frl_rate:
            result.issues.append(
                f"DSC FRL rate {result.dsc_frl_rate} ({_frl_rate_text(result.dsc_frl_rate)}) requires DSC 1.2"
            )
        if selector:
            slice_text = (
                f"{slices} slices at {clock} MHz"
                if selector < len(DSC_SLICES)
                else "unsupported slice configuration"
            )
            result.issues.append(f"DSC 1.2 is disabled but the slice selector is {selector} ({slice_text})")
        if chunk:
            result.issues.append(f"DSC chunk code {chunk} ({chunk + 1} KiB per line) requires DSC 1.2")
    if (lo or hi) and not result.vrr_enabled:
        result.issues.append("Linux HDMI VRR requires a minimum of 1–48 Hz and a maximum of zero or at least 100 Hz")
    if len(payload) == 9 and payload[8] & 192:
        result.issues.append("HDMI VRR maximum has upper bits without a low byte")
    return result


def _parse_hdmi_vsdb(payload: bytes) -> HdmiVsdb:
    """Decode the HDMI VSDB, indexing from the first OUI byte."""
    if len(payload) < 3:
        raise ValueError("HDMI VSDB payload too short for OUI")
    if payload[:3] != OUI_HDMI:
        raise ValueError(
            f"OUI mismatch: expected {OUI_HDMI[::-1].hex('-').upper()}, "
            f"got {payload[:3][::-1].hex('-').upper()}"
        )
    if len(payload) < 5:
        raise ValueError("HDMI VSDB payload too short for source physical address")
    caps = payload[5] if len(payload) >= 6 else 0
    flags = payload[7] if len(payload) >= 8 else 0
    address = ".".join(str(nibble) for byte in payload[3:5] for nibble in divmod(byte, 16))
    result = HdmiVsdb(
        raw_payload=bytes(payload), source_physical_address=address,
        max_tmds_clock_mhz=payload[6] * 5 if len(payload) >= 7 else 0,
        dc_30bit=bool(caps & 16), dc_36bit=bool(caps & 32), dc_48bit=bool(caps & 64), dc_y444=bool(caps & 8),
        supports_ai=bool(caps & 128), dual_link_dvi=bool(caps & 1),
        content_type_graphics=bool(flags & 1), content_type_photo=bool(flags & 2),
        content_type_cinema=bool(flags & 4), content_type_game=bool(flags & 8),
        latency_present=bool(flags & 128), interlaced_latency_present=bool(flags & 64),
        video_present=bool(flags & 32),
    )
    if result.max_tmds_clock_mhz > 340:
        result.issues.append(f"HDMI VSDB TMDS clock {result.max_tmds_clock_mhz} MHz exceeds 340 MHz")
    if not result.max_tmds_clock_mhz and caps & 0x71:
        result.issues.append("HDMI Deep Color or dual-link DVI requires a nonzero legacy TMDS clock")
    if result.latency_present:
        names = ("video", "audio", "interlaced_video", "interlaced_audio")
        for index, name in enumerate(names[:4 if result.interlaced_latency_present else 2], start=8):
            if index >= len(payload):
                break
            value = payload[index]
            if value == 255:
                setattr(result, name + "_supported", False)
            elif 1 <= value <= 251:
                setattr(result, name + "_supported", True)
                setattr(result, name + "_latency_ms", (value - 1) * 2)
            elif value:
                result.issues.append(
                    f"Reserved HDMI {name} latency code {value} "
                    "(valid: 0 unspecified, 1–251 for 0–500 ms, or 255 unsupported)"
                )

    try:
        video = _hdmi_video(payload)
    except ValueError as error:
        result.issues.append(str(error))
        return result
    if video:
        start, pos, end = video
        result.hdmi_vics = list(payload[start + 2:pos])
        bad_vics = [vic for vic in result.hdmi_vics if not 1 <= vic <= 4]
        if bad_vics:
            bad_text = ", ".join(str(vic) for vic in bad_vics)
            result.issues.append(f"Unknown HDMI VIC ({bad_text}; valid: 1–4)")
        result.image_size_code = (payload[start] >> 3) & 3
        result.three_d_present = bool(payload[start] & 128)
        result.three_d_multi = (payload[start] >> 5) & 3
        if result.three_d_multi in (1, 2) and pos + 2 <= end:
            result.three_d_structures_all = int.from_bytes(payload[pos:pos + 2], "big")
        if result.three_d_multi == 2 and pos + 4 <= end:
            result.three_d_mask = int.from_bytes(payload[pos + 2:pos + 4], "big")
    return result


def _parse_video_data_block(
    payload: bytes, warnings: list[str] | None = None,
) -> list[ShortVideoDescriptor]:
    """CTA-861-I Tables 66–67. Retain even reserved slots to avoid shifting maps."""
    result = []
    for index, value in enumerate(payload):
        native = 129 <= value <= 192
        vic = value & 127 if native else value
        if vic not in VIC_TABLE and warnings is not None:
            native_text = ", native flag set" if native else ""
            warnings.append(
                f"Video Data Block entry {index + 1} has reserved or unknown VIC {vic} "
                f"(SVD byte 0x{value:02X}{native_text})"
            )
        result.append(ShortVideoDescriptor(vic, native, index=index))
    return result


def _parse_hdr_static_metadata(payload: bytes) -> HdrStaticMetadata:
    if len(payload) < 2:
        raise ValueError(f"HDR Static Metadata payload too short: {len(payload)} bytes (need 2)")
    eotf, metadata = payload[:2]
    peak = payload[2] if len(payload) >= 3 else None
    average = payload[3] if len(payload) >= 4 else None
    low = payload[4] if len(payload) >= 5 else None
    # Zero signals an unspecified value, including when later fields exist.
    peak_cd = 50 * 2 ** (peak / 32) if peak else None
    return HdrStaticMetadata(
        bool(eotf & 1), bool(eotf & 2), bool(eotf & 4), bool(eotf & 8), bool(metadata & 1),
        peak, average, low, peak_cd, 50 * 2 ** (average / 32) if average else None,
        peak_cd * (low / 255) ** 2 / 100 if peak_cd and low else None,
    )


def _parse_colorimetry(payload: bytes) -> ColorimetryData:
    if len(payload) < 2:
        raise ValueError(f"Colorimetry payload too short: {len(payload)} bytes (need 2)")
    a, b = payload[:2]
    return ColorimetryData(
        bool(a & 128), bool(a & 64), bool(b & 128), bytes(payload),
        bool(a & 1), bool(a & 2), bool(a & 4), bool(a & 8), bool(a & 16), bool(a & 32), bool(b & 64),
        bool(b & 32), bool(b & 16), b & 15,
    )


def _parse_video_capability(payload: bytes) -> VideoCapability:
    if not payload:
        raise ValueError("Video Capability payload too short")
    flags = payload[0]
    return VideoCapability(bool(flags & 128), bool(flags & 64), flags, flags & 3, flags >> 2 & 3, flags >> 4 & 3)


def _parse_y420_capability_map(payload: bytes) -> Y420CapabilityMap:
    bits = int.from_bytes(payload, "little")
    indices = [i for i in range(bits.bit_length()) if bits & (1 << i)]
    return Y420CapabilityMap(indices, bytes(payload), all_modes=not payload)


def _parse_native_resolution(data: bytes) -> NativeVideoResolution:
    if not data:
        raise ValueError("Native Video Resolution requires a reference")
    if len(data) == 1 or (len(data) == 2 and not data[1]):
        return NativeVideoResolution(data[0])
    if len(data) != 6 or data[1] not in (1, 129):
        raise ValueError("Invalid Native Video Resolution image size")
    width, height = int.from_bytes(data[2:4], "little"), int.from_bytes(data[4:6], "little")
    if not width or not height:
        raise ValueError("Native image dimensions must be nonzero")
    scale = 1 if data[1] & 128 else 10
    return NativeVideoResolution(data[0], width / scale, height / scale)


def _parse_amd_vsdb(payload: bytes) -> AmdVsdb:
    """Linux drm_parse_amd_vsdb_v3 uses extended bytes 13, 14 and optionally 20."""
    if len(payload) < 4:
        raise ValueError("AMD VSDB payload too short for a version")
    if payload[:3] != OUI_AMD:
        raise ValueError("AMD VSDB OUI mismatch")
    version = payload[3]
    if not version:
        raise ValueError("Unsupported AMD VSDB version 0")
    required = {1: 8, 2: 13}.get(version, 15)
    if len(payload) < required:
        raise ValueError(f"AMD VSDB v{version} payload too short: {len(payload)} bytes (need {required})")
    maximum = payload[6]
    if version >= 3:
        maximum = payload[13] | (payload[14] & 3) << 8
        if len(payload) >= 21:
            maximum |= (payload[20] & 3) << 10
    result = AmdVsdb(
        raw_payload=bytes(payload), version=version, min_refresh_rate_hz=payload[5],
        max_refresh_rate_hz=maximum, legacy_max_refresh_rate_hz=payload[6],
        freesync_supported=bool(payload[4] & 1), feature_caps=payload[4], freesync_vcp_code=payload[7],
        replay_supported=version >= 3 and bool(payload[4] & 64),
        panel_type=payload[8] >> 6 if version >= 3 else None,
        luminance_codes=list(payload[9:13]) if version >= 2 else [],
    )
    if len(payload) > AMD_DRM_MAX_LENGTH:
        result.issues.append(
            f"Linux DRM ignores this {len(payload)}-byte AMD VSDB (maximum {AMD_DRM_MAX_LENGTH} bytes); "
            "EDID Wizard displays known fields from its prefix only."
        )
    elif version > 3:
        result.issues.append(f"AMD FreeSync version {version} interpreted as version 3 by Linux")
    if result.freesync_supported and not 0 < result.min_refresh_rate_hz <= maximum:
        result.issues.append("Invalid AMD FreeSync range")
    return result


def _pq_luminance(code: int) -> float:
    """Convert a 12-bit absolute PQ code to cd/m² using SMPTE ST 2084."""
    level = (code / 4095) ** (32 / 2523)
    ratio = max(level - 3424 / 4096, 0) / (2413 / 128 - (2392 / 128) * level)
    return float(10000 * ratio ** (16384 / 2610))


def _parse_dolby_vision_vsvdb(payload: bytes) -> DolbyVisionVsdb:
    """Read the version-specific Dolby Vision video block, excluding the extended tag.

    Version 1 carries luminance values directly. Versions 0 and 2 use PQ.
    Coordinates in the compact layouts are offsets on a 1/256 grid.
    """
    if len(payload) < 4:
        raise ValueError("Dolby Vision VSVDB payload too short (need 4)")
    if payload[:3] != OUI_DOLBY:
        raise ValueError("Dolby Vision OUI mismatch")
    raw = payload[3:]
    version = raw[0] >> 5
    result = DolbyVisionVsdb(raw_payload=bytes(payload), version=version)
    if not ((version == 0 and len(raw) == 17) or (version == 1 and len(raw) in (7, 10))
            or (version == 2 and len(raw) >= 7)):
        if version == 0 and len(raw) == 21:
            result.issues.append(
                "Dolby Vision v0 24-byte vendor payload (CTA length 0x19) is kept raw: "
                "only the 20-byte v0 payload (17 bytes after OUI, CTA length 0x15) is decoded and editable "
                "because trailing bytes 17–20 are unverified"
            )
        else:
            result.issues.append(f"Unrecognized Dolby Vision v{version} layout ({len(payload)} bytes), kept raw")
        return result

    profile = DolbyVisionProfile(
        version=version, supports_global_dimming=False, dm_version=((raw[0] >> 2) & 7) + 2,
        supports_yuv422_12bit=bool(raw[0] & 1),
        supports_2160p60=bool(raw[0] & 2) if version < 2 else None,
    )
    if version == 0:
        profile.dm_version, profile.dm_minor_version = divmod(raw[16], 16)
        profile.supports_global_dimming = bool(raw[0] & 4)

        def pair(index: int) -> tuple[int, int]:
            x_low, y_low = divmod(raw[index], 16)
            return raw[index + 1] * 16 + x_low, raw[index + 2] * 16 + y_low

        profile.target_min_pq, profile.target_max_pq = pair(13)
        wx, wy = pair(10)
        profile.white_x, profile.white_y = wx / 4096, wy / 4096
        coordinates = [v / 4096 for index in (1, 4, 7) for v in pair(index)]
    elif version == 1:
        profile.supports_global_dimming = bool(raw[1] & 1)
        profile.target_min_nits = ((raw[2] >> 1) / 127) ** 2
        profile.target_max_nits = 100 + (raw[1] >> 1) * 50
        profile.p3_d65 = bool(raw[2] & 1)
        profile.low_latency = bool(raw[3] & 1)
        if len(raw) == 10:
            coordinates = [v / 256 for v in raw[4:10]]
        else:
            ry = (raw[6] & 7) * 4 + (raw[5] & 1) * 2 + (raw[4] & 1)
            coordinates = [v / 256 for v in (
                160 + (raw[6] >> 3), 64 + ry, raw[4] >> 1, 128 + (raw[5] >> 1),
                32 + (raw[3] >> 5), 8 + ((raw[3] >> 2) & 7),
            )]
    else:
        profile.supports_backlight_control = bool(raw[0] & 2)
        profile.supports_global_dimming = bool(raw[1] & 4)
        profile.backlight_min = 25 * (1 + (raw[1] & 3))
        profile.interface = raw[2] & 3
        profile.low_latency = True
        depth = (raw[3] & 1) * 2 + (raw[4] & 1)
        profile.rgb_444_depth = (0, 10, 12, None)[depth]
        if depth == 3:
            result.issues.append("Reserved Dolby Vision 4:4:4 depth")
        profile.target_min_pq = 20 * (raw[1] >> 3)
        profile.target_max_pq = 2055 + 65 * (raw[2] >> 3)
        coordinates = [v / 256 for v in (
            160 + (raw[5] >> 3), 64 + (raw[6] >> 3), raw[3] >> 1, 128 + (raw[4] >> 1),
            32 + (raw[5] & 7), 8 + (raw[6] & 7),
        )]
    if profile.target_min_pq is not None and profile.target_max_pq is not None:
        if profile.target_min_pq > profile.target_max_pq:
            result.issues.append("Dolby Vision minimum PQ exceeds maximum PQ")
        profile.target_min_nits = _pq_luminance(profile.target_min_pq)
        profile.target_max_nits = _pq_luminance(profile.target_max_pq)
    profile.red_x, profile.red_y, profile.green_x, profile.green_y, profile.blue_x, profile.blue_y = coordinates
    result.profile = profile
    return result


def _decode_record(cta: CtaBlock, record: CtaRecord, index: int, *, embedded: bool = False) -> object | None:
    """Decode one bounded payload. Convenience lists preserve physical wire order."""
    tag, payload = record.tag, record.payload
    warnings = cta.parse_warnings
    if tag == 5:
        return parse_display_transfer(payload)
    if tag == 6:
        from ..video_formats import decode_video_formats

        return decode_video_formats(payload)
    if tag == TAG_VIDEO or tag == TAG_EXTENDED and payload[0] == 14:
        restricted = tag == TAG_EXTENDED
        svds = _parse_video_data_block(payload[1:] if restricted else payload, warnings)
        if not svds:
            raise ValueError("Video Data Block is empty (need at least 1 byte)")
        for svd in svds:
            svd.record_index = index
            svd.y420_capable = restricted
        (cta.y420_video_data_block if restricted else cta.video_data_block).extend(svds)
        return svds
    if tag == TAG_AUDIO:
        sads = _parse_audio_data_block(payload)
        if not sads:
            raise ValueError("Empty Audio Data Block (need at least 3 bytes)")
        for slot, sad in enumerate(sads):
            sad.record_index, sad.index = index, slot
        cta.audio_data_block.extend(sads)
        return sads
    if tag == TAG_SPEAKER:
        if len(payload) != 3:
            raise ValueError(f"Speaker Allocation requires 3 bytes (got {len(payload)})")
        speakers = _parse_speaker_allocation(payload)
        cta.speaker_allocation = cta.speaker_allocation or speakers
        return speakers
    if tag == TAG_VSDB or tag == TAG_EXTENDED and payload[0] == 0x79:
        if len(payload) < 3:
            raise ValueError(
                f"Vendor-specific payload too short: got {len(payload)} bytes (need at least 3 for IEEE OUI)"
            )
        oui = payload[:3]
        if tag == TAG_EXTENDED or oui == OUI_HF_VSDB:
            forum = _parse_hf_vsdb(payload)
            cta.hf_vsdb = cta.hf_vsdb or forum
            return forum
        if oui == OUI_HDMI:
            hdmi = _parse_hdmi_vsdb(payload)
            cta.hdmi_vsdb = cta.hdmi_vsdb or hdmi
            cta.cta_3d_structures.extend(_parse_3d_from_hdmi_vsdb(payload, warnings, individual=hdmi.three_d_entries))
            return hdmi
        if oui == OUI_AMD:
            amd = _parse_amd_vsdb(payload)
            cta.amd_vsdb = cta.amd_vsdb or amd
            return amd
        cta.other_vsdbs.append(payload)
        if not _is_microsoft_display_vsdb(payload):
            oui_text = oui[::-1].hex("-").upper()
            warnings.append(f"Unrecognized VSDB with OUI {oui_text}, {len(payload)} bytes (passthrough)")
    if tag != TAG_EXTENDED:
        return None
    code, data = payload[0], payload[1:]
    if code in (EXT_TAG_VSVDB, 0x11) and len(data) < 3:
        kind = "video" if code == EXT_TAG_VSVDB else "audio"
        raise ValueError(
            f"Vendor-specific {kind} block requires a three-byte IEEE identifier "
            f"(got {len(data)} bytes after extended tag)"
        )
    if payload.startswith(HDR10_PREFIX):
        return parse_hdr10_plus(payload[len(HDR10_PREFIX):])
    if payload.startswith(DOLBY_AUDIO_PREFIX):
        return parse_dolby_audio(payload[len(DOLBY_AUDIO_PREFIX):])
    if code == 0x20:
        return parse_infoframes(data)
    if code == 0x21:
        return parse_product_information(data)
    if code == 2:
        return parse_display_device(data)
    if code == EXT_TAG_VIDEO_CAPABILITY:
        vcdb = _parse_video_capability(data)
        cta.video_capability = cta.video_capability or vcdb
        return vcdb
    if code == EXT_TAG_VSVDB and data[:3] == OUI_DOLBY:
        dolby = _parse_dolby_vision_vsvdb(data)
        cta.dolby_vision_vsdb = cta.dolby_vision_vsdb or dolby
        return dolby
    if code == EXT_TAG_COLORIMETRY:
        colors = _parse_colorimetry(data)
        cta.colorimetry = cta.colorimetry or colors
        return colors
    if code == EXT_TAG_HDR_STATIC:
        static = _parse_hdr_static_metadata(data)
        cta.hdr_static = cta.hdr_static or static
        return static
    if code == EXT_TAG_HDR_DYNAMIC:
        dynamic = _parse_hdr_dynamic_metadata(data)
        if not dynamic.entries:
            raise ValueError("Empty HDR Dynamic Metadata block")
        warnings.extend(dynamic_hdr_issues(dynamic))
        if cta.hdr_dynamic is None:
            cta.hdr_dynamic = HdrDynamicMetadata([], b"")
        cta.hdr_dynamic.entries.extend(dynamic.entries)
        cta.hdr_dynamic.supported_types.extend(dynamic.supported_types)
        cta.hdr_dynamic.raw_payload += dynamic.raw_payload
        return dynamic
    if code in (8, 13):
        # CTA-861-I §7.6. Decode every record for repair, but summarize
        # only the first instance, even when it was empty or malformed.
        first = not any(r.tag == tag and r.payload[:1] == payload[:1] for r in cta.records[:-1])
        if code == 8:
            native = _parse_native_resolution(data)
            if first:
                cta.native_video_resolution = native
            return native
        if not data:
            raise ValueError("Video Format Preference block has no short video references (need at least 1 byte)")
        if first:
            cta.video_preferences.extend(data)
        return list(data)
    if code == EXT_TAG_Y420_CAP_MAP:
        mapping = _parse_y420_capability_map(data)
        cta.y420_capability_map = cta.y420_capability_map or mapping
        return mapping
    if code == 18:
        audio = parse_hdmi_audio(data)
        if audio.non_mixed and audio.max_streams == 1:
            # The stream flag does not shift or truncate the legacy descriptor rows.
            location = "embedded DisplayID CTA data blocks (0x81)" if embedded else "CTA extension"
            record.error = "HDMI non-mixed audio needs multiple streams"
            warnings.append(f"CTA HDMI Audio block #{index + 1} in {location} at byte {record.offset}: {record.error}")
        cta.hdmi_audio = cta.hdmi_audio or audio
        return audio
    if code == 19:
        room = parse_room_configuration(data)
        cta.room_configuration = cta.room_configuration or room
        return room
    if code == 20:
        locations = parse_speaker_locations(data)
        cta.speaker_locations.extend(locations)
        return locations
    if code in (0x22, 0x23, 0x2A):
        from .displayid import decode_displayid_records, timing_attributes

        if not data:
            raise ValueError(
                f"Missing DisplayID flags byte for {_cta_record_name(tag, payload)} (need at least 2 bytes)"
            )
        child = Record(record.offset, code, data[1:], data[0])
        slot_warnings: list[str] = []
        detailed, others = decode_displayid_records((child,), warnings=slot_warnings)
        for timing in detailed:
            timing.record_index = index
        for other in others:
            other.record_index = index
            if code == 0x23:
                _, other.ycbcr420, _ = timing_attributes(code, data[0], b"")
        cta.displayid_timings.extend(detailed)
        cta.displayid_enumerated_timings.extend(others)
        if slot_warnings:
            record.error = "; ".join(slot_warnings)
            warnings.extend(slot_warnings)
        return [*detailed, *others]
    return None


def link_cta_records(extensions: Sequence[Extension]) -> None:
    """Resolve the first map over all regular SVDs in EDID order (CTA-861-I Tables 94 and 123)."""
    modes: list[ShortVideoDescriptor | None] = []
    mapping: Y420CapabilityMap | None = None
    for ext in extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock):
            modes.extend(block.video_data_block)
            mapping = mapping or block.y420_capability_map
        elif isinstance(block, DisplayIdBlock):
            for child in block.nested_cta_records:
                if child.tag == TAG_VIDEO:
                    if isinstance(child.decoded, list):
                        modes.extend(child.decoded)
                    else:
                        modes.extend([None] * len(child.payload))
                elif mapping is None and isinstance(child.decoded, Y420CapabilityMap):
                    mapping = child.decoded
    if mapping is not None and mapping.all_modes:
        mapping.svd_indices = list(range(len(modes)))
    capable = set(mapping.svd_indices) if mapping is not None else set()
    for n, svd in enumerate(modes):
        if svd is not None:
            svd.svd_index = n
            svd.y420_capable = n in capable


def decode_cta_collection(
    cta: CtaBlock, rows: Sequence[Record], *, origin: int = 0, embedded: bool = False,
) -> None:
    """Decode CTA records from a full extension or a DisplayID container."""
    for index, row in enumerate(rows):
        record = CtaRecord(origin + row.offset, row.tag, row.payload)
        cta.records.append(record)
        try:
            decoded = _decode_record(cta, record, index, embedded=embedded)
            record.decoded = decoded
            if isinstance(decoded, (HfVsdb, HdmiVsdb, AmdVsdb, DolbyVisionVsdb)):
                cta.parse_warnings.extend(decoded.issues)
        except ValueError as exc:
            record.error = str(exc)
            where = "embedded DisplayID CTA data blocks (0x81)" if embedded else "CTA extension"
            name = _cta_record_name(record.tag, record.payload)
            cta.parse_warnings.append(
                f"Failed to parse {name} (record #{index + 1} in {where} at byte {record.offset}): {exc}"
            )


def link_conflicts(low: int, high: int, legacy_mhz: int, forum_mhz: int) -> list[str]:
    """Invalid explicit limits. A zero VRR maximum follows the current mode."""
    issues = []
    if low >= high > 0:
        relation = ">" if low > high else "="
        issues.append(f"VRR range invalid: min ({low} Hz) {relation} max ({high} Hz)")
    if 0 < forum_mhz < legacy_mhz:
        issues.append(f"TMDS rate inconsistency: HF-VSDB ({forum_mhz} MHz) < HDMI VSDB ({legacy_mhz} MHz)")
    return issues


def parse_cta_block(block: bytes) -> CtaBlock:
    """Inspect every bounded CTA record, including damaged and unknown payloads."""
    if len(block) != BLOCK_SIZE:
        raise ValueError(f"CTA block must be {BLOCK_SIZE} bytes, got {len(block)}")
    if block[0] != 2:
        raise ValueError(f"Not a CTA-861 block: tag=0x{block[0]:02X}")
    if not validate_checksum(block):
        raise ValueError(f"CTA block checksum invalid: stored=0x{block[127]:02X}")
    flags = block[3] if block[1] >= 2 else 0
    cta = CtaBlock(
        raw=block, revision=block[1], underscan=bool(flags & 128), basic_audio=bool(flags & 64),
        ycbcr444=bool(flags & 32), ycbcr422=bool(flags & 16), native_dtds=flags & 15,
    )
    decode_cta_collection(cta, cta_records(block))

    for desc in cta_descriptors(block):
        if desc[:2] != bytes(2):
            cta.detailed_timings.append(_parse_detailed_timing(desc))

    forum, legacy = cta.hf_vsdb, cta.hdmi_vsdb
    if forum is not None:
        low, high = forum.vrr_min_hz, forum.vrr_max_hz
        cta.parse_warnings.extend(link_conflicts(
            low, high, legacy.max_tmds_clock_mhz if legacy else 0, forum.max_tmds_character_rate_mhz,
        ))
    link_cta_records((Extension(1, block, cta),))
    return cta
