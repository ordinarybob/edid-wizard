"""Position-aware CTA metadata and resolution editing (CTA-861-I §7.5)."""

from __future__ import annotations

import math
from collections import Counter

from ..parser._common import SPEAKER_LAYOUTS, SPEAKERS
from ..parser._cta_aux import DOLBY_AUDIO_PREFIX, HDR10_PREFIX, parse_infoframes
from ..parser.cta import _parse_hdr_dynamic_metadata, dynamic_hdr_issues
from ..parser.models import EdidData
from ._common import CTA_TAG_NAMES, format_choices
from ._cta_audio import (
    add_audio_format,
    move_audio_format,
    remove_audio_format,
    set_audio_format,
    set_hdmi_audio,
    set_room_configuration,
    set_speaker_locations,
    validate_audio_links,
)
from ._cta_records import find_record, write_record
from ._cta_timings import move_cta_timing, remove_cta_timing, set_cta_type7, set_cta_type8, set_cta_type10
from ._cta_vesa import set_display_device, set_display_transfer
from ._cta_video import (
    add_video_mode,
    check_reference,
    move_video_encoding,
    move_video_mode,
    remap_vfd_references,
    remap_video_references,
    remap_vtdb_references,
    remove_video_mode,
    set_native_video_resolution,
    set_video_mode,
    set_video_preferences,
    set_y420_capability_map,
    set_y420_video_modes,
    vtdb_count,
)
from ._descriptors import boolean, integer
from .base import _apply_bit, _number

__all__ = [
    "add_audio_format", "move_audio_format", "remove_audio_format", "set_audio_format", "set_hdmi_audio",
    "set_room_configuration", "set_speaker_allocation", "set_speaker_locations", "validate_audio_links",
    "add_video_mode", "move_video_encoding", "move_video_mode", "remove_video_mode", "set_video_mode",
    "set_native_video_resolution",
    "set_video_capability", "set_video_preferences", "set_y420_capability_map", "set_y420_video_modes",
    "check_reference", "remap_video_references", "remap_vtdb_references", "remap_vfd_references", "vtdb_count",
    "set_hdr_static", "set_hdr_dynamic", "set_colorimetry", "set_hdr10_plus", "set_dolby_audio", "set_infoframes",
    "set_display_device", "set_display_transfer",
    "set_cta_type7", "set_cta_type8", "set_cta_type10", "move_cta_timing", "remove_cta_timing",
]


def _record(
    edid: EdidData, prefix: bytes, size: int, record_index: int | None, *, tag: int = 7,
) -> tuple[int | None, bytearray]:
    found = find_record(edid, tag, prefix, record_index)
    if not found:
        return None, bytearray(prefix.ljust(size, b"\0"))
    index, row = found
    if len(row.payload) < size:
        name = CTA_TAG_NAMES.get(tag, f"tag {tag}")
        raise ValueError(
            f"CTA {name} data block at record_index {index} is too short "
            f"({len(row.payload)} payload bytes, need at least {size})"
        )
    return index, bytearray(row.payload)


def _flags(data: bytearray, start: int, values: tuple[bool | None, ...]) -> None:
    for bit, enabled in enumerate(values):
        pos = start + bit // 8
        data[pos] = _apply_bit(data[pos], 1 << (bit % 8), enabled)


def _encode_max_lum(cd_m2: float) -> int:
    """Closest nonzero CTA maximum luminance code in logarithmic space."""
    return max(1, min(255, round(32 * math.log2(cd_m2 / 50))))


def _decode_max_lum(cv: int) -> float:
    if not cv:
        raise ValueError("HDR maximum luminance code 0 means unspecified")
    return 50 * 2 ** (cv / 32)


def _encode_min_lum(cd_m2: float, max_cd_m2: float) -> int:
    return max(1, min(255, round(255 * math.sqrt(cd_m2 * 100 / max_cd_m2))))


def set_hdr_static(
    edid: EdidData, *, eotf_sdr: bool | None = None, eotf_hdr: bool | None = None,
    eotf_pq: bool | None = None, eotf_hlg: bool | None = None, metadata_type1: bool | None = None,
    max_luminance_cd_m2: float | None = None, max_frame_avg_luminance_cd_m2: float | None = None,
    min_luminance_cd_m2: float | None = None, luminance_codes: list[int] | None = None,
    clear_max_luminance: bool = False, clear_max_frame_avg_luminance: bool = False,
    clear_min_luminance: bool = False, clear_ictcp: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Set static HDR support and brightness in cd/m², clear individual fields, or replace raw codes."""
    clear_max = boolean("clear_max_luminance", clear_max_luminance)
    clear_avg = boolean("clear_max_frame_avg_luminance", clear_max_frame_avg_luminance)
    clear_min = boolean("clear_min_luminance", clear_min_luminance)
    drop_ictcp = boolean("clear_ictcp", clear_ictcp)
    index, data = _record(edid, b"\x06", 3, record_index)
    values = (eotf_sdr, eotf_hdr, eotf_pq, eotf_hlg)
    _flags(data, 1, values)
    data[2] = _apply_bit(data[2], 1, metadata_type1)
    peak, average, low = max_luminance_cd_m2, max_frame_avg_luminance_cd_m2, min_luminance_cd_m2
    if clear_max and peak is not None:
        raise ValueError("Cannot set and clear Peak luminance in the same call")
    if clear_avg and average is not None:
        raise ValueError("Cannot set and clear Frame-average peak luminance in the same call")
    if clear_min and low is not None:
        raise ValueError("Cannot set and clear Minimum luminance in the same call")
    if luminance_codes is not None:
        if any(v is not None for v in (peak, average, low)) or clear_max or clear_avg or clear_min:
            raise ValueError("Use either luminance codes or physical HDR luminance values/clear options")
        if not isinstance(luminance_codes, (list, tuple)) or len(luminance_codes) > 3:
            got = len(luminance_codes) if isinstance(luminance_codes, (list, tuple)) else type(luminance_codes).__name__
            raise ValueError(f"Use at most three HDR luminance codes (got {got})")
        if len(data) > 6:
            raise ValueError(
                f"Cannot replace the optional fields of an extended HDR static block "
                f"({len(data)} payload bytes; standard block is at most 6 bytes)"
            )
        data[3:] = bytes(integer("luminance code", value, 0, 255) for value in luminance_codes)
    if clear_max and len(data) >= 4:
        data[3] = 0
    if clear_avg and len(data) >= 5:
        data[4] = 0
    if clear_min and len(data) >= 6:
        data[5] = 0
    if (clear_max or clear_avg or clear_min) and len(data) <= 6:
        while len(data) > 3 and data[-1] == 0:
            data.pop()
    if peak is not None:
        hi_lum = _decode_max_lum(255)
        try:
            _number("Peak luminance", peak, 50, hi_lum)
        except ValueError as exc:
            raise ValueError(
                f"Peak luminance must be 50–{hi_lum:.2f} cd/m² (exact ceiling {hi_lum}), got {peak}"
            ) from exc
        data[3:4] = bytes([_encode_max_lum(peak)])
    if average is not None:
        hi_lum = _decode_max_lum(255)
        try:
            _number("Frame-average peak luminance", average, 50, hi_lum)
        except ValueError as exc:
            raise ValueError(
                f"Frame-average peak luminance must be 50–{hi_lum:.2f} cd/m² "
                f"(exact ceiling {hi_lum}), got {average}"
            ) from exc
        # CTA-861-I §7.5.13 permits each optional field to be unspecified.
        if len(data) == 3:
            data.append(0)
        data[4:5] = bytes([_encode_max_lum(average)])
    if low is not None:
        if len(data) < 4 or not data[3]:
            raise ValueError("Minimum luminance requires Peak luminance")
        # §7.5.13 defines the reference as the decoded byte, even when all three
        # requests arrive in one call. This keeps joint and sequential edits equal.
        reference = _decode_max_lum(data[3])
        if type(low) not in (int, float) or not 0 < low <= reference / 100:
            raise ValueError(
                f"Minimum luminance must be positive and at most {reference / 100:.4g} cd/m² "
                f"for the encoded peak of {reference:g} cd/m² (code {data[3]})"
            )
        if len(data) == 4:
            data.append(0)
        data[5:6] = bytes([_encode_min_lum(low, reference)])
    if (
        index is None
        and all(v is None for v in (*values, metadata_type1, peak, average, low, luminance_codes))
        and not (clear_max or clear_avg or clear_min)
    ):
        result = edid
    else:
        result = write_record(edid, index, 7, bytes(data))
    if drop_ictcp:
        from ._cta_records import selected

        _, _, rows = selected(result)
        for col_index, row in enumerate(rows):
            if row.tag == 7 and row.payload.startswith(b"\x05") and len(row.payload) >= 3 and row.payload[2] & 0x40:
                result = set_colorimetry(result, ictcp=False, record_index=col_index)
    return result


def set_hdr_dynamic(
    edid: EdidData, entries: list[tuple[int, bytes]], *, record_index: int | None = None,
) -> EdidData:
    """Replace one dynamic HDR block with (16-bit type, support flags and optional data) pairs."""
    found = find_record(edid, 7, b"\x07", record_index)
    if not isinstance(entries, (list, tuple)):
        raise ValueError("Expected a list of dynamic HDR metadata descriptors")
    data = bytearray([7])
    for entry in entries:
        if not isinstance(entry, (list, tuple)) or len(entry) != 2:
            raise ValueError("Each dynamic HDR entry requires a type and a byte payload")
        code, extra = entry
        if not isinstance(extra, bytes) or len(extra) > 27:
            raise ValueError("Dynamic HDR support data requires at most 27 bytes")
        data.append(2 + len(extra))
        data.extend(integer("HDR metadata type", code, 0, 65535).to_bytes(2, "little"))
        data.extend(extra)
    issues = Counter(dynamic_hdr_issues(_parse_hdr_dynamic_metadata(bytes(data[1:]))))
    if issues and found:
        # An unrelated change may retain an existing opaque firmware entry.
        issues -= Counter(dynamic_hdr_issues(_parse_hdr_dynamic_metadata(found[1].payload[1:])))
    if issues:
        raise ValueError(next(iter(issues)))
    return write_record(edid, found[0] if found else None, 7, bytes(data) if entries else None)


def set_colorimetry(
    edid: EdidData, *, bt2020_rgb: bool | None = None, bt2020_ycc: bool | None = None,
    dci_p3: bool | None = None, xvycc601: bool | None = None, xvycc709: bool | None = None,
    sycc601: bool | None = None, opycc601: bool | None = None, oprgb: bool | None = None,
    bt2020_cycc: bool | None = None, ictcp: bool | None = None, srgb: bool | None = None,
    default_rgb: bool | None = None, md0: bool | None = None, md1: bool | None = None,
    md2: bool | None = None, md3: bool | None = None, allow_unassigned: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Edit colorimetry. dci_p3 covers P3D65 and P3DCI. Setting reserved MD1–3 requires an offline draft."""
    index, data = _record(edid, b"\x05", 3, record_index)
    reserved = (md1, md2, md3)
    if not boolean("allow_unassigned", allow_unassigned) and any(reserved):
        raise ValueError(
            "Metadata profile bits MD1–MD3 (colorimetry byte 2, bits 1–3) are reserved and cannot be enabled "
            "in a standard export. Enable 'Allow unassigned codes in offline draft' (allow_unassigned=True) "
            "for an offline draft, or set them to false to clear."
        )
    # Clearing a reserved bit should never create a new block.
    if index is None and all(v is None or v is False for v in reserved):
        md1 = md2 = md3 = None
    values = (xvycc601, xvycc709, sycc601, opycc601, oprgb, bt2020_cycc, bt2020_ycc, bt2020_rgb,
              md0, md1, md2, md3, default_rgb, srgb, ictcp, dci_p3)
    if index is None and all(v is None for v in values):
        return edid
    _flags(data, 1, values)
    return write_record(edid, index, 7, bytes(data))


def set_speaker_allocation(
    edid: EdidData, *, fl_fr: bool | None = None, lfe: bool | None = None, fc: bool | None = None,
    bl_br: bool | None = None, bc: bool | None = None, flc_frc: bool | None = None,
    rlc_rrc: bool | None = None, flw_frw: bool | None = None, tpfl_tpfr: bool | None = None,
    tpc: bool | None = None, tpfc: bool | None = None, ls_rs: bool | None = None,
    lfe2: bool | None = None, tpbc: bool | None = None, sil_sir: bool | None = None,
    tpsil_tpsir: bool | None = None, tpbl_tpbr: bool | None = None, btfc: bool | None = None,
    btfl_btfr: bool | None = None, tpls_tprs: bool | None = None, record_index: int | None = None,
    layout: str | None = None, clear_reserved_bits: bool = False,
) -> EdidData:
    """Edit positions or choose a layout. Optionally clear reserved bits 20–23 as in CRU."""
    boolean("clear_reserved_bits", clear_reserved_bits)
    index, data = _record(edid, b"", 3, record_index, tag=4)
    if len(data) != 3:
        raise ValueError("Speaker Allocation requires three bytes")
    values: tuple[bool | None, ...] = (
        fl_fr, lfe, fc, bl_br, bc, flc_frc, rlc_rrc, flw_frw, tpfl_tpfr, tpc, tpfc, ls_rs,
        lfe2, tpbc, sil_sir, tpsil_tpsir, tpbl_tpbr, btfc, btfl_btfr, tpls_tprs,
    )
    if layout is not None:
        if not isinstance(layout, str) or layout not in SPEAKER_LAYOUTS:
            raise ValueError(f"Choose a speaker layout from {format_choices(SPEAKER_LAYOUTS)}")
        if any(v is not None for v in values):
            raise ValueError("Choose a speaker layout or individual speaker positions, not both")
        values = tuple(name in SPEAKER_LAYOUTS[layout] for name in SPEAKERS)
    if index is None and all(v is None for v in values):
        return edid
    _flags(data, 0, values)
    if clear_reserved_bits:
        data[2] &= 0x0F
    return write_record(edid, index, 4, bytes(data))


def set_video_capability(
    edid: EdidData, *, ce_overunderscan: int | None = None, it_overunderscan: int | None = None,
    pt_overunderscan: int | None = None, qs: bool | None = None, qy: bool | None = None,
    record_index: int | None = None,
) -> EdidData:
    """Set scan behavior and selectable quantization for RGB and YCC signals."""
    index, data = _record(edid, b"\0", 2, record_index)
    if index is None and all(v is None for v in (ce_overunderscan, it_overunderscan, pt_overunderscan, qs, qy)):
        return edid
    for name, value, shift in (
        ("ce_overunderscan", ce_overunderscan, 0), ("it_overunderscan", it_overunderscan, 2),
        ("pt_overunderscan", pt_overunderscan, 4),
    ):
        if value is not None:
            if type(value) is not int or value not in (0, 1, 2, 3):
                raise ValueError(
                    f"{name} must be 0-3 (0=no data, 1=always overscanned, 2=always underscanned, "
                    f"3=supports both), got {value}"
                )
            data[1] = (data[1] & ~(3 << shift)) | (value << shift)
    data[1] = _apply_bit(_apply_bit(data[1], 64, qs), 128, qy)
    return write_record(edid, index, 7, bytes(data))


def set_hdr10_plus(
    edid: EdidData, application_version: int, *, full_frame_peak_luminance_index: int | None = None,
    peak_luminance_index: int | None = None, record_index: int | None = None,
) -> EdidData:
    """Set HDR10+ application and peak codes without replacing vendor extension data."""
    index, data = _record(edid, HDR10_PREFIX, 5, record_index)
    data[4] = (data[4] & 252) | integer("application_version", application_version, 0, 3)
    if full_frame_peak_luminance_index is not None:
        full = integer("full_frame_peak_luminance_index", full_frame_peak_luminance_index, 0, 3)
        data[4] = (data[4] & 243) | full << 2
    if peak_luminance_index is not None:
        data[4] = (data[4] & 15) | integer("peak_luminance_index", peak_luminance_index, 0, 15) << 4
    return write_record(edid, index, 7, bytes(data))


def set_dolby_audio(
    edid: EdidData, *, headphone_only: bool | None = None, height_zone: bool | None = None,
    surround_zone: bool | None = None, center_zone: bool | None = None, mat_pcm_48_only: bool | None = None,
    record_index: int | None = None,
) -> EdidData:
    """Edit version 1 audio capabilities and preserve all unspecified vendor bytes."""
    index, data = _record(edid, DOLBY_AUDIO_PREFIX, 6, record_index)
    values = (center_zone, surround_zone, height_zone, headphone_only, mat_pcm_48_only)
    if all(v is None for v in values):
        return edid
    if data[4] & 7:
        raise ValueError(f"Only Dolby audio version 1 (code 0) can be edited (found version code {data[4] & 7})")
    _flags(data, 4, (None, None, None, None, *values))
    return write_record(edid, index, 7, bytes(data))


def set_infoframes(
    edid: EdidData, additional_vsifs: int, descriptors: list[tuple[int, int | None, bytes]], *,
    record_index: int | None = None,
) -> EdidData:
    """Write ordered (type, IEEE OUI or None, vendor data) entries per CTA-861-I Tables 89–92."""
    index, data = _record(edid, b"\x20", 3, record_index)
    old = parse_infoframes(bytes(data[1:]))
    data[2] = integer("additional_vsifs", additional_vsifs, 0, 255)
    if not isinstance(descriptors, (list, tuple)):
        raise ValueError("Expected an ordered list of InfoFrame descriptors")
    del data[3 + len(old.processing_data):]
    for entry in descriptors:
        if not isinstance(entry, (list, tuple)) or len(entry) != 3:
            raise ValueError("Each InfoFrame descriptor requires type, OUI or None, and data")
        code, oui, extra = entry
        integer("InfoFrame type", code, 1, 7)
        if not isinstance(extra, bytes) or len(extra) > 7:
            raise ValueError("An InfoFrame payload must be at most seven bytes")
        data.append(len(extra) << 5 | code)
        if code == 1:
            data.extend(integer("Vendor InfoFrame IEEE OUI", oui, 0, 0xFFFFFF).to_bytes(3, "little"))
            data.extend(extra)
        elif oui is not None or extra:
            raise ValueError(
                f"InfoFrame type {code} cannot specify an OUI or payload; only Vendor-Specific InfoFrame "
                "(type 1) accepts an IEEE OUI and payload (up to 7 bytes)"
            )
    return write_record(edid, index, 7, bytes(data))
