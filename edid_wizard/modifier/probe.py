"""Probing-oriented document modifiers for color format, bit depth, HDR, and audio budget."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

from .._invariants import validate_complete_edid
from ..layout import (
    Record,
    collections,
    cta_collection,
    cta_descriptors,
    cta_records,
    displayid_records,
    encode_cta,
    requires_basic_audio,
)
from ..parser import OUI_HDMI, CtaBlock, EdidData
from ..parser._cta_audio import parse_audio_data_block
from ..parser._cta_aux import HDR10_PREFIX
from ..parser.cta import HF_FLAGS, OUI_DOLBY, _parse_hf_vsdb
from ..parser.displayid import (
    _RGB_DEPTHS,
    displayid_record_label,
    displayid_tag_issue,
    displayid_timing_issue,
    displayid_version_issue,
    validate_displayid_record,
)
from ..parser.models import ShortAudioDescriptor
from ..signals import displayid_slots, inventory, video_code
from ._common import rebind
from ._cta_audio import _sad
from ._cta_records import (
    enable_basic_audio,
    indexed_records,
    rewrite_collections,
    rewrite_indexed_collections,
)
from ._cta_video import _vics, remap_video_references
from ._descriptors import boolean
from ._displayid_section import _Section
from ._refresh import rewrite_displayid
from .base import set_base_features
from .blocks import set_cta_header
from .hdmi import _bit, _deep_color_payload, _is_forum

__all__ = [
    "force_rgb_444",
    "remove_hdr_vendor_block",
    "strip_audio_for_bandwidth",
    "unlock_color_depth",
]

_TARGET_BIT_DEPTH_CODE: dict[int, int] = {8: 2, 10: 3, 12: 4}
_HDR_VENDOR_TARGETS: dict[str, tuple[str, bytes]] = {
    "dolby_vision": ("Dolby Vision", b"\x01" + OUI_DOLBY),
    "hdr10_plus": ("HDR10+", HDR10_PREFIX),
}
_MINIMAL_STEREO_SAD = _sad(
    1,
    2,
    [48.0],
    max_bitrate_kbps=None,
    bit_depths=[16],
    profile=None,
    format_code_extension=None,
    format_flags=None,
    level=None,
    codec_flags=None,
)
_MINIMAL_STEREO_WIRE = encode_cta(1, _MINIMAL_STEREO_SAD)


def _validate_displayid_sections(
    edid: EdidData,
    target_tags: frozenset[int],
    *,
    check_timing_flags: bool = False,
) -> None:
    """Fail closed on unsupported DisplayID section versions or malformed target records."""
    for ext in edid.extensions:
        if ext.tag != 0x70:
            continue
        if version_issue := displayid_version_issue(ext.raw[1]):
            raise ValueError(version_issue)
        for row in displayid_records(ext.raw):
            if row.tag not in target_tags:
                continue
            if tag_issue := displayid_tag_issue(ext.raw[1], row.tag):
                raise ValueError(f"{displayid_record_label(row.tag)}: {tag_issue}")
            if (
                check_timing_flags
                and row.tag in (0x22, 0x23, 0x2A)
                and (timing_issue := displayid_timing_issue(row.tag, row.revision or 0))
            ):
                raise ValueError(timing_issue)
            validate_displayid_record(row, content=True)


def _clear_displayid_timing_420(tag: int, flags: int, data: bytes, *, cta: bool = False) -> tuple[int, bytes]:
    """Clear YCbCr 4:2:0 flags on DisplayID 2.x Type VII, VIII, and X timing records."""
    if issue := displayid_timing_issue(tag, flags, cta=cta):
        raise ValueError(issue)
    revision = flags & 7
    if tag == 0x22:
        if revision < 2:
            return flags, data
        slots = [
            slot[:3] + bytes([slot[3] & ~0x80]) + slot[4:] if slot[3] & 0x80 else slot
            for slot in displayid_slots(tag, flags, data)
        ]
        return flags, b"".join(slots)
    if tag == 0x23:
        if revision == 1 and flags & 0x20:
            return flags & ~0x20, data
        return flags, data
    if tag == 0x2A:
        slots = [
            bytes([slot[0] & ~0x80]) + slot[1:] if slot[0] & 0x80 else slot
            for slot in displayid_slots(tag, flags, data)
        ]
        return flags, b"".join(slots)
    return flags, data


def _set_cta_color_flags(edid: EdidData, *, strip_y422: bool, strip_y444: bool) -> EdidData:
    before = edid
    result = edid
    for ext in edid.extensions:
        if ext.tag != 2 or not isinstance(ext.decoded, CtaBlock) or ext.decoded.revision < 2:
            continue
        current = result.extension(ext.index).decoded
        if not isinstance(current, CtaBlock):
            continue
        drop_422 = False if (strip_y422 and current.ycbcr422) else None
        drop_444 = False if (strip_y444 and current.ycbcr444) else None
        if drop_422 is not None or drop_444 is not None:
            result = set_cta_header(
                result.with_extension(ext.index),
                ycbcr422=drop_422,
                ycbcr444=drop_444,
            )
    return rebind(before, result) if result is not before else result


def force_rgb_444(
    edid: EdidData,
    *,
    strip_y422: bool = True,
    strip_y420: bool = True,
    strip_y444: bool = False,
) -> EdidData:
    """Strip advertised YCbCr subsampling declarations so drivers favor full RGB 4:4:4."""
    boolean("strip_y422", strip_y422)
    boolean("strip_y420", strip_y420)
    boolean("strip_y444", strip_y444)
    validate_complete_edid(edid.raw)

    result = edid
    features = result.base.features
    if result.base.raw[18:20] == b"\x01\x04" and features is not None and features.video_input.is_digital:
        color_code = (result.base.raw[24] >> 3) & 3
        new_color = color_code
        if strip_y422:
            new_color &= ~2
        if strip_y444:
            new_color &= ~1
        if new_color != color_code:
            result = set_base_features(result, color_type=new_color)

    if strip_y422 or strip_y444:
        result = _set_cta_color_flags(result, strip_y422=strip_y422, strip_y444=strip_y444)

    removed_y420_vics: list[int] = []

    def transform_cta(record: Record) -> bytes | None:
        payload = record.payload
        if strip_y444 and record.tag == 3 and payload.startswith(OUI_HDMI):
            if len(payload) > 5 and payload[5] & 8:
                return encode_cta(3, _deep_color_payload(payload, dc_y444=False))
            return record.wire
        if strip_y420 and _is_forum(record):
            _parse_hf_vsdb(payload, require_v1=True)
            data = bytearray(payload)
            for flag in ("dc_420_30bit", "dc_420_36bit", "dc_420_48bit", "dsc_native_420"):
                _bit(data, *HF_FLAGS[flag], False)
            return encode_cta(record.tag, bytes(data)) if data != payload else record.wire
        if strip_y420 and record.tag == 6 and payload and payload[0] & 0x80:
            return encode_cta(6, bytes([payload[0] & ~0x80]) + payload[1:])
        if strip_y420 and record.tag == 7 and payload:
            ext_tag = payload[0]
            if ext_tag == 0x0F:
                return None
            if ext_tag == 0x0E:
                removed_y420_vics.extend(video_code(byte) for byte in payload[1:])
                return None
            if ext_tag in (0x22, 0x23, 0x2A):
                new_flags, new_data = _clear_displayid_timing_420(ext_tag, payload[1], payload[2:], cta=True)
                updated = bytes([ext_tag, new_flags]) + new_data
                return encode_cta(7, updated) if updated != payload else record.wire
        return record.wire

    if strip_y444 or strip_y420:
        result = rewrite_collections(result, transform_cta)
        if removed_y420_vics:
            positions: list[int | None] = list(range(len(_vics(result))))
            result = remap_video_references(result, positions, removed_vics=removed_y420_vics)
            if not any(inventory(result).supported()):
                raise ValueError(
                    "Stripping YCbCr 4:2:0-only video blocks would leave no usable video modes in this EDID. "
                    "Keep YCbCr 4:2:0 (strip_y420=False) or add a full-color timing before forcing RGB 4:4:4."
                )

    if strip_y422 or strip_y420 or strip_y444:
        target_tags = frozenset({0x0F, 0x26, 0x22, 0x23, 0x2A}) if strip_y420 else frozenset({0x0F, 0x26})
        _validate_displayid_sections(result, target_tags, check_timing_flags=strip_y420)

        def transform_displayid(row: Record) -> bytes:
            if row.tag == 0x0F:
                data = bytearray(row.payload)
                if strip_y444:
                    data[3] &= ~0x3F
                if strip_y422:
                    data[4] &= ~0x1F
                return bytes(data)
            if row.tag == 0x26:
                data = bytearray(row.payload)
                if strip_y444:
                    data[1] &= ~0x3F
                if strip_y422:
                    data[2] &= ~0x1F
                if strip_y420:
                    data[3] &= ~0x1F
                    data[4] = 0
                return bytes(data)
            if strip_y420 and row.tag in (0x22, 0x2A):
                _, updated = _clear_displayid_timing_420(row.tag, row.revision or 0, row.payload)
                return updated
            return row.payload

        result = rewrite_displayid(result, transform_displayid)

        if strip_y420:
            before = result
            for ext in before.extensions:
                if ext.tag != 0x70:
                    continue
                if not any(
                    rec.tag == 0x23 and ((rec.revision or 0) & 7) == 1 and bool((rec.revision or 0) & 0x20)
                    for rec in displayid_records(ext.raw)
                ):
                    continue
                section = _Section(result.with_extension(ext.index))
                changed = False
                for idx, rec in enumerate(section.records):
                    if rec.tag != 0x23:
                        continue
                    flags = rec.revision or 0
                    new_flags, new_payload = _clear_displayid_timing_420(rec.tag, flags, rec.payload)
                    if new_flags != flags or new_payload != rec.payload:
                        section.records[idx] = replace(rec, revision=new_flags, payload=new_payload)
                        changed = True
                if changed:
                    result = section.commit()
            if result is not before:
                result = rebind(before, result)

    return result


def unlock_color_depth(
    edid: EdidData,
    target_bpc: Literal[8, 10, 12],
    *,
    include_y444: bool = True,
    include_displayid: bool = True,
) -> EdidData:
    """Raise advertised digital color depth declarations to target_bpc (8, 10, or 12).

    Leaves EDID 1.3 base byte 20 untouched because bit-depth bits are reserved before EDID 1.4.
    """
    if type(target_bpc) is not int or target_bpc not in _TARGET_BIT_DEPTH_CODE:
        raise ValueError(f"target_bpc must be 8, 10, or 12, got {target_bpc!r}")
    boolean("include_y444", include_y444)
    boolean("include_displayid", include_displayid)
    validate_complete_edid(edid.raw)

    features = edid.base.features
    if features is None or not features.video_input.is_digital:
        raise ValueError("Unlocking color depth requires a digital display input.")

    result = edid
    if result.base.raw[18:20] == b"\x01\x04":
        current_depth = features.video_input.bit_depth
        if current_depth is None:
            raw_code = (result.base.raw[20] >> 4) & 7
            raise ValueError(
                f"Base EDID byte 20 bits 6:4 specify a reserved input depth (code {raw_code}). "
                "Set a defined bit depth in Base EDID first."
            )
        if current_depth < target_bpc:
            result = set_base_features(result, digital_bit_depth=_TARGET_BIT_DEPTH_CODE[target_bpc])

    has_cta_y444 = any(isinstance(ext.decoded, CtaBlock) and ext.decoded.ycbcr444 for ext in result.extensions)
    has_y420_block = any(
        row.tag == 7 and bool(row.payload) and row.payload[0] in (0x0E, 0x0F)
        for group in collections(result)
        for row in group
    )

    def transform_cta(record: Record) -> bytes:
        payload = record.payload
        if record.tag == 3 and payload.startswith(OUI_HDMI):
            if len(payload) < 5:
                raise ValueError(
                    f"HDMI VSDB payload is too short ({len(payload)} bytes; need at least 5 bytes)."
                )
            if target_bpc < 10:
                return record.wire
            if len(payload) < 7 or payload[6] == 0:
                raise ValueError(
                    "HDMI VSDB Deep Color requires a nonzero legacy HDMI TMDS clock (byte 6). "
                    "Set a nonzero TMDS clock first (for example via set_hdmi_tmds_clock) before unlocking "
                    f"{target_bpc}-bit color depth."
                )
            updated = _deep_color_payload(
                payload,
                dc_30bit=True,
                dc_36bit=True if target_bpc >= 12 else None,
                dc_y444=True if (include_y444 and has_cta_y444) else None,
            )
            return encode_cta(3, updated) if updated != payload else record.wire
        if _is_forum(record):
            hf = _parse_hf_vsdb(payload, require_v1=True)
            data = bytearray(payload)
            has_y420 = has_y420_block or hf.dc_420_30bit or hf.dc_420_36bit or hf.dc_420_48bit
            if has_y420:
                if target_bpc >= 10:
                    _bit(data, *HF_FLAGS["dc_420_30bit"], True)
                if target_bpc >= 12:
                    _bit(data, *HF_FLAGS["dc_420_36bit"], True)
            if hf.dsc_1p2:
                if target_bpc >= 10:
                    _bit(data, *HF_FLAGS["dsc_10bpc"], True)
                if target_bpc >= 12:
                    _bit(data, *HF_FLAGS["dsc_12bpc"], True)
            return encode_cta(record.tag, bytes(data)) if data != payload else record.wire
        return record.wire

    result = rewrite_collections(result, transform_cta)

    if include_displayid:
        _validate_displayid_sections(result, frozenset({0x01, 0x0F, 0x26}))
        depth_bits = sum(1 << _RGB_DEPTHS.index(depth) for depth in (8, 10, 12) if depth <= target_bpc)

        def transform_displayid(row: Record) -> bytes:
            if row.tag == 0x01:
                data = bytearray(row.payload)
                current_depth = (data[11] >> 4) + 1
                if current_depth < target_bpc:
                    data[11] = (data[11] & 0x0F) | ((target_bpc - 1) << 4)
                return bytes(data)
            if row.tag == 0x0F:
                data = bytearray(row.payload)
                data[2] |= depth_bits
                if include_y444 and data[3] & 0x3F:
                    data[3] |= depth_bits
                return bytes(data)
            if row.tag == 0x26:
                data = bytearray(row.payload)
                data[0] |= depth_bits
                if include_y444 and data[1] & 0x3F:
                    data[1] |= depth_bits
                return bytes(data)
            return row.payload

        result = rewrite_displayid(result, transform_displayid)

    return result


def remove_hdr_vendor_block(
    edid: EdidData,
    kind: Literal["dolby_vision", "hdr10_plus"],
) -> EdidData:
    """Remove Dolby Vision or HDR10+ vendor blocks while keeping static HDR10/HLG intact."""
    if not isinstance(kind, str) or kind not in _HDR_VENDOR_TARGETS:
        raise ValueError(f"Unsupported HDR vendor block kind {kind!r}; choose 'dolby_vision' or 'hdr10_plus'.")
    validate_complete_edid(edid.raw)
    label, prefix = _HDR_VENDOR_TARGETS[kind]
    removed = 0

    def transform(record: Record) -> bytes | None:
        nonlocal removed
        if record.tag == 7 and record.payload.startswith(prefix):
            removed += 1
            return None
        return record.wire

    result = rewrite_collections(edid, transform)
    if removed == 0:
        raise ValueError(f"No {label} block was found in this EDID.")
    return result


def _minimal_stereo_sad_for(edid: EdidData) -> tuple[bytes, bool]:
    """Return (sad_payload, allow_enable_basic_audio) compatible with the original EDID."""
    cta_v2_blocks = [
        ext.decoded
        for ext in edid.extensions
        if ext.tag == 2 and isinstance(ext.decoded, CtaBlock) and ext.decoded.revision >= 2
    ]
    if any(block.basic_audio for block in cta_v2_blocks):
        return _MINIMAL_STEREO_SAD, True
    if cta_v2_blocks:
        raise ValueError(
            "Cannot keep basic stereo audio because this EDID's CTA header does not advertise Basic Audio. "
            "Pass keep_basic_stereo=False to strip all CTA audio records cleanly."
        )

    stereo_lpcm: list[ShortAudioDescriptor] = []
    for ext in edid.extensions:
        if ext.tag != 0x70 or displayid_version_issue(ext.raw[1]) is not None:
            continue
        for child in displayid_records(ext.raw):
            if child.tag != 0x81 or child.revision:
                continue
            for record in cta_collection(child.payload, 0, len(child.payload)):
                if record.tag != 1:
                    continue
                for sad in parse_audio_data_block(record.payload):
                    if (
                        sad.format_code == 1
                        and sad.max_channels is not None
                        and sad.max_channels >= 2
                        and sad.sample_rates_khz
                        and sad.bit_depths
                    ):
                        stereo_lpcm.append(sad)

    if not stereo_lpcm:
        raise ValueError(
            "Cannot keep basic stereo LPCM because this EDID does not advertise Basic Audio or a "
            "compatible stereo LPCM audio descriptor. Pass keep_basic_stereo=False to strip all CTA "
            "audio records cleanly."
        )
    if any(48.0 in sad.sample_rates_khz and 16 in sad.bit_depths for sad in stereo_lpcm):
        return _MINIMAL_STEREO_SAD, False

    best = min(
        stereo_lpcm,
        key=lambda sad: (
            48.0 not in sad.sample_rates_khz,
            16 not in sad.bit_depths,
            min(sad.sample_rates_khz),
            min(sad.bit_depths),
        ),
    )
    rate = 48.0 if 48.0 in best.sample_rates_khz else min(best.sample_rates_khz)
    depth = 16 if 16 in best.bit_depths else min(best.bit_depths)
    minimal_sad = _sad(
        1,
        2,
        [rate],
        max_bitrate_kbps=None,
        bit_depths=[depth],
        profile=None,
        format_code_extension=None,
        format_flags=None,
        level=None,
        codec_flags=None,
    )
    return minimal_sad, False


def _candidate_fits(edid: EdidData, ext_index: int, col_index: int | None, replacement_len: int) -> bool:
    """Return True if replacing one audio record in (ext_index, col_index) fits after stripping others."""
    ext = edid.extension(ext_index)
    raw = ext.raw
    if col_index is None:
        if ext.tag != 2 or raw[1] != 3:
            return False
        kept_other = sum(len(r.wire) for r in cta_records(raw) if not requires_basic_audio(r.tag, r.payload))
        desc_bytes = 18 * len(cta_descriptors(raw))
        return kept_other + replacement_len + desc_bytes <= 123
    if ext.tag != 0x70 or displayid_version_issue(raw[1]) is not None:
        return False
    children = displayid_records(raw)
    if not 0 <= col_index < len(children):
        return False
    target = children[col_index]
    if target.tag != 0x81 or target.revision:
        return False
    total = 0
    for idx, child in enumerate(children):
        if child.tag != 0x81:
            total += len(child.wire)
            continue
        group = tuple(cta_collection(child.payload, 0, len(child.payload)))
        kept_other = sum(len(r.wire) for r in group if not requires_basic_audio(r.tag, r.payload))
        if idx == col_index:
            payload_len = kept_other + replacement_len
            if group and payload_len == group[-1].end:
                payload_len = len(child.payload)
            if payload_len > 118:
                return False
            total += 3 + payload_len
        elif kept_other == sum(len(r.wire) for r in group):
            total += len(child.wire)
        elif kept_other > 0:
            payload_len = len(child.payload) if group and kept_other == group[-1].end else kept_other
            if payload_len > 118:
                return False
            total += 3 + payload_len
    return total <= 121


def strip_audio_for_bandwidth(edid: EdidData, *, keep_basic_stereo: bool = True) -> EdidData:
    """Strip extra audio data blocks to reduce HDMI blanking overhead for high-refresh modes."""
    boolean("keep_basic_stereo", keep_basic_stereo)
    validate_complete_edid(edid.raw)

    matches = [
        (loc, record)
        for loc, record in indexed_records(edid)
        if requires_basic_audio(record.tag, record.payload)
    ]

    keep_key: tuple[int, int | None, int] | None = None
    replacement_wire = _MINIMAL_STEREO_WIRE
    allow_enable_basic_audio = False
    if keep_basic_stereo and matches:
        replacement_sad, allow_enable_basic_audio = _minimal_stereo_sad_for(edid)
        replacement_wire = encode_cta(1, replacement_sad)
        fitting = [
            (loc, record)
            for loc, record in matches
            if _candidate_fits(edid, loc[0], loc[1], len(replacement_wire))
        ]
        if fitting:
            chosen_loc, _ = max(
                fitting,
                key=lambda item: (
                    item[1].tag == 1 and item[1].payload == replacement_sad,
                    len(item[1].wire) >= len(replacement_wire),
                    item[0][1] is None,
                    item[1].tag == 1,
                    len(item[1].wire),
                ),
            )
            keep_key = chosen_loc
        elif not allow_enable_basic_audio:
            raise ValueError(
                "Not enough free space in any CTA collection to replace the existing audio block "
                "with a 4-byte stereo LPCM descriptor. Pass keep_basic_stereo=False to strip all "
                "CTA audio blocks."
            )

    def transform_audio(loc: tuple[int, int | None, int], record: Record) -> bytes | None:
        if loc == keep_key:
            return replacement_wire
        if requires_basic_audio(record.tag, record.payload):
            return None
        return record.wire

    result = rewrite_indexed_collections(edid, transform_audio)
    if keep_basic_stereo:
        if allow_enable_basic_audio:
            result = enable_basic_audio(result)
    else:
        before = result
        for ext in before.extensions:
            if ext.tag != 2 or not isinstance(ext.decoded, CtaBlock) or ext.decoded.revision < 2:
                continue
            current = result.extension(ext.index).decoded
            if isinstance(current, CtaBlock) and current.basic_audio:
                result = set_cta_header(result.with_extension(ext.index), basic_audio=False)
        if result is not before:
            result = rebind(before, result)

    return result
