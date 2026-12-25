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

from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES
from .parser import AUDIO_EXTENSION_NAMES, CtaBlock, DisplayIdBlock, EdidData, ShortAudioDescriptor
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
    return f"vendor-specific tag {row.tag} ({row.payload.hex(' ')})"


def _cta_timing_issues(row: _Record, document: EdidData) -> Iterator[str]:
    """CTA-861-I §7.5.17.1–3 as amended by CTA-861.7, pp. 5–6."""
    base = document.base
    p = row.payload
    if len(p) < 2 or p[0] not in (0x22, 0x23, 0x2A):
        return
    tag, flags = p[:2]
    if issue := displayid_timing_issue(tag, flags, cta=True):
        if tag == 0x22 and flags & 8:
            yield f"CTA Type VII reserves the DisplayID DSC pass-through flag (payload {p.hex(' ')})"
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
            if (not t.interlaced and not t.stereo and t.pixel_clock_khz <= 655350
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
                yield f"CTA Type VIII uses a zero-extended DMT ID {code} instead of a Standard Timing pair"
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
            yield "HDMI DisplayID extensions must follow all CTA extensions"
        if ext.index <= count:
            continue
        # A map lists only the next 126 tags. Its last byte is the checksum.
        mapping = document.extension(1 if ext.index <= 127 else 128)
        offset = ext.index - mapping.index
        if mapping.tag != 0xF0 or not 1 <= offset <= 126 or mapping.raw[offset] != ext.tag:
            yield "HDMI DisplayID extension must be counted by HF-EEODB or listed in a block map"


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
            yield f"Original display does not advertise the DisplayPort DSC target of {target:g} bits per pixel"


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
        raise ValueError("Conflicting CID manufacturer identifiers. Review the product identification records.")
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
                        f"DisplayID 4:2:0 minimum pixel rate {rate} kHz must be zero "
                        "when CTA restricts 4:2:0 timings"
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
        errors.append("The editor’s HDMI profile for CTA LPCM 3D audio requires a Room Configuration Data Block")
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


def check_declarations(original: EdidData, final: EdidData, *, activation: bool = False) -> None:
    """Preserve existing quirks, but do not create or multiply them."""
    # Point to a reserved field even if it was added in a duplicate block.
    flags = _reserved_colorimetry(final) - _reserved_colorimetry(original)
    if flags:
        raise ValueError(f"CTA-861.7 reserves colorimetry bit MD{min(flags)}. Save new flags as an offline draft.")
    if repeats := _repeated_video_entries(final) - _repeated_video_entries(original):
        tag, vic = min(repeats)
        kind = "regular" if tag == 2 else "4:2:0-only"
        raise ValueError(f"Repeated CTA VIC {vic} in one {kind} TV resolution list requires an offline draft")
    _check_adaptive_data(original, final)
    if _unsupported_cta_collections(final) - _unsupported_cta_collections(original):
        raise ValueError("Unsupported DisplayID CTA collection header. Keep the original record or repair it.")
    # An inherited invalid PNP field is no longer the same device ID after a product edit.
    if (original.raw[10:12] != final.raw[10:12]
            and (final.raw[8] & 128 or not final.base.manufacturer_id.isalpha())):
        raise ValueError("A device ID with a reserved bit or nonletter manufacturer codes requires an offline draft")
    issues = declaration_issues(final, original=original, activation=activation)
    added = Counter(issues) - Counter(declaration_issues(original))
    if added:
        raise ValueError(next(iter(added)))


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
                self.flag("HDMI VRR without the MDelta rate-of-change preference", 1)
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


def check_hardware_claims(original: EdidData, final: EdidData) -> None:
    """Reject new signal formats or device identities without original evidence."""
    if _drm_non_desktop(original) != _drm_non_desktop(final):
        raise ValueError("Changing the display's Linux non-desktop designation requires offline editing")
    if drm_mso(original)[1] != drm_mso(final)[1]:
        raise ValueError("Changing the Linux eDP multi-SST pixel overlap requires offline editing")
    if original.raw[20] & 128 and original.base.edid_revision < 3 and original.raw[20] != final.raw[20]:
        raise ValueError("Changing the digital input byte before EDID 1.3 requires offline editing")
    _check_profiles(original, final, _Claims.read(original), _Claims.read(final))
    if _unsupported_cta_collections(original):
        # Check the Linux-visible order above, including opaque vendor sequences.
        # Also require independent evidence for claims promoted out of unknown
        # wrappers. Do not renumber the SVDs or change which fields Linux reads.
        _check_profiles(original, final, _Claims.read(original, supported_only=True),
                        _Claims.read(final, supported_only=True))


def _check_profiles(original: EdidData, final: EdidData, old: _Claims, new: _Claims) -> None:
    if (original.raw[20] & 128 and original.base.edid_revision >= 4
            and (final.raw[20] & 15) not in (0, original.raw[20] & 15)):
        raise ValueError("Digital interface differs from the target display")
    if not original.raw[20] & 128 and (original.raw[20] ^ final.raw[20]) & 0x70:
        raise ValueError("Analog voltage or blanking differs from the target display")
    # The first PIDB supplies the display name. Later records must not
    # introduce a new identifier even when a duplicate was already present.
    product = final.product_information
    if new.product_ids - old.product_ids or (
        product and (not original.product_information or product.identifier != original.product_information.identifier)
    ):
        raise ValueError("CTA product identifier differs from the target")
    if new.identities - old.identities:
        raise ValueError("DisplayID product identity differs from the target")
    check_cid_match(original, final)
    if new.addresses - old.addresses:
        raise ValueError("HDMI physical address differs from the target")
    if added := new.linux_speaker_issues(final, original) - old.linux_speaker_issues(original):
        raise ValueError(f"The first Linux block has no usable speaker positions. {min(added)}")
    for name, bits in new.flags.items():
        if bits & ~old.flags.get(name, 0):
            raise ValueError(f"Original display does not advertise the requested {name}")
    if new.panel_profiles - old.panel_profiles:
        raise ValueError("Original display does not advertise this DisplayID 2.x panel profile (scan, speakers, "
                         "native pixel counts and colors)")
    previous, requested = cta_420_vics(original), cta_420_vics(final)
    if new.half - old.half or requested - previous:
        raise ValueError("4:2:0 advertised for a video mode without original 4:2:0 support")
    if previous and not requested and any(i.ycbcr420 for i in new.interfaces):
        raise ValueError("Cannot verify 4:2:0 support beyond the original CTA timing set")
    # Permit a repair to the display's advertised set and preserve any
    # inherited interpretation, but never add a new unsupported DRM mode.
    if new.drm_half - previous - old.drm_half:
        raise ValueError("Linux DRM would enable 4:2:0 for an unsupported video mode")
    if new.stereo - old.stereo:
        raise ValueError("HDMI 3D structure exceeds the original support for a video mode")
    if (new.drm_stereo - old.drm_stereo).difference(old.stereo):
        raise ValueError("Linux DRM would enable HDMI 3D for an unsupported video mode")
    if new.video_format_420 - old.video_format_420:
        raise ValueError("Original display does not advertise 4:2:0 for this timing")
    if (old.half - old.full).intersection(new.full):
        raise ValueError("The original display advertises this video mode only in 4:2:0")
    if new.dynamic_hdr - old.dynamic_hdr:
        raise ValueError("New dynamic HDR metadata is not supported by the original display")
    if new.video_suffixes - old.video_suffixes or any(
        suffix and old.first_video_suffix.get(tag) != suffix for tag, suffix in new.first_video_suffix.items()
    ):
        raise ValueError("Cannot verify new trailing bytes in CTA video capability or colorimetry data")
    for amd in new.amd:
        if not any(_amd_subset(amd, source) for source in old.amd):
            raise ValueError("AMD display features differ from or exceed the original display profile")
    # Amlogic U-Boot decodes CTA length 0x19 as v0 and overwrites one
    # profile across versions. Keep the sequence for first/last readers
    # when this opaque layout occurs, or remove Dolby Vision altogether.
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
        raise ValueError("Cannot verify a changed Dolby Vision sequence containing a long v0 record")
    if not new.retains_opaque_order(old) or new.first_vendor.items() - old.first_vendor.items():
        raise ValueError("Cannot verify the changed vendor-specific data or device record against the original display")
    if new.legacy_cta - old.legacy_cta:
        raise ValueError("Cannot verify a change to legacy CTA data before or overlapping detailed timings")
    # Any visible legacy prefix after the last known profile could overwrite
    # it. Without decoding private data, only a retained suffix of that list
    # cannot expose an earlier legacy selector. A known low-latency profile
    # must also keep every possible later override.
    tail = new.legacy_after_vision
    if tail and old.legacy_after_vision[-len(tail):] != tail:
        raise ValueError("Cannot verify a newly exposed legacy CTA record after a Dolby Vision change")
    if new.last_vision_low_latency and (not old.last_vision_low_latency or tail != old.legacy_after_vision):
        raise ValueError("Cannot verify Dolby Vision low latency in the last eligible CTA block")
    if new.opaque_displayid - old.opaque_displayid:
        raise ValueError("Cannot verify a changed DisplayID record against the original display")
    if (tile := drm_tile(final)) is not None and tile != drm_tile(original):
        raise ValueError("Changing the tile topology selected by Linux DRM requires offline editing")
    if new.room_count > old.room_count or new.speakers - old.speakers:
        raise ValueError("Speaker configuration exceeds the original display profile")
    for index, device in enumerate(new.devices):
        # CTA-861-I §7.6. An ignored DDDB cannot authorize a wider first device record.
        device_sources = old.devices if index else old.devices[:1]
        if device not in device_sources and not any(_device_subset(device, source) for source in device_sources):
            raise ValueError("VESA display device exceeds the original display profile")
    for version, profiles in new.vision.items():
        # CTA-861-I section 7.6. Each known version has its own first effective profile.
        originals = old.vision.get(version, [])
        for index, vision in enumerate(profiles):
            candidates = originals if index else originals[:1]
            if not any(_vision_subset(vision, source) for source in candidates):
                raise ValueError("Dolby Vision capabilities differ from or exceed the original display profile")
    for frames in new.frames:
        if not any(_frames_subset(frames, source) for source in old.frames):
            raise ValueError("InfoFrame capabilities exceed the original display profile")
    for index, streams in enumerate(new.multistream):
        # CTA-861-I §7.6 applies the same first-block rule to the HDMI ADB.
        sources = old.multistream if index else old.multistream[:1]
        if not any(_multistream_subset(streams, source) for source in sources):
            raise ValueError("HDMI audio streams exceed the original display profile")
    for descriptor in new.audio:
        if not any(_same_audio_profile(descriptor, source) for source in old.audio):
            raise ValueError(f"Audio format {descriptor.format_code} exceeds the original display profile")
    for interface in new.interfaces:
        if not any(_interface_subset(interface, source) for source in old.interfaces):
            raise ValueError("DisplayID interface capabilities exceed the original display profile")
    for levels in new.luminance:
        if not levels.supported_by(old.luminance):
            kind = "native luminance" if levels.mode is not None else "SDR brightness"
            raise ValueError(f"DisplayID {kind} exceeds the original display profile")
    if _sdr_conflicts(new.luminance) - _sdr_conflicts(old.luminance):
        raise ValueError("DisplayID SDR brightness conflicts with the panel's native luminance")
    for span in new.ranges:
        if span not in old.ranges and not any(_within(span, source) for source in old.ranges):
            raise ValueError("DisplayID timing range exceeds the original display profile")
    for band in new.adaptive:
        if band not in old.adaptive and not any(_adaptive_subset(band, source) for source in old.adaptive):
            raise ValueError("DisplayID adaptive sync exceeds the original display profile")


def _in_range(s: Signal, span: DisplayIdRange, previous: DisplayIdRange | None = None) -> bool:
    vblank = s.v_blanking // (2 if s.interlaced else 1)
    checks = (
        ("min_clock_khz", s.pixel_clock_khz >= span.min_clock_khz),
        ("max_clock_khz", s.pixel_clock_khz <= span.max_clock_khz),
        # Match the E-EDID safety policy for edited limits, including nominal CTA rates.
        ("min_hz", s.floor_hz >= span.min_hz),
        ("max_hz", s.ceiling_hz <= span.max_hz),
        ("interlaced", not s.interlaced or span.interlaced is True),
        ("min_h_khz", not span.min_h_khz or s.h_rate_khz >= span.min_h_khz),
        ("max_h_khz", not span.max_h_khz or s.h_rate_khz <= span.max_h_khz),
        ("min_h_blank", s.h_blanking >= (span.min_h_blank or 0)),
        ("min_v_blank", vblank >= (span.min_v_blank or 0)),
    )
    return all(ok or (previous is not None and getattr(span, key) == getattr(previous, key)) for key, ok in checks)


def timing_ranges(document: EdidData) -> list[DisplayIdRange]:
    """Static DisplayID 1.x ranges. Dynamic 2.x ranges describe adaptive operation."""
    return [r for e in document.extensions if isinstance(e.decoded, DisplayIdBlock) and e.decoded.version_major == 1
            for r in e.decoded.timing_ranges if r.min_h_khz is not None]


def check_displayid_timing(
    s: Signal, limits: list[DisplayIdRange], *, added: bool = False, previous: list[DisplayIdRange] | None = None,
) -> None:
    """One static range must cover the whole signal. A discrete span lists supported modes separately."""
    if not limits or any(_in_range(s, r) and not (added and r.discrete) for r in limits):
        return
    # Keep a pre-existing discrepancy only while every offending bound
    # stays unchanged. Losing the one matching alternative is a new fault.
    if previous and not any(_in_range(s, r) for r in previous) and any(
        _within(r, source) and _in_range(s, r, source) for r in limits for source in previous
    ):
        return
    raise ValueError(f"Timing {s.label} outside DisplayID timing ranges")
