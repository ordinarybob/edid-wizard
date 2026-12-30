"""Compare signal capabilities from all EDID sections with a trusted baseline.

A newly authored data block does not establish hardware support. Compare
capabilities across blocks, respecting order where it determines the effective
record. Keep alternatives such as audio profiles and adaptive ranges separate.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import islice

from ._validation_contract import (
    ValidationIssue,
    ValidationScope,
    h_rate_within_integer_bounds,
    rate_within_integer_bounds,
)
from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES
from .parser import (
    AUDIO_EXTENSION_NAMES,
    AUDIO_FORMAT_NAMES,
    CtaBlock,
    DisplayIdBlock,
    EdidData,
    ShortAudioDescriptor,
)
from .parser._common import SPEAKERS
from .parser._cta_audio import audio_extension_issue, hdmi_audio_issue, parse_audio_data_block, speaker_location_issues
from .parser._cta_vesa import display_device_issues
from .parser.base import base_declaration_issues
from .parser.cta import (
    AMD_DRM_MAX_LENGTH,
    FRL_GBPS,
    _is_microsoft_display_vsdb,
    _parse_3d_from_hdmi_vsdb,
    dynamic_hdr_issues,
)
from .parser.displayid import (
    _TIMING_TYPES,
    _VESA_OUI,
    _opaque_metadata,
    displayid_color_issues,
    displayid_timing_issue,
    displayid_version_issue,
    stereo_codes,
)
from .parser.models import (
    AmdVsdb,
    ColorimetryData,
    CtaRecord,
    DisplayDescriptor,
    DisplayDevice,
    DisplayIdAdaptiveSync,
    DisplayIdCtaRecord,
    DisplayIdEnumeratedTiming,
    DisplayIdInterfaceFeatures,
    DisplayIdRange,
    DisplayIdTiming,
    DolbyAudio,
    DolbyVisionVsdb,
    HdmiAudio,
    HdmiVsdb,
    Hdr10Plus,
    HdrDynamicMetadata,
    HdrStaticMetadata,
    HfVsdb,
    InfoFrameBlock,
    ProductInformation,
    RoomConfiguration,
    ShortVideoDescriptor,
    SpeakerLocation,
    Y420CapabilityMap,
)
from .signals import Signal, _lookup, _table_signal, drm_standard_signal, inventory, video_code
from .video_formats import VideoFormatBlock

_Record = CtaRecord | DisplayIdCtaRecord

# CTA-861-I §7.6 Table 123. The limit spans the entire EDID, including
# separate CTA collections within the same DisplayID section.
_CTA_SINGLETONS = {4: "speaker allocation", 5: "VESA display transfer characteristic"}
_CTA_EXTENDED_SINGLETONS = {
    0: "video capability", 2: "VESA display device", 5: "colorimetry", 6: "HDR static metadata",
    8: "native video resolution (NVRDB)", 13: "video format preference (VFPDB)",
    15: "4:2:0 capability map", 18: "HDMI audio", 19: "room configuration",
    33: "product information", 120: "HDMI Forum extension override", 121: "HDMI Forum sink capability",
    122: "HDMI Forum source-based tone mapping",
}
# E-EDID bytes 35–37 and VESA DMT 1.0 rev. 13. These are the base
# Established Timings bits, not the optional Established Timings III descriptor.
_ESTABLISHED_DMTS = frozenset((4, 5, 6, 8, 9, 10, 11, 15, 16, 17, 18, 36))
_CTA_DMT_VICS = {0x52: 16, 0x55: 4}

_DIGITAL_INTERFACE_NAMES = {
    0: "undefined",
    1: "DVI",
    2: "HDMI-a",
    3: "HDMI-b",
    4: "MDDI",
    5: "DisplayPort",
}
_HDMI_3D_STRUCTURE_NAMES = {
    0: "frame packing",
    1: "field alternative",
    2: "line alternative",
    3: "side-by-side (full)",
    4: "L+depth",
    5: "L+depth+graphics",
    6: "top-and-bottom",
    8: "side-by-side (half)",
}
_HF_FEATURE_BITS: dict[int, str] = {
    0x00000080: "SCDC Present",
    0x00000040: "Read Request",
    0x00000020: "Cable Status",
    0x00000010: "Color Content bpc",
    0x00000008: "Scramble <=340 Mcsc",
    0x00000004: "3D Independent View",
    0x00000002: "3D Dual View",
    0x00000001: "3D OSD Disparity",
    0x00000800: "UHD VIC",
    0x00800000: "FAPA End Extended",
    0x00400000: "QMS",
    0x00100000: "CinemaVRR",
    0x00080000: "Negative MVRR",
    0x00040000: "FVA",
    0x00020000: "ALLM",
    0x00010000: "FAPA",
    0x20000000: "QMS-TFRmax",
    0x10000000: "QMS-TFRmin",
}
_HDMI_CONTENT_BITS: dict[int, str] = {
    0x0080: "Supports_AI",
    0x0001: "Dual-link DVI",
    0x0100: "Content type Graphics",
    0x0200: "Content type Photo",
    0x0400: "Content type Cinema",
    0x0800: "Content type Game",
}
_COLORIMETRY_BITS = (
    "xvYCC601", "xvYCC709", "sYCC601", "opYCC601", "opRGB", "BT.2020 cYCC", "BT.2020 YCC", "BT.2020 RGB",
    "MD0", "MD1", "MD2", "MD3", "Default RGB", "sRGB", "ICtCp", "DCI-P3",
)
_HDR_BITS: dict[int, str] = {
    0x0001: "Traditional SDR EOTF",
    0x0002: "Traditional HDR EOTF",
    0x0004: "PQ (ST 2084) EOTF",
    0x0008: "HLG EOTF",
    0x0100: "Static Metadata Type 1",
}
_DISPLAY_PM_BITS: dict[int, str] = {
    0x80: "DPMS Standby",
    0x40: "DPMS Suspend",
    0x20: "DPMS Active-Off",
}
_ANALOG_SYNC_BITS: dict[int, str] = {
    0x08: "separate sync",
    0x04: "composite sync",
    0x02: "sync-on-green",
    0x01: "serration",
}
_BASE_COLOR_BITS: dict[int, str] = {
    0x08: "YCbCr 4:4:4",
    0x10: "YCbCr 4:2:2",
}
_CTA_HEADER_BITS: dict[int, str] = {
    0x40: "Basic Audio",
    0x20: "YCbCr 4:4:4",
    0x10: "YCbCr 4:2:2",
}
_DID_PANEL_BITS: dict[int, str] = {
    0x80: "deinterlacing",
    0x40: "backlight control",
    0x20: "separate audio input",
    0x10: "audio supported",
    0x08: "fixed pixel format",
    0x04: "aspect-ratio-preserving scaling",
    0x02: "gamma in display params",
    0x01: "dithering",
}


def _vic_text(vic: int) -> str:
    mode = CTA_MODES.get(vic)
    if mode is None:
        return f"CTA VIC {vic}"
    scan = "i" if mode.interlaced else "p"
    return f"CTA VIC {vic} ({mode.width}×{mode.height}{scan} {mode.refresh_hz:g} Hz)"


def _oui_text(data: bytes) -> str:
    if len(data) < 3:
        return data.hex(" ")
    return f"{data[2]:02X}-{data[1]:02X}-{data[0]:02X}"


def _bit_names(bits: int, table: dict[int, str] | tuple[str, ...]) -> list[str]:
    names: list[str] = []
    if isinstance(table, dict):
        for mask, label in table.items():
            if bits & mask:
                names.append(label)
                bits &= ~mask
    else:
        for index, label in enumerate(table):
            mask = 1 << index
            if bits & mask:
                names.append(label)
                bits &= ~mask
    bit = 0
    while bits:
        if bits & 1:
            names.append(f"bit {bit}")
        bits >>= 1
        bit += 1
    return names


def _decode_flag_diff(name: str, added: int, old_bits: int, new_bits: int) -> str:
    if name in ("DisplayID input depth", "DisplayID native depth"):
        old_depth = old_bits.bit_length()
        new_depth = new_bits.bit_length()
        return f"{name} ({new_depth}-bit requested, original advertises {old_depth or 'unspecified'}-bit)"
    if name == "HDMI Forum features":
        labels = _bit_names(added, _HF_FEATURE_BITS)
        return f"HDMI Forum features: {', '.join(labels)} (not advertised by original display)"
    if name == "HDMI Forum support":
        return "HDMI Forum support optional capability bytes (original display omits bytes beyond the header)"
    if name == "HDMI content and interface":
        labels = _bit_names(added, _HDMI_CONTENT_BITS)
        return f"HDMI content/interface flag(s) {', '.join(labels)}"
    if name == "HDMI 3D support":
        return "HDMI 3D Present flag"
    if "speaker allocation" in name:
        labels = _bit_names(added, tuple(s.upper() for s in SPEAKERS))
        return f"{name}: {', '.join(labels)}"
    if name.startswith("colorimetry"):
        labels = _bit_names(added, _COLORIMETRY_BITS)
        return f"{name}: {', '.join(labels)}"
    if name.startswith("HDR transfer functions or metadata"):
        labels = _bit_names(added, _HDR_BITS)
        return f"{name}: {', '.join(labels)}"
    if name.startswith("selectable ") and "quantization" in name:
        table = {0x80: "QY (YCbCr selectable quantization)", 0x40: "QS (RGB selectable quantization)"}
        labels = _bit_names(added, table)
        return f"{name}: {', '.join(labels)}"
    if name == "display power management":
        return f"display power management: {', '.join(_bit_names(added, _DISPLAY_PM_BITS))}"
    if name == "analog synchronization":
        return f"analog synchronization: {', '.join(_bit_names(added, _ANALOG_SYNC_BITS))}"
    if name == "DFP compatibility":
        return "DFP 1.x compatibility flag"
    if name == "base color formats":
        return f"base color formats: {', '.join(_bit_names(added, _BASE_COLOR_BITS))}"
    if name == "CTA audio or color formats":
        return f"CTA audio or color formats ({', '.join(_bit_names(added, _CTA_HEADER_BITS))})"
    if name == "DisplayID panel features":
        return f"DisplayID panel features: {', '.join(_bit_names(added, _DID_PANEL_BITS))}"
    return f"{name} (new bits 0x{added:X})"


def _audio_codec_name(sad: ShortAudioDescriptor) -> str:
    if sad.format_code == 15 and sad.format_code_extension is not None:
        ext_name = AUDIO_EXTENSION_NAMES.get(sad.format_code_extension, f"extension {sad.format_code_extension}")
        return f"{ext_name} (format 15, extension {sad.format_code_extension})"
    name = AUDIO_FORMAT_NAMES.get(sad.format_code, f"format {sad.format_code}")
    return f"{name} (format {sad.format_code})"


def _audio_exceed_reason(descriptor: ShortAudioDescriptor, originals: list[ShortAudioDescriptor]) -> str:
    same = [
        source
        for source in originals
        if (source.format_code, source.format_code_extension)
        == (descriptor.format_code, descriptor.format_code_extension)
    ]
    if not same:
        return "codec is absent from the original display"
    reasons: list[str] = []
    if descriptor.max_channels and all((s.max_channels or 0) < descriptor.max_channels for s in same):
        best = max((s.max_channels or 0) for s in same)
        reasons.append(f"channels {descriptor.max_channels} > original {best}")
    if descriptor.max_bitrate_kbps and all((s.max_bitrate_kbps or 0) < descriptor.max_bitrate_kbps for s in same):
        best = max((s.max_bitrate_kbps or 0) for s in same)
        reasons.append(f"max bitrate {descriptor.max_bitrate_kbps} kbps > original {best} kbps")
    new_rates = set(descriptor.sample_rates_khz)
    if new_rates and all(not new_rates.issubset(s.sample_rates_khz) for s in same):
        extra = sorted(new_rates - set().union(*(s.sample_rates_khz for s in same)))
        if extra:
            reasons.append(f"sample rate(s) {', '.join(f'{r:g} kHz' for r in extra)} not advertised")
    new_depths = set(descriptor.bit_depths)
    if new_depths and all(not new_depths.issubset(s.bit_depths) for s in same):
        extra_d = sorted(new_depths - set().union(*(s.bit_depths for s in same)))
        if extra_d:
            reasons.append(f"bit depth(s) {', '.join(f'{d}-bit' for d in extra_d)} not advertised")
    if descriptor.profile is not None and all(s.profile != descriptor.profile for s in same):
        reasons.append(f"profile {descriptor.profile} differs from original")
    if descriptor.level is not None and all(s.level != descriptor.level for s in same):
        reasons.append(f"level {descriptor.level} exceeds or differs from original")
    if not reasons:
        reasons.append("format flags or combination differ from the original descriptor")
    return "; ".join(reasons)


def _singleton_name(row: _Record) -> str | None:
    if row.tag == 7:
        name = _CTA_EXTENDED_SINGLETONS.get(row.payload[0])
        if name or row.payload[0] not in (1, 17):
            return name
    elif row.tag != 3:
        return _CTA_SINGLETONS.get(row.tag)

    # CTA-861-I section 7.6, text following Table 123. Different services
    # and versions can have distinct secondary identifiers under one OUI.
    value = row.decoded
    if isinstance(value, HdmiVsdb):
        return "HDMI vendor-specific"
    if isinstance(value, HfVsdb):
        return f"HDMI Forum vendor-specific version {value.version}"
    if isinstance(value, AmdVsdb) and value.version <= 3:
        return f"AMD vendor-specific version {value.version}"
    if isinstance(value, DolbyVisionVsdb) and value.profile is not None:
        return f"Dolby Vision version {value.version}"
    if isinstance(value, DolbyAudio):
        return f"Dolby audio version {value.version}"
    if isinstance(value, Hdr10Plus):
        return f"HDR10+ version {value.application_version}"
    # Identical records necessarily repeat any private identifier. A common
    # OUI alone does not establish a duplicate when the layouts are unknown.
    return f"vendor-specific tag {row.tag} OUI {_oui_text(row.payload)} ({row.payload.hex(' ')})"


def _cta_timing_issues(row: _Record, document: EdidData) -> Iterator[str]:
    """CTA-861-I §7.5.17.1–3 as amended by CTA-861.7, pp. 5–6."""
    base = document.base
    p = row.payload
    if len(p) < 2 or p[0] not in (0x22, 0x23, 0x2A):
        return
    tag, flags = p[:2]
    if issue := displayid_timing_issue(tag, flags, cta=True):
        if tag == 0x22 and flags & 8:
            dims = ""
            if isinstance(row.decoded, list) and row.decoded:
                first = row.decoded[0]
                if isinstance(first, DisplayIdTiming):
                    dims = f" ({first.h_active}×{first.v_active}@{first.pixel_clock_khz}kHz)"
            yield (
                f"CTA Type VII reserves the DisplayID DSC pass-through flag{dims}. "
                "Clear DSC pass-through on this CTA Type VII timing."
            )
        else:
            yield f"CTA timing block: {issue}"
        if tag == 0x23:
            return
    if not isinstance(row.decoded, list):
        return
    for t in row.decoded:
        if isinstance(t, DisplayIdTiming):
            if t.interlaced:
                yield "CTA Type VII requires progressive timing"
            if t.aspect_code > 8 or t.stereo == 3:
                yield "Reserved CTA Type VII aspect ratio or stereo code"
            # D3.20: nested DisplayID 0x81 collections cannot hold 18-byte DTDs,
            # and non-square/wide aspect codes (64:27, 256:135, undefined) cannot
            # be represented faithfully in a DTD without aspect metadata.
            if (not isinstance(row, DisplayIdCtaRecord) and t.aspect_code <= 5
                    and not t.interlaced and not t.stereo and t.pixel_clock_khz <= 655350
                    and t.pixel_clock_khz % 10 == 0
                    and max(t.h_active, t.h_blank, t.v_active, t.v_blank) <= 4095
                    and max(t.h_front_porch, t.h_sync_width) <= 1023
                    and max(t.v_front_porch, t.v_sync_width) <= 63):
                yield (f"CTA Type VII {t.h_active}×{t.v_active} at {t.pixel_clock_khz} kHz "
                       "fits in an 18-byte detailed timing")
        elif isinstance(t, DisplayIdEnumeratedTiming) and tag == 0x23 and t.code is not None:
            code = t.code
            pair = DMT_STANDARD_CODES.get(code)
            start = 2 + 2 * t.slot
            if flags & 8 and p[start:start + 2] != pair:
                yield (
                    f"CTA Type VIII stores DMT {code} in a 2-byte zero-extended ID "
                    "instead of its Standard Timing pair"
                )
            if code in _ESTABLISHED_DMTS:
                yield f"Use the base Established Timings bit for DMT {code} instead of CTA Type VIII"
            elif code in _CTA_DMT_VICS:
                yield f"Use CTA VIC {_CTA_DMT_VICS[code]} for DMT {code} instead of CTA Type VIII"
            # Aspect bits 00 encode 1:1 through EDID 1.2. The DMT pair
            # assumes 16:10 and would advertise a different timing there.
            elif (pair is not None and (base.edid_revision >= 3 or pair[1] & 0xC0)
                  and any(base.raw[i:i + 2] in (b"\0\0", b"\1\1") for i in range(38, 54, 2))):
                expected = _table_signal(DMT_MODES[code])
                if drm_standard_signal(document, expected) != expected:
                    yield (f"CTA Type VIII DMT {code} has an available base Standard Timing slot, "
                           "but Linux may select a different timing there. Check an explicit detailed timing.")
                else:
                    yield f"Use an available base Standard Timing slot for DMT {code} before CTA Type VIII"
        elif isinstance(t, DisplayIdEnumeratedTiming) and tag == 0x2A and t.stereo == 3:
            yield "Reserved CTA Type X stereo code"


def _rows(edid: EdidData, *, supported_only: bool = False) -> Iterator[_Record]:
    """Keep the raw order for driver projections. Only revision zero defines DisplayID 81h."""
    for ext in edid.extensions:
        if isinstance(ext.decoded, CtaBlock):
            yield from ext.decoded.records
        elif isinstance(ext.decoded, DisplayIdBlock):
            for child in ext.decoded.nested_cta_records:
                if not supported_only or ext.decoded.data_blocks[child.record_index].revision == 0:
                    yield child


def _svds(rows: list[_Record], limit: int) -> list[int]:
    return list(islice((video_code(v) for row in rows if row.tag == 2 for v in row.payload), limit))


def drm_reads_vdb(edid: EdidData) -> bool:
    """Linux update_display_info populates the CTA VIC index only for digital EDID 1.3+."""
    return edid.base.edid_revision >= 3 and bool(edid.raw[20] & 128)


def drm_mso(edid: EdidData) -> tuple[int, int]:
    """MSO stream count and pixel overlap seen by DRM, independent of DPCD link count."""
    if edid.base.edid_revision < 4 or not edid.raw[20] & 128:
        return 0, 0
    streams = overlap = 0
    for ext in edid.extensions:
        if not isinstance(ext.decoded, DisplayIdBlock):
            continue
        for record in ext.decoded.data_blocks:
            data = record.payload
            # drm_parse_vesa_mso_data ignores other lengths and overwrites
            # the result on each matching block, including disabled MSO.
            if record.tag == 0x7E and len(data) == 5 and data.startswith(_VESA_OUI):
                mode = data[4] >> 5 & 3
                streams = (0, 2, 4, 0)[mode]
                overlap = min(data[4] & 15, 8) if streams else 0
    return streams, overlap


def _drm_non_desktop(edid: EdidData) -> bool:
    """EDID declarations read by Linux update_display_info, before device quirks."""
    if not drm_reads_vdb(edid):
        return False
    first: DisplayIdBlock | None = None
    iterable = False
    for ext in edid.extensions:
        block = ext.decoded
        rows: list[CtaRecord] | list[DisplayIdCtaRecord]
        if isinstance(block, CtaBlock) and block.revision >= 3:
            rows = block.records
        elif isinstance(block, DisplayIdBlock):
            rows = block.nested_cta_records
            # __displayid_iter_next saves the first header but needs one
            # in-bounds block in any section, including three zero fill bytes.
            if first is None:
                first = block
            if block.raw[2] >= 3 + block.raw[7]:
                iterable = True
        else:
            continue
        for row in rows:
            p = row.payload
            if row.tag == 3 and _is_microsoft_display_vsdb(p) and (p[3] < 3 or not p[4] & 0x40):
                return True
    return iterable and first is not None and first.raw[1] == 0x20 and first.product_type in (7, 8)


def _drm_order(rows: Iterable[_Record]) -> list[_Record]:
    # Linux __cea_db_iter_next visits physical CTA before DisplayID wrappers.
    return sorted(rows, key=lambda r: isinstance(r, DisplayIdCtaRecord))


def drm_eld_audio(edid: EdidData) -> tuple[int | None, list[int]]:
    """Last nonempty speaker byte and distinct LPCM maxima among the first 15 ELD descriptors."""
    speaker = None
    remaining = 15
    channels: set[int] = set()
    for row in _drm_order(_rows(edid)):
        if row.tag == 4 and row.payload:
            speaker = row.payload[0] & 0x7F
        elif row.tag == 1 and remaining:
            count = min(remaining, len(row.payload) // 3)
            for index in range(count):
                sad = row.payload[index * 3]
                if sad >> 3 == 1:
                    channels.add((sad & 7) + 1)
            remaining -= count
    return speaker, sorted(channels)


def drm_420_vics(edid: EdidData) -> set[int]:
    """Optional 4:2:0 for regular CTA VICs in the Linux 64-bit map."""
    if not drm_reads_vdb(edid):
        return set()
    rows = _drm_order(_rows(edid))
    return _drm_420_modes(rows, _svds(rows, 64))


def _drm_420_modes(rows: list[_Record], vics: list[int]) -> set[int]:
    """Linux parse_cta_y420cmdb replaces the previous 64-bit map on each visit."""
    mapping = next((r.decoded for r in reversed(rows) if isinstance(r.decoded, Y420CapabilityMap)), None)
    if mapping is None:
        return set()
    if mapping.all_modes:
        return set(vics)
    return {vics[i] for i in mapping.svd_indices if i < len(vics)}


def _audio_issue(sad: ShortAudioDescriptor) -> str | None:
    """CTA-861-I §7.5.2. Keep bytes outside the decoded profile visible to comparison."""
    code, ext = sad.format_code, sad.format_code_extension
    raw = sad.raw.hex(" ")
    if code == 0 or (code == 15 and ext not in AUDIO_EXTENSION_NAMES):
        label = "format 0" if ext is None else f"extension {ext}"
        return f"Unsupported CTA audio {label} in descriptor {raw}"
    control, rates, info = sad.raw
    # Only LPCM 3D uses the two high bits for a larger channel count.
    if ((ext != 13 and (control | rates) & 0x80) or (ext in (12, 14) and control & 7)
            or (code in (1, 14) and info & 0xF8)):
        return f"Reserved CTA audio bits in descriptor {raw}"
    if ext is not None and (issue := audio_extension_issue(ext, control, rates, info)):
        return f"{issue} in CTA audio descriptor {raw}"
    return None


def _base_descriptor_issues(document: EdidData) -> Iterator[str]:
    """E-EDID A1 §3.10 and A2 tables 3.14 and 3.20. Only base slots count."""
    base = document.base
    revision, flags = base.edid_revision, base.raw[24]
    if (revision >= 3 or flags & 2) and base.raw[54:56] == b"\0\0":
        # A misplaced timing and an absent timing are distinct inherited defects.
        # Removing the last misplaced DTD must still require an offline draft.
        if base.detailed_timings:
            yield "The preferred detailed timing is misplaced. Move it to the first base descriptor."
        else:
            yield "The first base descriptor must specify the preferred detailed timing."
    if revision == 3:
        if not flags & 2:
            yield "EDID 1.3 requires the preferred timing flag."
        if not any(
            isinstance(d, DisplayDescriptor) and d.raw[:5] == b"\0\0\0\xfc\0" and d.text
            for d in base.descriptors
        ):
            yield "EDID 1.3 requires a monitor name descriptor."
    if (revision == 3 or (revision == 4 and flags & 1)) and base.display_range_limits is None:
        yield "The EDID revision or continuous frequency flag requires display range limits in the base block."

    yield from base_declaration_issues(document)


def _has_hdmi(document: EdidData, *, include_embedded: bool) -> bool:
    """Recognize HDMI-A/B in EDID 1.4 or DisplayID 1.x 0Fh, or a legacy HDMI VSDB."""
    if document.base.edid_revision >= 4 and document.raw[20] & 0x8F in (0x82, 0x83):
        return True
    for ext in document.extensions:
        block = ext.decoded
        if isinstance(block, CtaBlock) and block.hdmi_vsdb is not None:
            return True
        if isinstance(block, DisplayIdBlock):
            if any(interface.interface_code in (7, 8) for interface in block.interfaces):
                return True
            if include_embedded and any(isinstance(row.decoded, HdmiVsdb) for row in block.nested_cta_records):
                return True
    return False


def hdmi_sink_profile(document: EdidData) -> bool:
    """A nested vendor record alone cannot establish the physical HDMI layout."""
    return not _has_displayport(document) and _has_hdmi(document, include_embedded=False)


def hdmi_tmds_advice(block: CtaBlock) -> str | None:
    """Check the two advertised TMDS limits without guessing the sink edition."""
    legacy, forum = block.hdmi_vsdb, block.hf_vsdb
    if not legacy or not forum or forum.version != 1:
        return None
    clock = legacy.max_tmds_clock_mhz
    rate = forum.max_tmds_character_rate_mhz
    if not (345 <= rate <= 600 and clock < 340):
        return None
    limit = f"{clock} MHz" if clock else "unspecified"
    return (
        f"The legacy HDMI TMDS clock is {limit}. The {rate} Mcsc Forum rate covers only rates above 340 Mcsc. "
        "Some sources may skip modes up to 340 MHz. Check the display before changing either limit."
    )


def _hdmi_audio(document: EdidData, original: EdidData | None = None) -> bool:
    """Audio spans all CTA collections. Activation must still satisfy the original HDMI sink."""
    return _has_hdmi(document, include_embedded=True) or (
        original is not None and _has_hdmi(original, include_embedded=True)
    )


def _hdmi_displayid_issues(document: EdidData) -> Iterator[str]:
    """Apply the editor’s HDMI layout profile to physical DisplayID extensions."""
    from .layout import extension_override

    count = extension_override(document.raw) or 0
    last_cta = max((e.index for e in document.extensions if e.tag == 2), default=0)
    for ext in document.extensions:
        if ext.tag != 0x70:
            continue
        if ext.index < last_cta:
            yield (
                f"Extension {ext.index}: HDMI DisplayID extensions must follow all CTA extensions "
                f"(move after CTA extension {last_cta})"
            )
        if ext.index <= count:
            continue
        # A map lists only the next 126 tags. Its last byte is the checksum.
        mapping = document.extension(1 if ext.index <= 127 else 128)
        offset = ext.index - mapping.index
        if mapping.tag != 0xF0 or not 1 <= offset <= 126 or mapping.raw[offset] != ext.tag:
            yield (
                f"Extension {ext.index}: HDMI DisplayID extension must be counted by HF-EEODB "
                "or listed in a block map"
            )


def _speaker_issues(audio: list[ShortAudioDescriptor], mask: int, *, hdmi: bool) -> Iterator[str]:
    """CTA-861-I sections 7.5.3 and 7.6. Later SADBs cannot supply missing positions."""
    if mask & 0x7FFFF:
        return
    if any((sad.format_code == 1 or sad.format_code_extension == 13) and (sad.max_channels or 0) > 2
           for sad in audio):
        yield "Multichannel LPCM requires a nonempty first Speaker Allocation Data Block"
    if hdmi and any(sad.format_code == 9 and (sad.max_channels or 0) > 2 for sad in audio):
        yield "HDMI multichannel One Bit Audio requires a nonempty first Speaker Allocation Data Block"


def _room_channels(room: RoomConfiguration) -> int:
    """CTA-861.7 §7.5.15 and Annex V, example 5. Either layout can require more channels."""
    active = room.speaker_count if room.has_locations else None
    mask = room.speaker_mask & 0x7FFFF
    if mask & 0x40:  # Legacy RLC/RRC denotes the same pair as BL/BR.
        mask = (mask & ~0x40) | 0x08
    # CTA-861-I Table 104. Each paired position in SPM1–3 contributes one extra channel.
    pairs = 0x05_C9_A9
    return max(active or 0, mask.bit_count() + (mask & pairs).bit_count())


def _room_audio_limits(document: EdidData) -> tuple[RoomConfiguration | None, int]:
    """One LPCM 3D SAD must cover the room. Separate alternatives cannot be added."""
    room = next((r.decoded for r in _rows(document) if isinstance(r.decoded, RoomConfiguration)), None)
    if room is None:
        return None, 0
    available = max((
        sad.max_channels or 0 for row in _rows(document) if row.tag == 1 and isinstance(row.decoded, list)
        for sad in row.decoded if sad.format_code_extension == 13
    ), default=0)
    return room, available


def _room_audio_issues(document: EdidData, original: EdidData | None) -> Iterator[str]:
    room, available = _room_audio_limits(document)
    if room is None:
        return
    if not room.has_locations and room.speaker_count is not None:
        yield (
            f"Speaker configuration declares a count of {room.speaker_count} without speaker locations. "
            "Clear Speaker Count to use the speaker mask alone."
        )
    needed = _room_channels(room)
    if available and needed <= available:
        return
    if original is not None:
        # An inherited mismatch may be partially repaired without widening either side.
        prior, old_limit = _room_audio_limits(original)
        if prior and needed <= _room_channels(prior) and available >= old_limit:
            return
    if not needed:
        yield "No LPCM 3D audio descriptor is present. Supply one or remove the empty room configuration."
        return
    count = "1 channel" if needed == 1 else f"{needed} channels"
    support = (
        f"The largest LPCM 3D descriptor supports {available}." if available
        else "No LPCM 3D audio descriptor is present."
    )
    yield (
        f"The room speaker allocation requires {count}. {support} "
        "Reduce the speaker layout or supply one matching LPCM 3D descriptor."
    )


def _displayid_identity_issues(sections: list[DisplayIdBlock]) -> Iterator[str]:
    """DisplayID 2.1a §4.1. Count faults across the 2.x chain, independent of any 1.x identity."""
    chain = [section for section in sections if section.version_major == 2]
    if not chain or displayid_version_issue(chain[0].raw[1]):
        return
    first = chain[0]
    seen = False
    for section in chain:
        for index, row in enumerate(section.data_blocks):
            if row.tag != 0x20:
                continue
            if seen:
                yield "The DisplayID 2.x chain contains more than one product identification record."
            if section is not first or index:
                yield "DisplayID product identification belongs first in the initial 2.x section."
            seen = True
    # One leading identity covers the whole chain, including continuations.
    if first.product_identity is None:
        if first.product_type in range(2, 9) and any(
            row.tag == 0x7E and not row.payload.startswith(_VESA_OUI) for s in chain for row in s.data_blocks
        ):
            yield "A non-VESA vendor block requires a DisplayID product identification record."
        # An unknown revision can hide tile details, not the presence of the tile tag.
        if any(row.tag == 0x28 for s in chain for row in s.data_blocks):
            yield "A tiled DisplayID layout requires a product identification record."


def _has_displayport(document: EdidData) -> bool:
    if document.base.edid_revision >= 4 and document.raw[20] & 0x8F == 0x85:
        return True
    return any(
        e.decoded.displayport or any(i.interface_code == 10 for i in e.decoded.interfaces)
        for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)
    )


def _displayport_issues(document: EdidData, original: EdidData | None, *, activation: bool) -> Iterator[str]:
    """DisplayID 2.1a Table 4-17. A DP receiver needs a usable DSC target."""
    blocks = [e.decoded for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)]
    # DisplayID 2.0 E9 lists integer zero but gives no meaning to a nonzero
    # fraction in that case. Compare the whole record, even without a Type VII timing.
    for block in blocks:
        for row in block.data_blocks:
            data = row.payload
            if (row.tag == 0x7E and not row.revision and len(data) == 7 and data.startswith(_VESA_OUI)
                    and data[5] == 0 and 0 < data[6] <= 15):
                yield (f"Unresolved DisplayPort DSC target in VESA record {data.hex(' ')}. "
                       "Keep the original bytes or repair the target before export or activation.")
    if not any(t.dsc_passthrough for block in blocks for t in block.timings):
        return
    if not (_has_displayport(document) or original is not None and _has_displayport(original)):
        return
    targets = {p.dsc_target_bpp for block in blocks for p in block.displayport if p.dsc_target_bpp is not None}
    if not targets:
        yield "DisplayPort Type VII DSC pass-through needs a VESA organization block with a DSC target"
    elif len(targets) > 1:
        yield "Conflicting DisplayPort Type VII DSC pass-through targets"
    elif activation and original is not None:
        target, = targets
        if not any(
            port.dsc_target_bpp == target
            for ext in original.extensions if isinstance(ext.decoded, DisplayIdBlock)
            for port in ext.decoded.displayport
        ):
            prior_targets = sorted({
                port.dsc_target_bpp
                for ext in original.extensions if isinstance(ext.decoded, DisplayIdBlock)
                for port in ext.decoded.displayport
                if port.dsc_target_bpp is not None
            })
            prior_text = ", ".join(f"{value:g} bpp" for value in prior_targets) or "none"
            yield (
                f"Original display does not advertise the DisplayPort DSC target of {target:g} bits per pixel "
                f"(original target: {prior_text}). Restore the original target or save as an offline draft."
            )


@dataclass
class StereoInterfaces:
    """DisplayID Table 4-31 selectors, resolved across a section chain."""
    marked: set[int] = field(default_factory=set)
    all_timings: set[int] = field(default_factory=set)
    listed: set[Signal] = field(default_factory=set)


def cta_420_vics(document: EdidData) -> set[int]:
    """The declaring record and the map covering it must both have known layouts."""
    # link_cta_records has already assigned physical slots across all SVDs.
    # Dropping a slot or promoting a later duplicate map would shift the evidence.
    first = next((r for r in _rows(document) if isinstance(r.decoded, Y420CapabilityMap)), None)
    trusted = list(_rows(document, supported_only=True))
    mapped = first is not None and any(row is first for row in trusted)
    return {
        item.vic for row in trusted if (row.tag != 2 or mapped) and isinstance(row.decoded, list)
        for item in row.decoded
        if isinstance(item, ShortVideoDescriptor) and item.y420_capable and item.vic in CTA_MODES
    }


def displayid_420_limit(sections: Iterable[DisplayIdBlock]) -> tuple[bool, int | None]:
    """Presence of 26h and its lowest 4:2:0 clock. A zero floor still honors CTA restrictions."""
    features = [
        i for section in sections if section.version_major == 2 for i in section.interfaces
        if section.data_blocks[i.record_index].tag == 0x26
    ]
    return bool(features), min((i.minimum_420_khz or 0 for i in features if i.ycbcr420), default=None)


def stereo_interfaces(sections: list[DisplayIdBlock]) -> StereoInterfaces:
    methods = StereoInterfaces()
    for section in sections:
        version = section.version_major
        for row in section.data_blocks:
            header = row.revision & 0x3F
            selector = row.revision >> 6
            if version == 2 and row.tag == 0x27 and header == 0:
                try:
                    codes = stereo_codes(row.payload, row.revision)
                except ValueError:
                    continue  # The parser reports the malformed record separately.
                if selector in (1, 3):
                    for family, code in codes:
                        try:
                            methods.listed.add(replace(_lookup(family, code), nominal_hz=None))
                        except ValueError:
                            continue  # A future code cannot prove a known signal.
                    continue
            elif not (version == 1 and row.tag == 0x10 and header in (0, 1)
                      and len(row.payload) >= 2 and 0 < row.payload[0] < len(row.payload)):
                continue
            methods.marked.add(version)
            if selector == 2:
                methods.all_timings.add(version)
    return methods


def _stereo_issues(document: EdidData, sections: list[DisplayIdBlock]) -> Iterator[str]:
    # DisplayID 2.1a Table 3-1. An unrelated list of timing codes cannot
    # stand in for the method that actually covers an explicit stereo mode.
    methods = stereo_interfaces(sections)
    if not any(section.version_major not in methods.marked and (
        any(t.stereo in (1, 2) for t in section.timings)
        or any(t.stereo in (1, 2) for t in section.enumerated_timings)
    ) for section in sections):
        return
    versions = {e.index: e.decoded.version_major for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)}
    for mode in inventory(document).supported():
        if not mode.displayid_stereo or not mode.source.startswith("DisplayID "):
            continue  # Embedded CTA records keep their own timing semantics.
        version = versions[mode.block]
        if version in methods.marked:
            continue
        for signal in mode.signals():
            if version == 2 and replace(signal, nominal_hz=None) in methods.listed:
                continue
            yield (
                f"DisplayID {version}.x declares stereo code {mode.displayid_stereo} for "
                f"{signal.label} at {signal.pixel_clock_khz} kHz without a stereo display interface record."
            )


def cid_manufacturer(document: EdidData) -> str:
    """Resolve the CID placeholder using CTA-861.7 §7.5.20 or DisplayID 2.1a §4.1."""
    companies = set()
    for ext in document.extensions:
        section = ext.decoded
        if not isinstance(section, DisplayIdBlock) or section.version_major != 2:
            continue
        # The inspection parser retains the first identity even if a later one is malformed.
        if sum(row.tag == 0x20 and not _opaque_metadata(row.tag, row.revision) for row in section.data_blocks) > 1:
            raise ValueError("Multiple DisplayID product identities cannot identify a CID manufacturer")
        if section.product_identity is not None:
            companies.add(section.product_identity.manufacturer)
    product = document.product_information
    if product is not None and product.identifier is not None:
        companies.add(product.identifier)
    if not companies:
        raise ValueError(
            "CID requires a three-byte manufacturer ID in CTA product information "
            "or DisplayID 2.x product identification"
        )
    # A later PIDB cannot replace a truncated first one or name a different manufacturer.
    companies.update(
        row.decoded.identifier for row in _rows(document)
        if isinstance(row.decoded, ProductInformation) and row.decoded.identifier is not None
    )
    if len(companies) != 1:
        listed = ", ".join(sorted(companies))
        raise ValueError(
            f"Conflicting CID manufacturer identifiers ({listed}). "
            "Make CTA Product Information and DisplayID 2.x product identification agree on one manufacturer ID."
        )
    return next(iter(companies))


def check_cid_match(original: EdidData, final: EdidData) -> None:
    """After checking the base, verify the manufacturer for operations on the same display."""
    if original.base.manufacturer_id == "CID" and cid_manufacturer(original) != cid_manufacturer(final):
        raise ValueError("CID manufacturer differs from the target")


def declaration_issues(
    document: EdidData, *, original: EdidData | None = None, activation: bool = False,
) -> list[str]:
    """Check cross-record relationships, including embedded CTA collections."""
    errors = list(_base_descriptor_issues(document))
    errors.extend(_displayport_issues(document, original, activation=activation))
    sections = [e.decoded for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)]
    errors.extend(_displayid_identity_issues(sections))
    prior = (e.decoded for e in original.extensions if isinstance(e.decoded, DisplayIdBlock)) if original else ()
    errors.extend(displayid_color_issues(sections, original=prior))
    errors.extend(_stereo_issues(document, sections))
    y420_vics = cta_420_vics(document)
    # DisplayID 2.1a Table 4-26 and section 4.5.2.
    if sections and y420_vics:
        for section in sections:
            for interface in section.interfaces:
                if rate := interface.minimum_420_khz:
                    errors.append(
                        f"DisplayID 4:2:0 minimum pixel rate {rate} kHz (DisplayID 0x26 interface) must be zero "
                        "when CTA restricts 4:2:0 timings (set minimum_420_khz to 0 first)"
                    )
    seen: set[str] = set()
    # Check the entire room across physical CTA and embedded collections.
    assigned: set[tuple[int, tuple[float, float, float] | None]] = set()
    audio: list[ShortAudioDescriptor] = []
    first_mask: int | None = None
    ictcp = False
    pq_or_hlg: bool | None = None
    first_cta = next((e.index for e in document.extensions if e.tag == 2), None)
    for ext in document.extensions:
        block = ext.decoded
        rows: list[CtaRecord] | list[DisplayIdCtaRecord]
        if isinstance(block, CtaBlock):
            rows = block.records
        elif isinstance(block, DisplayIdBlock):
            rows = block.nested_cta_records
            # DisplayID 2.1a §4.9 allows multiple ranges in a single block.
            # Count the blocks across the entire document, even opaque ones.
            for record in block.data_blocks:
                if record.tag != 0x2B:
                    continue
                if "adaptive sync" in seen:
                    errors.append("Duplicate DisplayID adaptive sync block")
                seen.add("adaptive sync")
                if record.revision:
                    errors.append(f"Reserved DisplayID adaptive sync header 0x{record.revision:02X}")
            for span in block.timing_ranges:
                entry = block.data_blocks[span.record_index]
                if entry.tag == 0x25:
                    # Table 4-24 assigns bits 1:0 to maximum refresh only in revision 1.
                    reserved = span.flags & (0x7F if entry.revision == 0 else 0x7C)
                    for bit in range(7):
                        if reserved & (1 << bit):
                            errors.append(f"Reserved DisplayID dynamic range payload byte 8 bit {bit} must be zero")
                if (span.min_clock_khz > span.max_clock_khz or span.min_hz > span.max_hz
                        or (span.min_h_khz or 0) > (span.max_h_khz or 0)):
                    errors.append("Invalid DisplayID timing range")
            for band in block.adaptive_sync:
                # Table 4-52 permits a zero base minimum. Keep reserved bits
                # only on an unchanged descriptor, irrespective of its offset.
                raw = block.raw[band.offset:band.offset + 6]
                if raw[0] & 0xC0 or raw[4] & 0xFC:
                    errors.append(f"Reserved DisplayID adaptive sync bits in descriptor {raw.hex(' ')}")
        else:
            continue
        previous: _Record | None = None
        for row in rows:
            value = row.decoded
            if name := _singleton_name(row):
                if name in seen:
                    errors.append(f"Duplicate CTA {name} data block")
                seen.add(name)
            if row.tag == 7:
                errors.extend(_cta_timing_issues(row, document))
            if isinstance(value, DisplayDevice):
                errors.extend(display_device_issues(row.payload[1:], value))
            if isinstance(value, ProductInformation) and value.issue:
                errors.append(f"{value.issue} in PIDB {row.payload.hex(' ')}")
            if isinstance(value, HdrDynamicMetadata):
                errors.extend(dynamic_hdr_issues(value))
            if isinstance(value, ColorimetryData):
                ictcp |= value.ictcp
            if isinstance(value, HdrStaticMetadata):
                if pq_or_hlg is None:  # CTA-861-I §7.6 ignores additional instances.
                    pq_or_hlg = value.eotf_pq or value.eotf_hlg
                # CTA-861-I Tables 96–98. Compare each bit independently so
                # a source can keep or clear an inherited reservation.
                for offset, first, kind in ((1, 4, "transfer function"), (2, 1, "static metadata")):
                    for bit in range(first, 8):
                        if row.payload[offset] & (1 << bit):
                            errors.append(f"Reserved HDR {kind} bit {bit} must be zero")
            if row.tag == 7 and row.payload[0] == 13:
                # A native indication can share a preference's SVR. Only a
                # repeated position in the same priority list is redundant.
                for ref, count in Counter(row.payload[1:]).items():
                    errors.extend([f"Repeated short video reference {ref} in CTA video preferences"] * (count - 1))
            if row.tag == 1 and isinstance(value, list):
                # The issue includes the whole SAD, so reordering is harmless
                # and a change to any unknown byte is a new declaration.
                for sad in value:
                    if issue := _audio_issue(sad):
                        errors.append(issue)
                    audio.append(sad)
            if row.tag == 4:
                # Older layouts use bits 6 and 19. Keep their advisory warnings.
                mask = int.from_bytes(row.payload, "little")
                if first_mask is None:
                    first_mask = mask
                errors.extend(f"Reserved Speaker Allocation bit {bit} must be zero"
                              for bit in range(20, 24) if mask & (1 << bit))
            if isinstance(value, RoomConfiguration):
                errors.extend(f"Reserved Room Configuration speaker mask bit {bit} must be zero"
                              for bit in range(19, 24) if value.speaker_mask & (1 << bit))
            if row.tag == 7 and row.payload[0] == 20 and isinstance(value, list):
                errors.extend(speaker_location_issues(row.payload[1:], value, assigned))
            if isinstance(value, HdmiAudio) and (issue := hdmi_audio_issue(row.payload[1:], value)):
                errors.append(f"{issue} in HDMI audio block {row.payload.hex(' ')}")
            if isinstance(value, HdmiVsdb) and ext.index != first_cta:
                errors.append("HDMI support must be in the first CTA extension")
            if isinstance(value, HfVsdb) and value.is_scdb and (ext.index != 1 or not isinstance(block, CtaBlock)):
                errors.append("HDMI Forum SCDB must be in physical CTA extension 1")
            if isinstance(value, HfVsdb) and (
                not previous or not isinstance(previous.decoded, HdmiVsdb)
                or (isinstance(previous, DisplayIdCtaRecord) and isinstance(row, DisplayIdCtaRecord)
                    and previous.record_index != row.record_index)
            ):
                errors.append("HDMI Forum capabilities must immediately follow HDMI support")
            if isinstance(value, (HfVsdb, HdmiVsdb, AmdVsdb, DolbyVisionVsdb)):
                errors.extend(value.issues)
            # Compatibility policy for uncompressed A formats advertised with DSC.
            # The 40 Gbit/s main link is separate from the compressed link ceiling.
            if (isinstance(value, HfVsdb) and value.dsc_1p2 and value.dc_420_30bit
                    and 5 <= value.max_frl_rate < len(FRL_GBPS) and (value.dsc_max_slices_code or 0) < 3):
                for vic, name in ((198, "8K50A"), (199, "8K60A")):
                    if vic in y420_vics:
                        errors.append(
                            f"Editor policy for HDMI DSC with {name} (VIC {vic}) requires at least four slices "
                            f"(selector 3 or higher), got {value.dsc_max_slices}"
                        )
            previous = row
    # CTA-861-I §7.5.5 links two document-wide declarations. Either may
    # appear first, even in a separate CTA or embedded collection.
    if ictcp and not pq_or_hlg:
        errors.append("ICtCp requires PQ or HLG in the HDR static metadata block")
    if document.base.manufacturer_id == "CID":
        try:
            cid_manufacturer(document)
        except ValueError as exc:
            errors.append(str(exc))
    # Clearing the last HDMI identifier changes the file's profile but not the connected sink.
    target = original if activation else None
    if sections and (hdmi_sink_profile(document) or (target is not None and hdmi_sink_profile(target))):
        errors.extend(_hdmi_displayid_issues(document))
    # HDMI 1.3a speaker rules and our compatibility check for 3D LPCM.
    hdmi = _hdmi_audio(document, target)
    errors.extend(_speaker_issues(audio, first_mask or 0, hdmi=hdmi))
    if hdmi and "room configuration" not in seen and any(sad.format_code_extension == 13 for sad in audio):
        errors.append(
            "The editor’s HDMI profile for CTA LPCM 3D audio requires a Room Configuration Data Block. "
            "Add a Room Configuration Data Block or remove the LPCM 3D audio descriptor."
        )
    errors.extend(_room_audio_issues(document, original))
    return errors


def _reserved_colorimetry(document: EdidData) -> Counter[int]:
    """Allow clearing individual legacy MD bits without duplicating them in another record."""
    return Counter(
        bit for row in _rows(document) if isinstance(row.decoded, ColorimetryData)
        for bit in (1, 2, 3) if row.decoded.metadata_profiles & (1 << bit)
    )


def _repeated_video_entries(document: EdidData) -> Counter[tuple[int, int]]:
    """Count extra occurrences in a single list. Native bytes 129–192 still name VICs 1–64."""
    repeats: Counter[tuple[int, int]] = Counter()
    for row in _rows(document):
        if row.tag == 2:
            codes = row.payload
        elif row.tag == 7 and row.payload[:1] == b"\x0e":
            codes = row.payload[1:]
        else:
            continue
        for vic, count in Counter(map(video_code, codes)).items():
            if count > 1:
                repeats[row.tag, vic] += count - 1
    return repeats


def _adaptive_data(document: EdidData) -> tuple[Counter[tuple[int, bytes]], Counter[tuple[bytes, bytes]]]:
    """Keep unknown revisions whole and pair each decoded prefix with its opaque suffix."""
    opaque: Counter[tuple[int, bytes]] = Counter()
    bands: Counter[tuple[bytes, bytes]] = Counter()
    for ext in document.extensions:
        section = ext.decoded
        if not isinstance(section, DisplayIdBlock):
            continue
        for band in section.adaptive_sync:
            # Clearing Table 4-52 reserved bits does not make a new band.
            # declaration_issues still checks the original wire bits independently.
            prefix = bytearray(section.raw[band.offset:band.offset + 6])
            prefix[0] &= 0x3F
            prefix[4] &= 0x03
            bands[bytes(prefix), band.extra] += 1
        opaque.update(
            (row.revision, row.payload) for row in section.data_blocks
            if row.tag == 0x2B and _opaque_metadata(row.tag, row.revision)
        )
    return opaque, bands


def _check_adaptive_data(original: EdidData, final: EdidData) -> None:
    old_opaque, old = _adaptive_data(original)
    new_opaque, new = _adaptive_data(final)
    # Cancel retained descriptors first, including moved and repeated bands.
    removed, added = old - new, new - old
    available = Counter(tail for _, tail in removed.elements() if tail)
    carried = Counter(tail for _, tail in added.elements() if tail)
    if new_opaque - old_opaque or carried - available:
        raise ValueError("New or changed Adaptive-Sync trailing bytes or unknown revisions require an offline draft")
    # A known-field edit can carry the suffix to a different prefix. Only flag
    # a new bare copy when the matching extended descriptor lost its suffix.
    needed = Counter(tail for prefix, tail in removed.elements() if tail and (prefix, b"") in added)
    if needed - carried:
        raise ValueError("Removing Adaptive-Sync trailing bytes from a retained descriptor requires an offline draft")


def _unsupported_cta_collections(document: EdidData) -> Counter[tuple[int, int, bytes]]:
    """Keep Linux-visible CTA data, but do not author a new unsupported 81h wrapper."""
    return Counter(
        (section.raw[1], row.revision, row.payload)
        for section in (ext.decoded for ext in document.extensions) if isinstance(section, DisplayIdBlock)
        for row in section.data_blocks if row.tag == 0x81 and row.revision
    )


def _declaration_tier(message: str) -> tuple[str, bool, str]:
    """Classify declaration_issues strings into (code, is_spec_profile_warning, remediation)."""
    if message == "EDID 1.3 requires a monitor name descriptor.":
        return (
            "edid13_missing_monitor_name",
            True,
            "Optional authoring preference; add a 0xFC monitor name descriptor if a label is desired.",
        )
    if message.startswith("Editor policy for HDMI DSC with "):
        return (
            "hdmi_dsc_8k_slice_policy",
            True,
            "Authoring policy; select 4 or more DSC slices (selector 3+) for broad HDMI 2.1 sink compatibility.",
        )
    if message.startswith("The editor’s HDMI profile for CTA LPCM 3D audio requires a Room Configuration"):
        return (
            "hdmi_lpcm3d_room_config_policy",
            False,
            "Add a Room Configuration Data Block or remove the LPCM 3D audio descriptor.",
        )
    if message.startswith("Repeated short video reference "):
        return (
            "repeated_svr_preference",
            True,
            "Remove duplicate entries from the Video Format Preference Data Block to tidy priority ordering.",
        )
    if message.endswith("fits in an 18-byte detailed timing"):
        return (
            "cta_type_vii_dtd_preference",
            True,
            "Authoring preference; store in an 18-byte DTD slot when available, or keep in CTA Type VII.",
        )
    if message.startswith((
        "Use the base Established Timings bit for DMT ",
        "Use CTA VIC ",
        "Use an available base Standard Timing slot for DMT ",
        "CTA Type VIII DMT ",
        "CTA Type VIII stores DMT ",
    )):
        return (
            "cta_type_viii_slot_preference",
            True,
            "Authoring preference; use the suggested base/CTA slot when space permits.",
        )
    if message.startswith((
        "The editor uses gamma 2.2 for new EDID sRGB declarations",
    )):
        return (
            "base_metadata_profile",
            True,
            "Metadata authoring preference; update the base field only if needed for strict spec tools.",
        )
    if message.startswith((
        "EDID Wizard requires EDID 1.3 or later for clearing gamma.",
        "Invalid EDID 1.3 manufacture week ",
        "Invalid EDID 1.4 manufacture week ",
        "Invalid EDID 1.4 manufacture or model year ",
    )):
        return (
            "base_metadata_reserved",
            False,
            "Use a valid EDID manufacture week, year, or revision for this field.",
        )
    if "HDMI DisplayID extension" in message:
        return (
            "hdmi_displayid_layout",
            False,
            "Place DisplayID extensions after all CTA extensions and add a block map or HF-EEODB as needed.",
        )
    if "HDMI Forum SCDB must be in physical CTA extension 1" in message:
        return (
            "hf_scdb_placement",
            False,
            "Move the HDMI Forum SCDB into physical CTA extension 1 "
            "(on EDID 1.3 with a Block Map at extension 1, switch to an HF-EEODB extension override "
            "or use HF-VSDB instead).",
        )
    if "HDMI support must be in the first CTA extension" in message:
        return (
            "hdmi_vsdb_placement",
            False,
            "Move the HDMI VSDB into the first CTA extension.",
        )
    if "HDMI Forum capabilities must immediately follow HDMI support" in message:
        return (
            "hf_vsdb_adjacency",
            False,
            "Place the HDMI Forum VSDB/SCDB immediately after the HDMI VSDB in the same collection.",
        )
    if message.startswith("Invalid manufacturer ID"):
        return (
            "invalid_manufacturer_id",
            False,
            "Use three ASCII letters A-Z and clear byte 8 bit 7.",
        )
    if message.startswith("Duplicate CTA "):
        return (
            "duplicate_cta_singleton",
            False,
            "Remove the duplicate data block so only one effective instance remains.",
        )
    return ("declaration_issue", False, "")


def _format_declaration_entries(
    document: EdidData, *, original: EdidData | None = None, activation: bool = False,
) -> list[tuple[str, str]]:
    """Return (message, location) pairs matching declaration_issues ordering."""
    # Keep exact wording of declaration_issues for standards checks, while
    # attaching best-effort physical locations for structured reports.
    raw_issues = declaration_issues(document, original=original, activation=activation)
    located: list[tuple[str, str]] = []
    for message in raw_issues:
        loc = ""
        if message.startswith("Extension "):
            head = message.split(":", 1)[0]
            loc = head
        elif "HDMI Forum SCDB must be in physical CTA extension 1" in message:
            for ext in document.extensions:
                if isinstance(ext.decoded, CtaBlock) and ext.decoded.hf_vsdb and ext.decoded.hf_vsdb.is_scdb:
                    loc = f"Extension {ext.index}"
                    break
        elif "HDMI support must be in the first CTA extension" in message:
            for ext in document.extensions:
                if isinstance(ext.decoded, CtaBlock) and ext.decoded.hdmi_vsdb:
                    loc = f"Extension {ext.index}"
        elif "DisplayID" in message:
            for ext in document.extensions:
                if isinstance(ext.decoded, DisplayIdBlock):
                    loc = f"Extension {ext.index}"
                    break
        elif message.startswith(("Duplicate CTA ", "Reserved HDR ", "Reserved Speaker ", "Reserved Room ")):
            loc = "CTA extension"
        located.append((message, loc))
    return located


def declaration_report_issues(
    original: EdidData,
    final: EdidData,
    *,
    activation: bool = False,
    scope: ValidationScope = "export",
) -> list[ValidationIssue]:
    """Collect all new declaration issues grouped by structural vs spec-profile tier."""
    issues: list[ValidationIssue] = []
    flags = _reserved_colorimetry(final) - _reserved_colorimetry(original)
    if flags:
        for bit in sorted(flags):
            issues.append(ValidationIssue(
                code="reserved_colorimetry_md",
                tier="structural_integrity",
                scope=scope,
                message=f"CTA-861.7 reserves colorimetry bit MD{bit}. Clear this bit or save as an offline draft.",
                remediation=f"Clear colorimetry metadata bit MD{bit}.",
            ))
    if repeats := _repeated_video_entries(final) - _repeated_video_entries(original):
        for (tag, vic), count in sorted(repeats.items()):
            kind = "regular" if tag == 2 else "4:2:0-only"
            issues.append(ValidationIssue(
                code="repeated_cta_vic",
                tier="spec_profile",
                scope=scope,
                message=(
                    f"Repeated {_vic_text(vic)} ({count} extra) in one {kind} TV resolution list. "
                    "Consider removing the duplicate entry."
                ),
                remediation=f"Remove duplicate {_vic_text(vic)} entries from the {kind} Video Data Block.",
            ))
    try:
        _check_adaptive_data(original, final)
    except ValueError as exc:
        issues.append(ValidationIssue(
            code="adaptive_sync_trailing_bytes",
            tier="structural_integrity",
            scope=scope,
            message=str(exc),
            remediation="Preserve the original Adaptive-Sync trailing bytes or save as an offline draft.",
        ))
    if _unsupported_cta_collections(final) - _unsupported_cta_collections(original):
        issues.append(ValidationIssue(
            code="unsupported_displayid_cta_header",
            tier="structural_integrity",
            scope=scope,
            message="Unsupported DisplayID CTA collection header. Keep the original record or repair it.",
            remediation="Set the DisplayID 0x81 wrapper revision byte to 0 or revert the change.",
        ))
    if original.raw[10:12] != final.raw[10:12] and (final.raw[8] & 128 or not final.base.manufacturer_id.isalpha()):
        is_reserved_bit = bool(final.raw[8] & 128)
        issues.append(ValidationIssue(
            code="invalid_pnp_id",
            tier="structural_integrity",
            scope=scope,
            message=(
                f"Device manufacturer ID '{final.base.manufacturer_id}' uses "
                f"{'a reserved bit (high bit in byte 8)' if is_reserved_bit else 'nonletter characters'}."
            ),
            location="Base block bytes 8-11",
            remediation="Use three ASCII letters A-Z and clear byte 8 bit 7.",
        ))
    final_entries = _format_declaration_entries(final, original=original, activation=activation)
    final_counts = Counter(msg for msg, _ in final_entries)
    prior_counts = Counter(declaration_issues(original))
    remaining = final_counts - prior_counts
    emitted: Counter[str] = Counter()
    for message, loc in final_entries:
        if emitted[message] >= remaining.get(message, 0):
            continue
        emitted[message] += 1
        code, is_profile, remediation = _declaration_tier(message)
        issues.append(ValidationIssue(
            code=code,
            tier="spec_profile" if is_profile else "structural_integrity",
            scope=scope,
            message=message,
            location=loc,
            remediation=remediation,
        ))
    return issues


def check_declarations(original: EdidData, final: EdidData, *, activation: bool = False) -> None:
    """Preserve existing quirks, but do not create or multiply them."""
    issues = declaration_report_issues(
        original, final, activation=activation, scope="activation" if activation else "export",
    )
    blocking = [
        issue.message
        for issue in issues
        if issue.tier in ("structural_integrity", "hardware_safety", "trial_confirmable")
    ]
    if blocking:
        raise ValueError("\n".join(blocking))


def _same_audio_profile(new: ShortAudioDescriptor, old: ShortAudioDescriptor) -> bool:
    if new.raw == old.raw:
        return True
    flags_match = new.format_flags == old.format_flags
    level_match = new.level == old.level
    # CTA-861-I §7.5.2 Tables 72–73. AAC bits 1 and 2 independently
    # advertise 960/1024-sample frames. Permit dropping either from a
    # dual-length SAD. Keep System H / explicit MPS and all other bits exact.
    if (new.format_code_extension in (4, 5, 6, 8, 10)
            and old.format_flags is not None and new.format_flags is not None):
        changed = old.format_flags ^ new.format_flags
        flags_match = flags_match or (old.format_flags & 0x06 == 0x06 and changed in (0x02, 0x04))
    elif new.format_code_extension == 11:
        # CTA-861-I Tables 74–75. MPEG-H advertises two independent profiles.
        # Zero means unspecified. Only levels 1–5 are ordered maxima.
        flags_match = flags_match or (old.format_flags == 3 and new.format_flags in (1, 2))
        if new.level and old.level:
            level_match = 1 <= new.level <= old.level <= 5
    return (
        (new.format_code, new.format_code_extension, new.profile) ==
        (old.format_code, old.format_code_extension, old.profile)
        and (new.max_channels or 0) <= (old.max_channels or 0)
        and (new.max_bitrate_kbps or 0) <= (old.max_bitrate_kbps or 0)
        and level_match
        and set(new.sample_rates_khz).issubset(old.sample_rates_khz)
        and set(new.bit_depths).issubset(old.bit_depths)
        and flags_match
    )


def _interface_subset(new: DisplayIdInterfaceFeatures, old: DisplayIdInterfaceFeatures) -> bool:
    return (
        (new.interface_type, new.interface_version, new.links) ==
        (old.interface_type, old.interface_version, old.links)
        and (new.interface_code, new.protection, new.protection_version, new.spread, new.spread_percent) ==
        (old.interface_code, old.protection, old.protection_version, old.spread, old.spread_percent)
        and new.lvds_flags == old.lvds_flags
        and new.signal_flags == old.signal_flags
        and not (new.color_eotf_flags or 0) & ~(old.color_eotf_flags or 0)
        and set(new.rgb).issubset(old.rgb)
        and set(new.ycbcr444).issubset(old.ycbcr444)
        and set(new.ycbcr422).issubset(old.ycbcr422)
        and set(new.ycbcr420).issubset(old.ycbcr420)
        and (not new.ycbcr420 or (new.minimum_420_khz or 0) >= (old.minimum_420_khz or 0))
        and not (new.audio_flags or 0) & ~(old.audio_flags or 0)
        and set(new.color_combinations).issubset(old.color_combinations)
    )


def _within(new: DisplayIdRange, old: DisplayIdRange) -> bool:
    return (
        (new.min_h_khz is None) == (old.min_h_khz is None)
        and old.min_clock_khz <= new.min_clock_khz <= new.max_clock_khz <= old.max_clock_khz
        and old.min_hz <= new.min_hz <= new.max_hz <= old.max_hz
        and (new.min_h_khz or 0) >= (old.min_h_khz or 0)
        and (new.max_h_khz or 0) <= (old.max_h_khz or 0)
        and (new.min_h_blank or 0) >= (old.min_h_blank or 0)
        and (new.min_v_blank or 0) >= (old.min_v_blank or 0)
        and (not new.interlaced or old.interlaced is True)
        and (not new.cvt or old.cvt is True)
        and (not new.cvt_rb or old.cvt_rb is True)
        and (not old.discrete or new.discrete is True)
        and (not new.seamless or old.seamless is True)
    )


def _adaptive_subset(new: DisplayIdAdaptiveSync, old: DisplayIdAdaptiveSync) -> bool:
    return (
        old.min_hz <= new.min_hz <= new.max_hz <= old.max_hz
        and new.native == old.native
        and (not new.seamless or old.seamless)
        and (not new.adaptive_vtotal or old.adaptive_vtotal)
        and (not new.increase_no_jitter or old.increase_no_jitter)
        and (not new.decrease_no_jitter or old.decrease_no_jitter)
        and new.increase_ms == old.increase_ms
        and new.decrease_ms == old.decrease_ms
        and new.extra == old.extra
    )


def _device_subset(new: DisplayDevice, old: DisplayDevice) -> bool:
    # A lower input depth is independent of the native panel depth.
    return (
        (new.interface_type, new.interface_value, new.interface_version, new.interface_release,
         new.content_protection, new.native_width_code, new.native_height_code) ==
        (old.interface_type, old.interface_value, old.interface_version, old.interface_release,
         old.content_protection, old.native_width_code, old.native_height_code)
        and new.interface_bit_depth <= old.interface_bit_depth
        and new.display_bit_depth <= old.display_bit_depth
        and old.min_clock_mhz <= new.min_clock_mhz <= new.max_clock_mhz <= old.max_clock_mhz
        and (not new.audio_supported or old.audio_supported)
        and (not new.separate_audio_inputs or old.separate_audio_inputs)
        and (not new.audio_input_override or old.audio_input_override)
        and (not new.deinterlacing or old.deinterlacing)
        and (not new.direct_drive or old.direct_drive)
        and new.frame_rate_conversion == old.frame_rate_conversion
        and new.frame_rate_range_hz <= old.frame_rate_range_hz
        and new.nominal_rate_hz == old.nominal_rate_hz
    )


def _multistream_subset(new: HdmiAudio, old: HdmiAudio) -> bool:
    """A single source stream layout must support every requested format."""
    return (
        new.max_streams <= old.max_streams
        and (not new.non_mixed or old.non_mixed)
        and (new.layout is None or new.layout == old.layout)
        and not (new.speaker_mask or 0) & ~(old.speaker_mask or 0)
        and all(
            any(
                item.format_code == source.format_code
                and item.max_channels <= source.max_channels
                # LPCM depths are checked below. A raw repair may clear all
                # reserved bits. Other codecs require the exact original byte.
                and (item.format_flags == source.format_flags
                     or item.format_code == 1 and item.format_flags >> 3 in (0, source.format_flags >> 3))
                and set(item.sample_rates_khz).issubset(source.sample_rates_khz)
                and set(item.bit_depths).issubset(source.bit_depths)
                for source in old.descriptors
            )
            for item in new.descriptors
        )
    )


def _frames_subset(new: InfoFrameBlock, old: InfoFrameBlock) -> bool:
    return (
        new.additional_vsifs <= old.additional_vsifs
        and new.processing_data == old.processing_data
        and Counter(new.descriptors) <= Counter(old.descriptors)
    )


def _vendor_subset(new: bytes, old: bytes, flags: dict[int, int], numeric: dict[int, int]) -> bool:
    """Only clear advertised flags. Callers compare numeric fields in physical units."""
    if len(new) != len(old):
        return False
    for index, (current, prior) in enumerate(zip(new, old, strict=True)):
        mutable = (prior & flags.get(index, 0)) | numeric.get(index, 0)
        if (current ^ prior) & ~mutable:
            return False
    return True


def _amd_subset(new: AmdVsdb, old: AmdVsdb) -> bool:
    if new.raw_payload == old.raw_payload:
        return True
    if new.version != old.version or new.version > 3 or len(new.raw_payload) > AMD_DRM_MAX_LENGTH:
        return False
    # _check_link bounds the active FreeSync interval. A v3 sink has a
    # second ceiling visible to legacy readers. Keep both within bounds.
    rates = {5: 255, 6: 255}
    if new.version == 3:
        if new.freesync_supported and (
            new.legacy_max_refresh_rate_hz > old.legacy_max_refresh_rate_hz
            or 0 < new.legacy_max_refresh_rate_hz < new.min_refresh_rate_hz
        ):
            return False
        rates.update({13: 255, 14: 3, 20: 3})
    return _vendor_subset(new.raw_payload, old.raw_payload, {4: 0x41 if new.version == 3 else 1}, rates)


def _vision_subset(new: DolbyVisionVsdb, old: DolbyVisionVsdb) -> bool:
    if new.raw_payload == old.raw_payload:
        return True
    a, b = new.profile, old.profile
    if not a or not b or a.version != b.version:
        return False
    # The v2 4:4:4 selector advertises one input mode. A 12-bit declaration
    # alone does not establish support for the separate 10-bit mode.
    if ((a.target_min_nits or 0) < (b.target_min_nits or 0)
            or (a.target_max_nits or 0) > (b.target_max_nits or 0)
            or a.rgb_444_depth not in (0, b.rgb_444_depth)):
        return False
    # Offsets start after the three-byte OUI. Interface bits add modes
    # independently. Keep primaries, metadata version and private tails intact.
    if a.version == 0:
        flags = {0: 7}
        numeric = {13: 255, 14: 255, 15: 255}
    elif a.version == 1:
        flags = {0: 3, 1: 1, 3: 1}
        numeric = {1: 0xFE, 2: 0xFE}
    else:
        flags = {0: 3, 1: 4, 2: 3}
        numeric = {1: 0xF8, 2: 0xF8, 3: 1, 4: 1}
    return _vendor_subset(new.raw_payload[3:], old.raw_payload[3:], flags, numeric)


def stereo_claims(payload: bytes, video: list[int], *, drm: bool = False) -> Counter[tuple[int, int, int]]:
    """Resolve masks in wire order, then compare by VIC including duplicate occurrences."""
    issues: list[str] = []
    individual: list[tuple[int, int, int]] = []
    structures = _parse_3d_from_hdmi_vsdb(payload, issues, individual=individual if drm else None)
    if issues:
        raise ValueError(issues[0])
    coverage: set[tuple[int, int, int]] = set()
    for i, item in enumerate(structures):
        if item.vic_index >= len(video):
            raise ValueError("HDMI 3D references a missing video descriptor")
        # add_3d_struct_modes and do_hdmi_vsdb_modes accept side-by-side
        # half through a common flag or an individual entry with detail 1.
        if drm and (item.structure_type not in (0, 6, 8) or (
            item.structure_type == 8 and i >= len(structures) - len(individual) and item.detail != 1
        )):
            continue
        positions = range(len(video)) if item.vic_index == -1 else (item.vic_index,)
        coverage.update((slot, item.structure_type, item.detail) for slot in positions)
    return Counter((video[slot], structure, detail) for slot, structure, detail in coverage)


@dataclass(frozen=True)
class _Luminance:
    """Keep the three limits together. Native and SDR values describe different measurements."""

    minimum: float | None
    full: float | None
    peak: float | None
    # Table 4-10 specifies guaranteed (0) or guidance (1) maxima only for native luminance.
    mode: int | None = None

    def _usable(self) -> bool:
        # Table 4-13 requires all three native levels. Table 4-55 allows individual omissions.
        low = self.minimum
        if low is not None and any(upper is not None and low > upper for upper in (self.full, self.peak)):
            return False
        if self.mode is None:
            return self.full is None or self.peak is None or self.full <= self.peak
        return self.mode in (0, 1) and all(
            level is not None and level > 0 for level in (self.minimum, self.full, self.peak)
        )

    def supported_by(self, sources: list[_Luminance]) -> bool:
        if self in sources:
            return True
        if self.minimum is None and self.full is None and self.peak is None:
            return self.mode in (None, 0)
        return self._usable() and any(
            source._usable()
            and (self.mode == source.mode or self.mode == 1 and source.mode == 0)
            and (self.minimum is None or source.minimum is not None and self.minimum >= source.minimum)
            and (self.full is None or source.full is not None and self.full <= source.full)
            and (self.peak is None or source.peak is not None and self.peak <= source.peak)
            for source in sources
        )


def sdr_bound_issues(
    low: float | None, high: float | None, black: float | None, full: float | None,
) -> Iterator[tuple[str, float, float]]:
    """Table 4-55 relates full-coverage SDR levels to native levels. Boost is a separate measurement."""
    for label, value in (("Minimum", low), ("Maximum suggested", high)):
        if value is not None and black is not None and value <= black:
            yield label, value, black
    if high is not None and full is not None and high > full:
        yield "Maximum suggested", high, full


def _sdr_conflicts(levels: list[_Luminance]) -> set[tuple[str, float, float]]:
    # Section 4.2 permits one 21h per section. Every declared native
    # bound still applies when a continuation supplies another profile.
    natives = {entry for entry in levels if entry.mode is not None}
    return {
        issue for entry in levels if entry.mode is None for native in natives
        for issue in sdr_bound_issues(entry.minimum, entry.full, native.minimum, native.full)
    }


@dataclass
class _Claims:
    flags: dict[str, int] = field(default_factory=dict)
    full: set[int] = field(default_factory=set)
    half: set[int] = field(default_factory=set)
    drm_half: set[int] = field(default_factory=set)
    video_format_420: set[tuple[int, int]] = field(default_factory=set)
    stereo: Counter[tuple[int, int, int]] = field(default_factory=Counter)
    drm_stereo: set[tuple[int, int, int]] = field(default_factory=set)
    audio: list[ShortAudioDescriptor] = field(default_factory=list)
    dynamic_hdr: set[tuple[int, bytes]] = field(default_factory=set)
    addresses: set[str] = field(default_factory=set)
    devices: list[DisplayDevice] = field(default_factory=list)
    amd: list[AmdVsdb] = field(default_factory=list)
    vision: dict[int, list[DolbyVisionVsdb]] = field(default_factory=dict)
    vision_order: list[DolbyVisionVsdb] = field(default_factory=list)
    frames: list[InfoFrameBlock] = field(default_factory=list)
    multistream: list[HdmiAudio] = field(default_factory=list)
    speakers: set[tuple[int, int]] = field(default_factory=set)
    room_count: int = 0
    identities: set[tuple[str, int, int]] = field(default_factory=set)
    product_ids: Counter[str] = field(default_factory=Counter)
    interfaces: list[DisplayIdInterfaceFeatures] = field(default_factory=list)
    adaptive: list[DisplayIdAdaptiveSync] = field(default_factory=list)
    ranges: list[DisplayIdRange] = field(default_factory=list)
    luminance: list[_Luminance] = field(default_factory=list)
    panel_profiles: set[tuple[int, int, int, tuple[float, ...]]] = field(default_factory=set)
    # A private format may combine parts. Keep the sequence for each
    # vendor class and identifier across CTA and embedded collections.
    opaque: dict[tuple[int, bytes], list[bytes]] = field(default_factory=dict)
    video_suffixes: Counter[tuple[int, bytes]] = field(default_factory=Counter)
    first_video_suffix: dict[int, bytes] = field(default_factory=dict)
    first_vendor: dict[str, bytes] = field(default_factory=dict)
    opaque_displayid: Counter[tuple[int, int, bytes]] = field(default_factory=Counter)
    legacy_cta: set[tuple[int, int, bytes, bytes | None]] = field(default_factory=set)
    legacy_after_vision: tuple[int, ...] = ()
    last_vision_low_latency: bool = False
    mdelta_cleared: bool = False

    def linux_speaker_issues(self, document: EdidData, original: EdidData | None = None) -> set[str]:
        mask = self.flags.get("speaker allocation in the first Linux block", 0)
        return set(_speaker_issues(self.audio, mask, hdmi=_hdmi_audio(document, original)))

    def flag(self, field_name: str, bits: int) -> None:
        self.flags[field_name] = self.flags.get(field_name, 0) | bits

    def _add_opaque(self, row: _Record) -> None:
        payload = row.payload
        if row.tag == 3:
            key = payload[:3]
        elif row.tag == 7 and payload[0] in (1, 0x11):
            key = payload[:4]  # extended tag and the three identifier bytes
        else:
            key = payload  # independent non-vendor records keep exact counts
        self.opaque.setdefault((row.tag, key), []).append(payload)

    def retains_opaque_order(self, original: _Claims) -> bool:
        for key, parts in self.opaque.items():
            # Each match consumes that occurrence and any skipped parts.
            # This permits removal without allowing swaps or new copies.
            remaining = iter(original.opaque.get(key, []))
            if any(part not in remaining for part in parts):
                return False
        return True

    def collect(self, row: _Record) -> None:
        p, value = row.payload, row.decoded
        if row.tag == 1 and isinstance(value, list):
            self.audio.extend(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, SpeakerLocation) and item.active:
                    self.speakers.add((item.channel, item.speaker_id))
        elif isinstance(value, VideoFormatBlock):
            if value.ycbcr420:
                for desc in value.descriptors:
                    self.video_format_420.update((desc.rid, rate) for rate in desc.rates)
        elif isinstance(value, DisplayDevice):
            self.devices.append(value)
        elif isinstance(value, HdmiAudio) and not row.error:
            self.multistream.append(value)
        elif isinstance(value, InfoFrameBlock):
            self.frames.append(value)
        elif isinstance(value, RoomConfiguration):
            self.room_count = max(self.room_count, value.speaker_count or 0)
            self.flag("room speaker allocation", value.speaker_mask)
        elif isinstance(value, HfVsdb):
            data = p.ljust(11, b"\0")
            self.flag("HDMI Forum support", int(any(p[4:])))
            # MDelta=1 recommends gentler frame-rate changes (§7.6.3). It is
            # advisory, not a wire constraint. Only activation must preserve
            # that preference while variable refresh remains available.
            self.flag("HDMI Forum features", data[5] | ((data[6] & 8) << 8) |
                      ((data[7] & ~0x20) << 16) | ((data[10] & 0x30) << 24))
            if (value.vrr_enabled or value.cinema_vrr or value.qms) and not value.m_delta:
                # D3.17: MDelta is an advisory frame-rate-change preference, not a hard blocker.
                self.mdelta_cleared = True
        elif isinstance(value, HdmiVsdb):
            self.addresses.add(value.source_physical_address)
            data = p.ljust(8, b"\0")
            self.flag("HDMI content and interface", (data[5] & 0x81) | ((data[7] & 15) << 8))
        elif isinstance(value, AmdVsdb):
            self.amd.append(value)
            if value.version > 3 or len(value.raw_payload) > AMD_DRM_MAX_LENGTH:
                self._add_opaque(row)
        elif isinstance(value, DolbyVisionVsdb):
            # Coalesce only adjacent identical copies in the ordering check.
            # The per-version and opaque checks still account for each copy.
            if not self.vision_order or self.vision_order[-1].raw_payload != value.raw_payload:
                self.vision_order.append(value)
            if value.profile is None:
                self._add_opaque(row)
            else:
                self.vision.setdefault(value.version, []).append(value)
        elif isinstance(value, HdrDynamicMetadata):
            self.dynamic_hdr.update(value.entries)
        elif row.tag == 4:
            # CTA-861-I §7.6. Ignore duplicate SADBs when comparing the effective allocation.
            mask = int.from_bytes(p, "little")
            self.flag("speaker allocation", mask)
            self.flags.setdefault("speaker allocation in the first block", mask)
        elif row.tag == 7 and p[0] in (5, 6):
            name = "HDR transfer functions or metadata" if p[0] == 6 else "colorimetry"
            bits = int.from_bytes(p[1:3], "little")
            # Duplicates can exist in firmware. A later ignored block cannot
            # establish support for a new flag in the first, effective block.
            self.flag(name, bits)
            if p[0] == 5:
                self.first_video_suffix.setdefault(5, p[3:])
                if len(p) > 3:
                    self.video_suffixes[5, p[3:]] += 1
                # check_declarations guards reserved MD1–3 by occurrence.
                # Moving an inherited bit leaves the effective capabilities unchanged.
                bits &= ~0x0E00
            self.flags.setdefault(f"{name} in the first block", bits)
        elif row.tag == 7 and p[0] == 0:
            self.first_video_suffix.setdefault(0, p[2:])
            if len(p) > 2:
                self.video_suffixes[0, p[2:]] += 1
            bits = p[1] & 0xC0
            self.flag("selectable video quantization", bits)
            self.flags.setdefault("selectable video quantization in the first block", bits)
        elif isinstance(value, ProductInformation):
            if value.identifier is not None:
                self.product_ids[value.identifier] += 1
            if value.issue or value.version not in (None, 0):
                self._add_opaque(row)
        elif row.tag == 3 or row.tag == 7 and p[0] in (1, 0x11) or (
            value is None and not (row.tag == 7 and p[0] == 0x78)
        ):
            # CTA-861-I section 7.6. For known version keys, preserve the
            # effective payload even when a later duplicate is removed.
            if isinstance(value, (DolbyAudio, Hdr10Plus)) and (key := _singleton_name(row)):
                self.first_vendor.setdefault(key, p)
            # No verified physical subset rule for these declarations.
            self._add_opaque(row)

    def _collect_video_links(self, rows: list[_Record], drm_rows: list[_Record]) -> None:
        """Resolve positions in EDID order and Linux's physical-CTA-first order."""
        video = _svds(rows, 16)
        drm_video = _svds(drm_rows, 64)
        self.drm_half = _drm_420_modes(drm_rows, drm_video)
        for row in rows:
            if isinstance(row.decoded, list):
                for item in row.decoded:
                    if isinstance(item, ShortVideoDescriptor):
                        if row.tag == 2:
                            self.full.add(item.vic)
                        if item.y420_capable:
                            self.half.add(item.vic)
            elif isinstance(row.decoded, HdmiVsdb) and row.decoded.video_present:
                self.flag("HDMI 3D support", int(row.decoded.three_d_present))
                self.stereo.update(stereo_claims(row.payload, video))
                if drm_video:
                    self.drm_stereo.update(stereo_claims(row.payload, drm_video[:16], drm=True))

    @classmethod
    def read(cls, edid: EdidData, *, video_only: bool = False, supported_only: bool = False) -> _Claims:
        claims = cls()
        rows = list(_rows(edid))
        drm_order = _drm_order(rows)
        drm_rows = drm_order if drm_reads_vdb(edid) else []
        claims._collect_video_links(rows, drm_rows)
        if video_only:
            return claims
        for row in (_rows(edid, supported_only=True) if supported_only else rows):
            claims.collect(row)
        # _drm_edid_to_speaker_allocation takes the first three-byte SADB.
        # drm_edid_to_eld overwrites its single speaker byte on every SADB.
        for row in drm_order:
            if row.tag == 4:
                mask = int.from_bytes(row.payload, "little")
                claims.flags.setdefault("speaker allocation in the first Linux block", mask)
                claims.flags["speaker allocation in Linux ELD"] = row.payload[0]
        # cea_db_is_vcdb requires an exact length. drm_parse_vcdb
        # accumulates QS, so shortening a block can expose a new claim.
        for row in drm_rows:
            if row.tag == 7 and len(row.payload) == 2 and row.payload[0] == 0:
                claims.flag("selectable RGB quantization in Linux DRM", row.payload[1] & 0x40)
        # drm_parse_hdr_metadata_block overwrites both flag sets each time.
        drm_hdr = next((r for r in reversed(drm_rows) if isinstance(r.decoded, HdrStaticMetadata)), None)
        if drm_hdr is not None:
            bits = int.from_bytes(drm_hdr.payload[1:3], "little") & 0x010F
            claims.flag("HDR transfer functions or metadata exposed by Linux DRM", bits)
        claims.flag("display power management", edid.raw[24] & 0xE0)
        if not edid.raw[20] & 128:
            claims.flag("analog synchronization", edid.raw[20] & 15)
        elif edid.raw[18:20] == b"\x01\x03":
            claims.flag("DFP compatibility", edid.raw[20] & 1)
        if edid.base.edid_revision >= 4 and edid.raw[20] & 128:
            claims.flag("base color formats", edid.raw[24] & 0x18)
        for ext in edid.extensions:
            block = ext.decoded
            if isinstance(block, CtaBlock):
                # Amlogic hdmitx21 at 165088651233 scans the base count
                # (up to EDID_MAX_BLOCK), skips DTD offsets above 126 and
                # replaces the active profile on each physical record.
                count = edid.raw[126]
                readable = ext.index <= min(count, 4) and 4 <= block.raw[2] <= 126
                if block.revision < 3:
                    # No standard collection here. Amlogic still walks this
                    # region except for a lone revision-one extension.
                    prefix = block.raw[4:block.raw[2]]
                    if any(prefix):
                        overlap = None
                        if readable and not (count == 1 and block.revision == 1):
                            # The receiver stops starting new records at the
                            # DTD offset, but can finish a record beyond it.
                            # Keep only those overlapping bytes. None means
                            # the receiver did not walk the prefix at all.
                            cursor = 4
                            while cursor < block.raw[2]:
                                cursor += 1 + (block.raw[cursor] & 31)
                            start = ext.index * 128
                            overlap = edid.raw[start + block.raw[2]:start + cursor]
                            claims.legacy_after_vision += (ext.index,)
                        claims.legacy_cta.add((ext.index, block.revision, prefix, overlap))
                elif readable:
                    for row in block.records:
                        if isinstance(row.decoded, DolbyVisionVsdb):
                            value = row.decoded
                            claims.legacy_after_vision = ()
                            claims.last_vision_low_latency = (
                                value.version == 1 and len(value.raw_payload) == 10 and value.raw_payload[6] & 3 == 1
                            )
                if block.revision >= 2:
                    claims.flag("CTA audio or color formats", block.raw[3] & 0x70)
            elif isinstance(block, DisplayIdBlock):
                # A future revision of a known record may omit its decoded
                # object, just like a vendor-defined tag. Preserve such bytes
                # without accepting a new capability that we cannot compare.
                brightness = {value.record_index: value for value in block.brightness_ranges}
                for index, record in enumerate(block.data_blocks):
                    if record.tag == 0x2E and not record.revision and index in brightness:
                        levels = brightness[index]
                        claims.luminance.append(_Luminance(
                            levels.min_sdr_luminance, levels.max_suggested_sdr_luminance,
                            levels.max_boost_sdr_luminance,
                        ))
                    elif _opaque_metadata(record.tag, record.revision) or (
                        record.tag not in _TIMING_TYPES
                        and record.tag not in (0, 1, 9, 0x0F, 0x20, 0x21, 0x25, 0x26, 0x2B, 0x81)
                    ):
                        claims.opaque_displayid[record.tag, record.revision, record.payload] += 1
                claims.adaptive.extend(block.adaptive_sync)
                claims.ranges.extend(block.timing_ranges)
                if block.product_identity:
                    item = block.product_identity
                    claims.identities.add((item.manufacturer, item.product_code, item.serial_number))
                claims.interfaces.extend(block.interfaces)
                if block.display_params:
                    params = block.display_params
                    claims.flag("DisplayID input depth", (1 << (params.color_depth or 0)) - 1)
                    claims.flag("DisplayID native depth", (1 << (params.native_color_depth or 0)) - 1)
                    features = params.feature_bits
                    if block.version_major == 2:
                        claims.luminance.append(_Luminance(
                            params.min_luminance, params.max_luminance, params.peak_luminance, (features >> 3) & 3,
                        ))
                        # DisplayID 2.1a Table 4-10. Scan, coordinate system and speaker status
                        # are choices. Even zero means normal scan, CIE 1931 and integrated speakers.
                        # Keep each choice with its native pixel counts and colors. Compare luminance separately.
                        claims.panel_profiles.add((
                            features & 0xC7, params.h_pixel_count, params.v_pixel_count, params.chromaticity,
                        ))
                    else:
                        claims.flag("DisplayID panel features", features)
        if claims.flags.get("CTA audio or color formats", 0) & 0x40:
            # CTA Basic Audio includes two-channel 16-bit LPCM at 32, 44.1 and 48 kHz.
            claims.audio.extend(parse_audio_data_block(b"\x09\x07\x01"))
        return claims


def drm_tile(document: EdidData) -> tuple[bytes, bool] | None:
    """Return the geometry, nine-byte ID and single-monitor state for a fresh DRM connector."""
    selected = None
    single_monitor = False
    sections = [e.decoded for e in document.extensions if isinstance(e.decoded, DisplayIdBlock)]
    if not sections:
        return None
    # DRM applies the first structure version throughout, even across generations.
    version = sections[0].raw[1]
    if version > 0x20:
        return None
    tag = 0x28 if version == 0x20 else 0x12
    for block in sections:
        for record in block.data_blocks:
            if record.tag == tag and len(record.payload) >= 22:
                # The last matching record supplies geometry. Any match can set this bit.
                selected = record.payload[:22]
                single_monitor |= bool(record.payload[0] & 0x80)
    return (selected, single_monitor) if selected is not None else None


def _vision_diff_text(vision: DolbyVisionVsdb, originals: list[DolbyVisionVsdb]) -> str:
    a = vision.profile
    if not originals:
        return f"Dolby Vision version {vision.version} is absent from the original display"
    if a is None:
        return f"Dolby Vision version {vision.version} payload differs from the original display"
    diffs: list[str] = []
    for source in originals:
        b = source.profile
        if b is None:
            continue
        if a.target_min_nits != b.target_min_nits:
            diffs.append(f"min nits {a.target_min_nits} vs original {b.target_min_nits}")
        if a.target_max_nits != b.target_max_nits:
            diffs.append(f"max nits {a.target_max_nits} vs original {b.target_max_nits}")
        if a.rgb_444_depth not in (0, b.rgb_444_depth):
            diffs.append(f"RGB 4:4:4 depth {a.rgb_444_depth} vs original {b.rgb_444_depth}")
        if diffs:
            break
    detail = f" ({'; '.join(diffs)})" if diffs else ""
    return (
        f"Dolby Vision version {vision.version} capabilities differ from or exceed "
        f"the original display profile{detail}"
    )


def _amd_diff_text(amd: AmdVsdb, originals: list[AmdVsdb]) -> str:
    same = [s for s in originals if s.version == amd.version]
    if not same:
        return f"AMD FreeSync VSDB version {amd.version} is absent from the original display"
    prior = same[0]
    parts = [
        f"requested {amd.min_refresh_rate_hz}–{amd.max_refresh_rate_hz} Hz "
        f"(original {prior.min_refresh_rate_hz}–{prior.max_refresh_rate_hz} Hz)"
    ]
    if amd.version == 3 and amd.legacy_max_refresh_rate_hz != prior.legacy_max_refresh_rate_hz:
        parts.append(
            f"legacy max {amd.legacy_max_refresh_rate_hz} Hz vs original {prior.legacy_max_refresh_rate_hz} Hz"
        )
    if amd.freesync_supported != prior.freesync_supported:
        parts.append(f"enabled={amd.freesync_supported} vs original {prior.freesync_supported}")
    return (
        f"AMD display features (FreeSync v{amd.version}) exceed "
        f"the original display profile ({'; '.join(parts)})"
    )


def _range_summary(span: DisplayIdRange) -> str:
    h_part = (
        f", H {span.min_h_khz:g}–{span.max_h_khz:g} kHz"
        if span.min_h_khz is not None and span.max_h_khz is not None
        else ""
    )
    return f"{span.min_clock_khz / 1000:g}–{span.max_clock_khz / 1000:g} MHz, {span.min_hz}–{span.max_hz} Hz{h_part}"


def check_hardware_claims_report(
    original: EdidData, final: EdidData, *, scope: ValidationScope = "activation",
) -> list[ValidationIssue]:
    """Collect structured hardware-claim mismatches and advisory tweaks."""
    issues: list[ValidationIssue] = []
    old_nd, new_nd = _drm_non_desktop(original), _drm_non_desktop(final)
    if old_nd != new_nd:
        # D3.17: Allow toggling Linux non-desktop via explicit trial-confirmable opt-in.
        issues.append(ValidationIssue(
            code="linux_non_desktop_changed",
            tier="trial_confirmable",
            scope=scope,
            message=(
                f"Linux non-desktop designation changed from {old_nd} to {new_nd} "
                "(Microsoft Display VSDB or DisplayID product type 7/8). "
                "Confirm explicitly for a supervised timed trial and verify desktop/VR headset routing."
            ),
            remediation="Revert the Microsoft Display VSDB or DisplayID product type if unintended.",
            confirmable_for_trial=True,
        ))
    old_mso, new_mso = drm_mso(original), drm_mso(final)
    if old_mso[1] != new_mso[1]:
        issues.append(ValidationIssue(
            code="edp_mso_overlap_changed",
            tier="hardware_safety",
            scope=scope,
            message=(
                f"Changing the Linux eDP multi-SST pixel overlap from {old_mso[1]} px to {new_mso[1]} px "
                "requires offline editing."
            ),
            remediation="Restore the original DisplayID VESA MSO overlap value.",
        ))
    if original.raw[20] & 128 and original.base.edid_revision < 3 and original.raw[20] != final.raw[20]:
        issues.append(ValidationIssue(
            code="legacy_digital_input_changed",
            tier="hardware_safety",
            scope=scope,
            message=(
                f"Changing the digital input byte before EDID 1.3 "
                f"(0x{original.raw[20]:02X} → 0x{final.raw[20]:02X}) requires offline editing."
            ),
            location="Base block byte 20",
            remediation="Restore base block byte 20 to match the original display.",
        ))
    issues.extend(_check_profiles_report(original, final, _Claims.read(original), _Claims.read(final), scope=scope))
    if _unsupported_cta_collections(original):
        issues.extend(_check_profiles_report(
            original, final,
            _Claims.read(original, supported_only=True),
            _Claims.read(final, supported_only=True),
            scope=scope,
        ))
    return issues


def check_hardware_claims(original: EdidData, final: EdidData) -> None:
    """Reject new signal formats or device identities without original evidence."""
    issues = check_hardware_claims_report(original, final, scope="activation")
    blocking = [
        issue.message
        for issue in issues
        if issue.tier in ("structural_integrity", "hardware_safety", "trial_confirmable")
    ]
    if blocking:
        raise ValueError("\n".join(blocking))


def _check_profiles_report(
    original: EdidData,
    final: EdidData,
    old: _Claims,
    new: _Claims,
    *,
    scope: ValidationScope = "activation",
) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []

    def add(
        code: str,
        message: str,
        *,
        tier: str = "hardware_safety",
        location: str = "",
        remediation: str = "",
        confirmable: bool = False,
    ) -> None:
        issues.append(ValidationIssue(
            code=code,
            tier=tier,  # type: ignore[arg-type]
            scope=scope,
            message=message,
            location=location,
            remediation=remediation,
            confirmable_for_trial=confirmable,
        ))

    if new.mdelta_cleared and not old.mdelta_cleared:
        add(
            "hdmi_vrr_mdelta_cleared",
            "HDMI Forum MDelta rate-of-change preference is cleared while VRR/CinemaVRR/QMS is enabled. "
            "MDelta is advisory; test frame-rate transitions for flicker before persisting.",
            tier="advisory",
            remediation="Re-enable MDelta in the HF-VSDB/SCDB if you see VRR brightness flicker.",
        )
    if (original.raw[20] & 128 and original.base.edid_revision >= 4
            and (final.raw[20] & 15) not in (0, original.raw[20] & 15)):
        old_if = _DIGITAL_INTERFACE_NAMES.get(original.raw[20] & 15, f"code {original.raw[20] & 15}")
        new_if = _DIGITAL_INTERFACE_NAMES.get(final.raw[20] & 15, f"code {final.raw[20] & 15}")
        add(
            "digital_interface_mismatch",
            f"Digital interface differs from the target display (requested {new_if}, original {old_if}).",
            location="Base block byte 20",
            remediation=f"Restore digital interface to {old_if} or undefined.",
        )
    if not original.raw[20] & 128 and (original.raw[20] ^ final.raw[20]) & 0x70:
        add(
            "analog_signal_mismatch",
            f"Analog voltage or blanking setup differs from the target display "
            f"(byte 20: 0x{final.raw[20]:02X} vs original 0x{original.raw[20]:02X}).",
            location="Base block byte 20",
            remediation="Restore base block byte 20 voltage/setup bits.",
        )
    product = final.product_information
    if new.product_ids - old.product_ids or (
        product and (not original.product_information or product.identifier != original.product_information.identifier)
    ):
        old_id = original.product_information.identifier if original.product_information else "none"
        new_id = product.identifier if product else ", ".join(sorted(new.product_ids - old.product_ids))
        add(
            "cta_product_id_mismatch",
            f"CTA product identifier differs from the target (requested {new_id}, original {old_id}).",
            remediation="Keep the original CTA Product Information identifier.",
        )
    if new_ident := new.identities - old.identities:
        add(
            "displayid_identity_mismatch",
            f"DisplayID product identity differs from the target "
            f"(new: {sorted(new_ident)}, original: {sorted(old.identities) or 'none'}).",
            remediation="Restore the original DisplayID product identity record.",
        )
    try:
        check_cid_match(original, final)
    except ValueError as exc:
        add("cid_manufacturer_mismatch", str(exc), remediation="Match the original CID manufacturer ID.")
    if new_addr := new.addresses - old.addresses:
        add(
            "hdmi_physical_address_mismatch",
            f"HDMI physical address differs from the target "
            f"(requested {', '.join(sorted(new_addr))}, original {', '.join(sorted(old.addresses)) or 'none'}).",
            remediation="Restore the original HDMI VSDB physical address.",
        )
    if added_spk := new.linux_speaker_issues(final, original) - old.linux_speaker_issues(original):
        add(
            "linux_speaker_block_empty",
            f"The first Linux block has no usable speaker positions. {min(added_spk)}",
            remediation="Add a nonempty Speaker Allocation Data Block in the first CTA block.",
        )
    for name, bits in new.flags.items():
        old_bits = old.flags.get(name, 0)
        added_bits = bits & ~old_bits
        if added_bits:
            decoded = _decode_flag_diff(name, added_bits, old_bits, bits)
            add(
                f"capability_flag:{name}",
                f"Original display does not advertise the requested {decoded}.",
                remediation="Revert the newly enabled feature flag or save as an offline draft.",
            )
    if new_panels := new.panel_profiles - old.panel_profiles:
        features, w, h, chrom = sorted(new_panels)[0]
        scan = "non-standard scan" if features & 3 else "normal scan"
        coords = "CIE 1976 u'v'" if features & 0x40 else "CIE 1931 xy"
        speakers = "no integrated speakers" if features & 0x04 else "integrated speakers"
        add(
            "displayid_panel_profile_mismatch",
            f"Original display does not advertise this DisplayID 2.x panel profile "
            f"({w}×{h}, {scan}, {coords}, {speakers}, chromaticity {chrom}).",
            remediation="Restore the original DisplayID 2.x display parameters.",
        )
    previous, requested = cta_420_vics(original), cta_420_vics(final)
    if added_half := (new.half - old.half) | (requested - previous):
        labels = ", ".join(_vic_text(v) for v in sorted(added_half))
        add(
            "cta_420_unsupported",
            f"4:2:0 advertised for video mode(s) without original 4:2:0 support: {labels}.",
            remediation="Remove the new 4:2:0 map/block entry for those VICs.",
        )
    if previous and not requested and any(i.ycbcr420 for i in new.interfaces):
        add(
            "displayid_420_unverified",
            "Cannot verify DisplayID 4:2:0 support beyond the original CTA timing set.",
            remediation="Retain the CTA 4:2:0 restriction or clear DisplayID interface 4:2:0 support.",
        )
    if added_drm_half := new.drm_half - previous - old.drm_half:
        labels = ", ".join(_vic_text(v) for v in sorted(added_drm_half))
        add(
            "drm_420_unsupported",
            f"Linux DRM would enable 4:2:0 for unsupported video mode(s): {labels}.",
            remediation="Adjust the 4:2:0 capability map order so DRM maps only supported VICs.",
        )
    if added_stereo := new.stereo - old.stereo:
        parts = [
            f"{_vic_text(vic)} {_HDMI_3D_STRUCTURE_NAMES.get(struct, f'structure {struct}')} (detail {detail})"
            for vic, struct, detail in sorted(added_stereo)
        ]
        add(
            "hdmi_3d_unsupported",
            f"HDMI 3D structure exceeds original support: {', '.join(parts)}.",
            remediation="Remove the newly added HDMI 3D structure entries.",
        )
    if added_drm_stereo := (new.drm_stereo - old.drm_stereo).difference(old.stereo):
        parts = [
            f"{_vic_text(vic)} {_HDMI_3D_STRUCTURE_NAMES.get(struct, f'structure {struct}')} (detail {detail})"
            for vic, struct, detail in sorted(added_drm_stereo)
        ]
        add(
            "drm_3d_unsupported",
            f"Linux DRM would enable HDMI 3D for unsupported video mode(s): {', '.join(parts)}.",
            remediation="Check the first 16 SVD positions referenced by the HDMI VSDB 3D mask.",
        )
    if added_vfdb := new.video_format_420 - old.video_format_420:
        pairs = ", ".join(f"RID {rid} @ {rate} Hz" for rid, rate in sorted(added_vfdb))
        add(
            "vfdb_420_unsupported",
            f"Original display does not advertise 4:2:0 for video format(s): {pairs}.",
            remediation="Clear the 4:2:0 flag on the Video Format Data Block or remove the added format.",
        )
    if promoted_420 := (old.half - old.full).intersection(new.full):
        labels = ", ".join(_vic_text(v) for v in sorted(promoted_420))
        add(
            "cta_420_only_promoted",
            f"The original display advertises {labels} only in 4:2:0, not full-rate RGB/4:4:4.",
            remediation="Move the VIC back to the 4:2:0-only Video Data Block.",
        )
    if added_dhdr := new.dynamic_hdr - old.dynamic_hdr:
        types = ", ".join(f"type 0x{code:04X}" for code, _ in sorted(added_dhdr))
        add(
            "dynamic_hdr_unsupported",
            f"New dynamic HDR metadata ({types}) is not supported by the original display.",
            remediation="Restore the original HDR Dynamic Metadata Data Block.",
        )
    if new.video_suffixes - old.video_suffixes or any(
        suffix and old.first_video_suffix.get(tag) != suffix for tag, suffix in new.first_video_suffix.items()
    ):
        add(
            "cta_video_suffix_unverified",
            "Cannot verify new trailing bytes in CTA video capability or colorimetry data.",
            remediation="Preserve the original trailing bytes or save as an offline draft.",
        )
    for amd in new.amd:
        if not any(_amd_subset(amd, source) for source in old.amd):
            add(
                "amd_freesync_exceeded",
                _amd_diff_text(amd, old.amd),
                remediation="Keep the AMD FreeSync range and flags within the original advertisement.",
            )
    check_vision_order = bool(new.vision_order) and any(
        v.version == 0 and v.profile is None and len(v.raw_payload) == 24 for v in old.vision_order
    )
    if check_vision_order and (
        len(new.vision_order) != len(old.vision_order)
        or any(
            not _vision_subset(current, prior)
            for current, prior in zip(new.vision_order, old.vision_order, strict=True)
        )
    ):
        add(
            "dolby_vision_long_v0_order",
            "Cannot verify a changed Dolby Vision sequence containing a long v0 record. "
            "Restore the original Dolby Vision block order, or remove Dolby Vision altogether.",
            remediation="Keep the original Dolby Vision sequence unchanged, or remove Dolby Vision altogether.",
        )
    if not new.retains_opaque_order(old) or new.first_vendor.items() - old.first_vendor.items():
        add(
            "vendor_data_unverified",
            "Cannot verify the changed vendor-specific data or device record against the original display.",
            remediation="Preserve the original vendor block bytes and order, or save as an offline draft.",
        )
    if new.legacy_cta - old.legacy_cta:
        add(
            "legacy_cta_changed",
            "Cannot verify a change to legacy CTA data before or overlapping detailed timings.",
            remediation="Restore the original legacy CTA extension bytes.",
        )
    tail = new.legacy_after_vision
    if tail and old.legacy_after_vision[-len(tail):] != tail:
        add(
            "dolby_vision_legacy_tail",
            "Cannot verify a newly exposed legacy CTA record after a Dolby Vision change.",
            remediation="Keep the original order of CTA blocks after the Dolby Vision VSDB.",
        )
    if new.last_vision_low_latency and (not old.last_vision_low_latency or tail != old.legacy_after_vision):
        add(
            "dolby_vision_low_latency_changed",
            "Cannot verify Dolby Vision low latency in the last eligible CTA block.",
            remediation="Restore the original Dolby Vision block placement and low-latency bit.",
        )
    if new.opaque_displayid - old.opaque_displayid:
        tags = ", ".join(f"0x{tag:02X}" for tag, _, _ in sorted(new.opaque_displayid - old.opaque_displayid))
        add(
            "opaque_displayid_changed",
            f"Cannot verify changed DisplayID record (opaque tag(s) {tags}) against the original display.",
            remediation="Preserve the original DisplayID record bytes or save as an offline draft.",
        )
    old_tile, new_tile = drm_tile(original), drm_tile(final)
    if new_tile is not None and new_tile != old_tile:
        # D3.17: Editing tile topology requires explicit trial-confirmable opt-in.
        old_grid = f"{(old_tile[0][1] >> 4) + 1}×{(old_tile[0][1] & 15) + 1}" if old_tile else "none"
        new_grid = f"{(new_tile[0][1] >> 4) + 1}×{(new_tile[0][1] & 15) + 1}"
        add(
            "displayid_tile_topology_changed",
            f"DisplayID tile topology selected by Linux DRM changed (grid {old_grid} → {new_grid}). "
            "Confirm explicitly for a supervised timed trial and verify multi-tile monitor stitching.",
            tier="trial_confirmable",
            remediation="Restore the original tile topology if the desktop splits into separate tiles.",
            confirmable=True,
        )
    if new.room_count > old.room_count or new.speakers - old.speakers:
        detail = []
        if new.room_count > old.room_count:
            detail.append(f"room speaker count {new.room_count} > original {old.room_count}")
        if added_locs := new.speakers - old.speakers:
            detail.append(f"new speaker location(s) {sorted(added_locs)}")
        add(
            "speaker_config_exceeded",
            f"Speaker configuration exceeds the original display profile ({'; '.join(detail)}).",
            remediation="Keep speaker count and active speaker locations within the original configuration.",
        )
    for index, device in enumerate(new.devices):
        device_sources = old.devices if index else old.devices[:1]
        if device not in device_sources and not any(_device_subset(device, source) for source in device_sources):
            add(
                "vesa_dddb_exceeded",
                f"VESA display device descriptor exceeds the original display profile "
                f"(clock {device.min_clock_mhz}–{device.max_clock_mhz} MHz, "
                f"input depth {device.interface_bit_depth}-bit, panel depth {device.display_bit_depth}-bit).",
                remediation="Restore the original VESA Display Device Data Block fields.",
            )
    for version, profiles in new.vision.items():
        originals = old.vision.get(version, [])
        for index, vision in enumerate(profiles):
            candidates = originals if index else originals[:1]
            if not any(_vision_subset(vision, source) for source in candidates):
                add(
                    "dolby_vision_exceeded",
                    _vision_diff_text(vision, candidates),
                    remediation="Keep Dolby Vision fields within the original advertised profile.",
                )
    for frames in new.frames:
        if not any(_frames_subset(frames, source) for source in old.frames):
            add(
                "infoframe_exceeded",
                f"InfoFrame capabilities exceed the original display profile "
                f"(additional VSIFs: {frames.additional_vsifs}).",
                remediation="Restore the original InfoFrame Data Block entries.",
            )
    for index, streams in enumerate(new.multistream):
        sources = old.multistream if index else old.multistream[:1]
        if not any(_multistream_subset(streams, source) for source in sources):
            add(
                "hdmi_audio_exceeded",
                f"HDMI audio streams exceed the original display profile (max streams: {streams.max_streams}).",
                remediation="Keep HDMI Audio Data Block streams and descriptors within the original profile.",
            )
    for descriptor in new.audio:
        if not any(_same_audio_profile(descriptor, source) for source in old.audio):
            reason = _audio_exceed_reason(descriptor, old.audio)
            add(
                "cta_audio_exceeded",
                f"Audio format {descriptor.format_code} exceeds the original display profile "
                f"({_audio_codec_name(descriptor)}: {reason}).",
                remediation="Keep audio channels, rates, bit depths, and bitrates within the original descriptor.",
            )
    for interface in new.interfaces:
        if not any(_interface_subset(interface, source) for source in old.interfaces):
            add(
                "displayid_interface_exceeded",
                f"DisplayID interface capabilities exceed the original display profile "
                f"(RGB {interface.rgb}, 4:4:4 {interface.ycbcr444}, "
                f"4:2:2 {interface.ycbcr422}, 4:2:0 {interface.ycbcr420}).",
                remediation="Keep DisplayID interface depths and color/EOTF flags within the original profile.",
            )
    for levels in new.luminance:
        if not levels.supported_by(old.luminance):
            kind = "native luminance" if levels.mode is not None else "SDR brightness"
            add(
                "displayid_luminance_exceeded",
                f"DisplayID {kind} ({levels.minimum}–{levels.full}/{levels.peak} cd/m²) "
                "exceeds the original display profile.",
                remediation="Keep luminance values within the original display's range.",
            )
    if conflicts := _sdr_conflicts(new.luminance) - _sdr_conflicts(old.luminance):
        label, value, limit = sorted(conflicts)[0]
        add(
            "displayid_sdr_native_conflict",
            f"DisplayID SDR brightness conflicts with the panel's native luminance "
            f"({label} {value:g} cd/m² vs native limit {limit:g} cd/m²).",
            remediation="Adjust SDR brightness bounds so they sit within the native luminance range.",
        )
    for span in new.ranges:
        if span not in old.ranges and not any(_within(span, source) for source in old.ranges):
            prior_text = "; ".join(_range_summary(s) for s in old.ranges) or "none"
            add(
                "displayid_range_exceeded",
                f"DisplayID timing range ({_range_summary(span)}) exceeds the original display profile ({prior_text}).",
                remediation="Narrow the DisplayID timing range to fit within the original range.",
            )
    for band in new.adaptive:
        if band not in old.adaptive and not any(_adaptive_subset(band, source) for source in old.adaptive):
            prior_text = "; ".join(f"{b.min_hz}–{b.max_hz} Hz" for b in old.adaptive) or "none"
            add(
                "displayid_adaptive_sync_exceeded",
                f"DisplayID adaptive sync ({band.min_hz}–{band.max_hz} Hz) exceeds the original display profile "
                f"({prior_text}).",
                remediation="Keep Adaptive-Sync refresh bounds and flags within the original descriptor.",
            )
    return issues


def _in_range(s: Signal, span: DisplayIdRange, previous: DisplayIdRange | None = None) -> bool:
    vblank = s.v_blanking // (2 if s.interlaced else 1)
    min_v_ok = not span.min_hz or rate_within_integer_bounds(s.floor_hz, s.floor_hz, span.min_hz, float("inf"))
    max_v_ok = not span.max_hz or rate_within_integer_bounds(s.ceiling_hz, s.ceiling_hz, 0.0, span.max_hz)
    min_h_ok = not span.min_h_khz or h_rate_within_integer_bounds(s.h_rate_khz, span.min_h_khz, float("inf"))
    max_h_ok = not span.max_h_khz or h_rate_within_integer_bounds(s.h_rate_khz, 0.0, span.max_h_khz)
    checks = (
        ("min_clock_khz", s.pixel_clock_khz >= span.min_clock_khz),
        ("max_clock_khz", s.pixel_clock_khz <= span.max_clock_khz),
        # Match the E-EDID nominal integer rounding policy (D3.2).
        ("min_hz", min_v_ok),
        ("max_hz", max_v_ok),
        ("interlaced", not s.interlaced or span.interlaced is True),
        ("min_h_khz", min_h_ok),
        ("max_h_khz", max_h_ok),
        ("min_h_blank", s.h_blanking >= (span.min_h_blank or 0)),
        ("min_v_blank", vblank >= (span.min_v_blank or 0)),
    )
    return all(ok or (previous is not None and getattr(span, key) == getattr(previous, key)) for key, ok in checks)


def timing_ranges(document: EdidData) -> list[DisplayIdRange]:
    """Static DisplayID 1.x ranges, or DisplayID 2.x 0x25 bounds when no base 0xFD exists."""
    static = [
        r for e in document.extensions if isinstance(e.decoded, DisplayIdBlock) and e.decoded.version_major == 1
        for r in e.decoded.timing_ranges if r.min_h_khz is not None
    ]
    if static or document.base.display_range_limits is not None:
        return static
    return [
        r for e in document.extensions if isinstance(e.decoded, DisplayIdBlock) and e.decoded.version_major == 2
        for r in e.decoded.timing_ranges if r.min_h_khz is None and r.max_clock_khz > 0
    ]


def _range_mismatch_reasons(s: Signal, span: DisplayIdRange, *, added: bool) -> list[str]:
    vblank = s.v_blanking // (2 if s.interlaced else 1)
    reasons: list[str] = []
    if s.pixel_clock_khz < span.min_clock_khz:
        reasons.append(f"clock {float(s.pixel_clock_khz) / 1000:.3f} MHz < min {span.min_clock_khz / 1000:g} MHz")
    if s.pixel_clock_khz > span.max_clock_khz:
        reasons.append(f"clock {float(s.pixel_clock_khz) / 1000:.3f} MHz > max {span.max_clock_khz / 1000:g} MHz")
    if span.min_hz and not rate_within_integer_bounds(s.floor_hz, s.floor_hz, span.min_hz, float("inf")):
        reasons.append(f"vertical {s.floor_hz:.3f} Hz < min {span.min_hz} Hz")
    if span.max_hz and not rate_within_integer_bounds(s.ceiling_hz, s.ceiling_hz, 0.0, span.max_hz):
        reasons.append(f"vertical {s.ceiling_hz:.3f} Hz > max {span.max_hz} Hz")
    if s.interlaced and span.interlaced is not True:
        reasons.append("interlaced timing is not allowed by this range")
    if span.min_h_khz and not h_rate_within_integer_bounds(s.h_rate_khz, span.min_h_khz, float("inf")):
        reasons.append(f"horizontal {s.h_rate_khz:.3f} kHz < min {span.min_h_khz:g} kHz")
    if span.max_h_khz and not h_rate_within_integer_bounds(s.h_rate_khz, 0.0, span.max_h_khz):
        reasons.append(f"horizontal {s.h_rate_khz:.3f} kHz > max {span.max_h_khz:g} kHz")
    if s.h_blanking < (span.min_h_blank or 0):
        reasons.append(f"H blanking {s.h_blanking} px < min {span.min_h_blank} px")
    if vblank < (span.min_v_blank or 0):
        reasons.append(f"V blanking {vblank} lines < min {span.min_v_blank} lines")
    if added and span.discrete:
        reasons.append("range is marked discrete (supports only separately listed timings)")
    return reasons


def check_displayid_timing(
    s: Signal, limits: list[DisplayIdRange], *, added: bool = False, previous: list[DisplayIdRange] | None = None,
) -> None:
    """One range must cover the whole signal. A discrete span lists supported modes separately."""
    if not limits or any(_in_range(s, r) and not (added and r.discrete) for r in limits):
        return
    # Keep a pre-existing discrepancy only while every offending bound
    # stays unchanged. Losing the one matching alternative is a new fault.
    if previous and not any(_in_range(s, r) for r in previous) and any(
        _within(r, source) and _in_range(s, r, source) for r in limits for source in previous
    ):
        return
    details = []
    for index, span in enumerate(limits, 1):
        reasons = _range_mismatch_reasons(s, span, added=added)
        label = f"range {index} ({_range_summary(span)})"
        details.append(f"{label}: {', '.join(reasons) or 'not covered'}")
    raise ValueError(
        f"Timing {s.label} is outside DisplayID timing ranges ({'; '.join(details)}). "
        "Adjust the timing to fit within the advertised range or save as an offline draft."
    )
