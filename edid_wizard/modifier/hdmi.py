"""Lossless HDMI, Forum, AMD FreeSync and Dolby Vision CTA record edits."""

from __future__ import annotations

import math
from typing import Literal

from .._capabilities import _rows, hdmi_sink_profile, hdmi_tmds_advice
from ..layout import Record, encode_cta
from ..parser import OUI_HDMI, OUI_HF_VSDB, DisplayIdBlock, DisplayInfoBlock, EdidData
from ..parser.cta import (
    DSC_SLICES,
    FRL_GBPS,
    HF_FLAGS,
    OUI_AMD,
    OUI_DOLBY,
    _hdmi_video,
    _parse_amd_vsdb,
    _parse_dolby_vision_vsvdb,
    _parse_hdmi_vsdb,
    _parse_hf_vsdb,
    _pq_luminance,
    forum_version_issue,
)
from ..parser.models import HdmiVsdb, HfVsdb
from ..signals import HDMI_VICS
from ._common import format_choices, format_vic
from ._cta_records import find_record, selected, write_record, write_records
from ._cta_video import _vics, add_video_mode

_SCDB = b"\x79\0\0"


def _dsc_slices_legend() -> str:
    return format_choices(
        f"{idx}={slices} slices@{clock} MHz" if slices else "0=unspecified"
        for idx, (slices, clock) in enumerate(DSC_SLICES)
    )


def _hdmi_vics_legend() -> str:
    return format_choices(f"{code}={format_vic(vic)}" for code, vic in HDMI_VICS.items())


def _pq_to_code(nits: float) -> int:
    """Convert target luminance in cd/m² to the nearest 12-bit SMPTE ST 2084 PQ code."""
    if type(nits) not in (int, float) or not math.isfinite(nits) or not 0 <= nits <= 10000:
        raise ValueError(f"Target luminance must be a finite value between 0 and 10000 cd/m², got {nits!r}")
    if nits == 0:
        return 0
    m1, m2 = 2610 / 16384, 2523 / 32
    c1, c2, c3 = 3424 / 4096, 2413 / 128, 2392 / 128
    lm = (nits / 10000) ** m1
    pq = ((c1 + c2 * lm) / (1 + c3 * lm)) ** m2
    return max(0, min(4095, round(float(pq) * 4095)))


def _dsc_slices_selector(slices: int) -> int:
    if type(slices) is not int or not 0 <= slices <= 7:
        raise ValueError(f"DSC max slices selector must be 0-7, got {slices!r} ({_dsc_slices_legend()})")
    return slices


def _will_expand_3d_mask(edid: EdidData, positions: list[int | None]) -> bool:
    """Return True if remapping positions turns HDMI 3D_Multi_present 1 into 2 (adding a 2-byte mask)."""
    from ..layout import collections

    size = sum(p is not None for p in positions)
    for group in collections(edid):
        for r in group:
            if r.tag != 3 or not r.payload.startswith(OUI_HDMI):
                continue
            section = _hdmi_video(r.payload)
            if section is None:
                continue
            start, pos, end = section
            if not (r.payload[start] & 128) or (r.payload[start] >> 5 & 3) != 1 or pos + 2 > end:
                continue
            mask = (1 << min(16, len(positions))) - 1
            mapped = 0
            for bit in range(16):
                if mask & (1 << bit) and bit < len(positions):
                    target = positions[bit]
                    if target is not None and 0 <= target < 16:
                        mapped |= 1 << target
            if mapped and mapped != (1 << min(16, size)) - 1:
                return True
    return False


def hdmi_or_dvi_input(edid: EdidData) -> str | None:
    """Identify an explicitly declared 24-bit digital interface across sections."""
    if edid.base.features:
        video = edid.base.features.video_input
        if video.dfp_compatible:
            return "DFP"
        if video.interface in ("HDMI-a", "HDMI-b", "DVI"):
            return video.interface
    if any(isinstance(r.decoded, (HdmiVsdb, HfVsdb)) for r in _rows(edid)):
        return "HDMI"
    for ext in edid.extensions:
        block = ext.decoded
        if isinstance(block, DisplayInfoBlock) and block.interface_code in (2, 3, 4, 5, 7):
            return block.interface
        if isinstance(block, DisplayIdBlock):
            for row in block.data_blocks:
                if row.tag == 0x0F and row.payload:
                    kind = row.payload[0] >> 4
                    if kind in (4, 6, 7, 8):
                        return "DVI" if kind in (4, 6) else "HDMI"
    return None


def _number(value: int, lo: int, hi: int, label: str) -> int:
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError(f"{label} must be {lo}-{hi}, got {value!r}")
    return value


def _boolean(value: bool, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be a boolean")
    return value


def _put(payload: bytearray, offset: int, mask: int, value: int) -> None:
    """Do not lengthen a short but valid block when clearing an absent field."""
    if offset >= len(payload):
        if not value:
            return
        payload.extend(bytes(offset + 1 - len(payload)))
    payload[offset] = payload[offset] & ~mask | value


def _bit(payload: bytearray, offset: int, mask: int, value: bool | None) -> None:
    if value is not None:
        _put(payload, offset, mask, mask if _boolean(value, "Feature") else 0)


def _legacy(edid: EdidData, record_index: int | None) -> tuple[int, bytearray]:
    match = find_record(edid, 3, OUI_HDMI, record_index)
    if match is None:
        raise ValueError(
            "HDMI VSDB not found in CTA block (add legacy HDMI support with add_hdmi_support first)"
        )
    index, record = match
    _parse_hdmi_vsdb(record.payload)
    _hdmi_video(record.payload)
    return index, bytearray(record.payload)


def _is_forum(record: Record) -> bool:
    return (record.tag == 3 and record.payload.startswith(OUI_HF_VSDB)) or (
        record.tag == 7 and record.payload.startswith(b"\x79")
    )


def _forum(edid: EdidData, record_index: int | None) -> tuple[int, bytearray]:
    _, _, rows = selected(edid)
    matches = [(i, row) for i, row in enumerate(rows) if _is_forum(row)]
    if record_index is not None:
        matches = [m for m in matches if type(record_index) is int and m[0] == record_index]
    if len(matches) > 1:
        indices = format_choices(i for i, _ in matches)
        raise ValueError(
            f"Ambiguous HDMI Forum blocks (matching record_index values: {indices}); specify record_index"
        )
    if not matches:
        raise ValueError(
            "No HF-VSDB (HDMI Forum block or SCDB) found in CTA block or selected record "
            "(add one with add_hdmi_forum first)"
        )
    index, record = matches[0]
    _parse_hf_vsdb(record.payload, require_v1=True)
    return index, bytearray(record.payload)


def _replace(edid: EdidData, index: int, data: bytes | bytearray) -> EdidData:
    tag = 7 if data[0] == 0x79 else 3
    return write_record(edid, index, tag, bytes(data))


def _address(address: str) -> bytes:
    parts = address.split(".") if isinstance(address, str) else []
    if len(parts) != 4:
        raise ValueError(f"Physical address must be 'X.Y.Z.W' format, got '{address}'")
    values = []
    for i, part in enumerate(parts):
        if part.isascii() and part.lstrip("-").isdigit() and part.count("-") <= 1:
            value = int(part)
        elif len(part) == 1 and part.upper() in "ABCDEF":
            value = int(part, 16)
        else:
            raise ValueError("Physical address components must be integers 0-15 or single hex digits")
        values.append(_number(value, 0, 15, f"Physical address component {i}"))
    return bytes([values[0] * 16 + values[1], values[2] * 16 + values[3]])


def add_hdmi_support(edid: EdidData, address: str = "0.0.0.0", *, cru_defaults: bool = False) -> EdidData:
    """Append HDMI support with a CEC address and optionally CRU's 340 MHz clock."""
    if find_record(edid, 3, OUI_HDMI):
        raise ValueError("HDMI VSDB already exists in this CTA extension")
    clock = bytes((0, 340 // 5)) if _boolean(cru_defaults, "cru_defaults") else b""
    return write_record(edid, None, 3, OUI_HDMI + _address(address) + clock)


def add_hdmi_forum(edid: EdidData, *, scdb: bool = False, cru_defaults: bool = False) -> EdidData:
    """Insert a version-one Forum record after HDMI, optionally with CRU's 600 MHz rate and SCDC."""
    _boolean(scdb, "scdb")
    index, _, rows = selected(edid)
    if scdb and (index != 1 or edid.cta_collection_index is not None):
        raise ValueError(
            "An HDMI Forum SCDB must be in physical extension 1. "
            "On EDID 1.3 displays with a Block Map at extension 1, convert to HF-EEODB "
            "or use HF-VSDB (scdb=False) instead."
        )
    if any(_is_forum(row) for row in rows):
        raise ValueError("HDMI Forum capabilities already exist in this CTA extension")
    legacy, _ = _legacy(edid, None)
    records = [row.wire for row in rows]
    prefix = _SCDB if scdb else OUI_HF_VSDB
    fields = (1, 600 // 5, 0x80, 0) if _boolean(cru_defaults, "cru_defaults") else (1, 0, 0, 0)
    records.insert(legacy + 1, encode_cta(7 if scdb else 3, prefix + bytes(fields)))
    return write_records(edid, records)


def validate_frl_rate(edid: EdidData, proposed_rate: int) -> list[str]:
    """Warn about increases. The final hardware gate compares the complete documents."""
    warnings: list[str] = []
    if edid.cta and (hf := edid.cta.hf_vsdb):
        if issue := forum_version_issue(hf.version):
            warnings.append(issue)
        elif proposed_rate > hf.max_frl_rate:
            warnings.append(
                f"Proposed FRL rate {proposed_rate} exceeds display's current max ({hf.max_frl_rate}). "
                "Display Protection requires the original link limit."
            )
    if proposed_rate > 0 and edid.cta and hdmi_sink_profile(edid) and (advice := hdmi_tmds_advice(edid.cta)):
        warnings.append(advice)
    return warnings


def set_max_frl_rate(edid: EdidData, new_frl_rate: int, *, record_index: int | None = None) -> EdidData:
    """Set the HDMI Forum FRL selector, including HDMI 2.2 rates."""
    _number(new_frl_rate, 0, len(FRL_GBPS) - 1, "Max FRL Rate")
    index, data = _forum(edid, record_index)
    _put(data, 6, 240, new_frl_rate << 4)
    return _replace(edid, index, data)


def _pack_forum(data: bytes | bytearray, cru_packing: bool) -> bytes:
    """CRU 1.5.3 reads DSC only with all three bytes. Keep opaque suffixes and partial VRR limits."""
    payload = bytes(data)
    if not _boolean(cru_packing, "cru_packing") or len(payload) > 13:
        return payload
    if any(payload[10:]):
        return payload.ljust(13, b"\0")
    if any(payload[8:10]):
        return payload[:10]
    return payload[:8] if any(payload[7:8]) else payload[:7]


def set_vrr_range(
    edid: EdidData, min_hz: int, max_hz: int, *, range_only: bool = False, cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Set HDMI VRR. Both zeros also disable the associated flags unless range_only is set."""
    _boolean(range_only, "range_only")
    index, data = _forum(edid, record_index)
    payload = _vrr_payload(bytes(data), min_hz, max_hz, range_only=range_only)
    return _replace(edid, index, _pack_forum(payload, cru_packing))


def _vrr_payload(payload: bytes, min_hz: int, max_hz: int, *, range_only: bool = False) -> bytes:
    if type(min_hz) is int and type(max_hz) is int and 0 < max_hz < min_hz:
        raise ValueError("VRR min must not exceed max")
    _number(min_hz, 0, 48, "VRR min")
    _number(max_hz, 0, 1023, "VRR max")
    if max_hz and (not min_hz or max_hz < 100):
        raise ValueError(
            f"Invalid VRR range {min_hz}–{max_hz} Hz: minimum must be 1–48 Hz and maximum must be "
            "0 (follows active mode refresh rate) or 100–1023 Hz. Use (0, 0) to disable VRR."
        )
    data = bytearray(payload)
    if not min_hz and not range_only:
        # An explicit off request includes media switching. CinemaVRR permits
        # M_CONST operation even with no VRRmin. FVA works alone,
        # and the MDelta preference is not itself a refresh capability.
        for flag in ("negative_mvrr", "cinema_vrr", "qms", "qms_tfr_min", "qms_tfr_max"):
            _bit(data, *HF_FLAGS[flag], False)
    _put(data, 8, 255, min_hz | ((max_hz >> 8) << 6))
    _put(data, 9, 255, max_hz & 255)
    if max_hz and len(data) == 9:
        data.append(0)
    return bytes(data)


def set_hdmi_forum_features(
    edid: EdidData,
    *,
    scdc_present: bool | None = None,
    rr_capable: bool | None = None,
    cable_status: bool | None = None,
    color_content_bpc: bool | None = None,
    scramble_low_rates: bool | None = None,
    independent_view: bool | None = None,
    dual_view: bool | None = None,
    osd_disparity: bool | None = None,
    uhd_vic: bool | None = None,
    dc_420_48bit: bool | None = None,
    dc_420_36bit: bool | None = None,
    dc_420_30bit: bool | None = None,
    fapa_end_extended: bool | None = None,
    qms: bool | None = None,
    m_delta: bool | None = None,
    cinema_vrr: bool | None = None,
    negative_mvrr: bool | None = None,
    fva: bool | None = None,
    allm: bool | None = None,
    fapa: bool | None = None,
    dsc_1p2: bool | None = None,
    dsc_native_420: bool | None = None,
    qms_tfr_max: bool | None = None,
    qms_tfr_min: bool | None = None,
    dsc_all_bpp: bool | None = None,
    dsc_16bpc: bool | None = None,
    dsc_12bpc: bool | None = None,
    dsc_10bpc: bool | None = None,
    max_frl_rate: int | None = None,
    max_tmds_character_rate_mhz: int | None = None,
    dsc_frl_rate: int | None = None,
    dsc_max_slices: int | None = None,
    dsc_max_chunk_kb: int | None = None,
    vrr_min_hz: int | None = None,
    vrr_max_hz: int | None = None,
    allow_unassigned: bool = False,
    keep_dsc_fields: bool = False,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Edit Forum flags and coupled FRL, TMDS, VRR, and DSC 1.2 fields atomically in one validated call."""
    _boolean(keep_dsc_fields, "keep_dsc_fields")
    _boolean(allow_unassigned, "allow_unassigned")
    index, data = _forum(edid, record_index)
    if vrr_min_hz is not None or vrr_max_hz is not None:
        cur_min = data[8] & 63 if len(data) >= 9 else 0
        cur_max = ((data[8] & 192) << 2) | data[9] if len(data) >= 10 else 0
        eff_min = cur_min if vrr_min_hz is None else vrr_min_hz
        eff_max = cur_max if vrr_max_hz is None else vrr_max_hz
        keep_vrr_flags = any(flag is True for flag in (negative_mvrr, cinema_vrr, qms, qms_tfr_min, qms_tfr_max))
        data = bytearray(_vrr_payload(bytes(data), eff_min, eff_max, range_only=keep_vrr_flags))
    fields = locals()
    for name, (offset, mask) in HF_FLAGS.items():
        _bit(data, offset, mask, fields[name])
    if max_frl_rate is not None:
        _number(max_frl_rate, 0, len(FRL_GBPS) - 1, "Max FRL Rate")
        _put(data, 6, 240, max_frl_rate << 4)
    if max_tmds_character_rate_mhz is not None:
        rate_code = _tmds(max_tmds_character_rate_mhz, forum=True, allow_unassigned=allow_unassigned)
        _put(data, 4, 255, rate_code)
    if dsc_1p2 is False and not keep_dsc_fields:
        conflicts = [
            label for label, flag in (
                ("dsc_native_420", dsc_native_420),
                ("dsc_all_bpp", dsc_all_bpp),
                ("dsc_16bpc", dsc_16bpc),
                ("dsc_12bpc", dsc_12bpc),
                ("dsc_10bpc", dsc_10bpc),
                ("dsc_frl_rate", dsc_frl_rate),
                ("dsc_max_slices", dsc_max_slices),
                ("dsc_max_chunk_kb", dsc_max_chunk_kb),
            ) if flag
        ]
        if conflicts:
            raise ValueError(
                f"Cannot enable DSC format flags ({format_choices(conflicts)}) while disabling DSC 1.2; "
                "remove them or pass keep_dsc_fields=True"
            )
        # Leave QMS transition flags, reserved chunk bits and short records intact.
        _put(data, 10, 0x4F, 0)
        _put(data, 11, 0xFF, 0)
        _put(data, 12, 0x3F, 0)
    else:
        if dsc_frl_rate is not None:
            _number(dsc_frl_rate, 0, len(FRL_GBPS) - 1, "DSC FRL rate")
            _put(data, 11, 240, dsc_frl_rate << 4)
        if dsc_max_slices is not None:
            _put(data, 11, 15, _dsc_slices_selector(dsc_max_slices))
        if dsc_max_chunk_kb is not None:
            _number(dsc_max_chunk_kb, 0, 64, "DSC max chunk KiB")
            if dsc_max_chunk_kb == 1 and len(data) < 13:
                data.extend(bytes(13 - len(data)))
            _put(data, 12, 63, dsc_max_chunk_kb - 1 if dsc_max_chunk_kb else 0)
    return _replace(edid, index, _pack_forum(data, cru_packing))


def set_dsc_1p2(
    edid: EdidData, enabled: bool, *, keep_dsc_fields: bool = False, cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Disabling DSC 1.2a clears its flags, rate, slices and chunk size unless keep_dsc_fields is set."""
    return set_hdmi_forum_features(
        edid, dsc_1p2=_boolean(enabled, "enabled"), keep_dsc_fields=keep_dsc_fields,
        cru_packing=cru_packing, record_index=record_index,
    )


def set_allm(edid: EdidData, enabled: bool, *, record_index: int | None = None) -> EdidData:
    """Set Auto Low-Latency Mode."""
    return set_hdmi_forum_features(edid, allm=_boolean(enabled, "enabled"), record_index=record_index)


def set_fapa(edid: EdidData, enabled: bool, *, record_index: int | None = None) -> EdidData:
    """Set the first active line FAPA flag."""
    return set_hdmi_forum_features(edid, fapa=_boolean(enabled, "enabled"), record_index=record_index)


def set_dsc_max_slices(
    edid: EdidData, slices: int, *, cru_packing: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set the encoded selector 0–7, with separate eight-slice clock limits at 4 and 5."""
    _dsc_slices_selector(slices)
    index, data = _forum(edid, record_index)
    _put(data, 11, 15, slices)
    return _replace(edid, index, _pack_forum(data, cru_packing))


def set_dsc_max_chunk_bytes(
    edid: EdidData, chunk_kb: int, *, cru_packing: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set 1–64 KiB per line. Zero resets the code without adding a missing byte.

    With DSC enabled an existing byte reset to code zero still declares 1 KiB.
    CRU packing writes that byte for any populated DSC group, even with a blank code.
    """
    _number(chunk_kb, 0, 64, "DSC max chunk KiB")
    index, data = _forum(edid, record_index)
    if chunk_kb == 1 and len(data) < 13:
        data.extend(bytes(13 - len(data)))
    _put(data, 12, 63, chunk_kb - 1 if chunk_kb else 0)
    return _replace(edid, index, _pack_forum(data, cru_packing))


def set_dsc_frl_rate(
    edid: EdidData, rate: int, *, cru_packing: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set the DSC-specific FRL selector."""
    _number(rate, 0, len(FRL_GBPS) - 1, "DSC FRL rate")
    index, data = _forum(edid, record_index)
    _put(data, 11, 240, rate << 4)
    return _replace(edid, index, _pack_forum(data, cru_packing))


def _tmds(value: int, *, forum: bool, allow_unassigned: bool) -> int:
    label = "TMDS character rate" if forum else "TMDS clock"
    _boolean(allow_unassigned, "Allow unassigned TMDS codes")
    if type(value) is int and value >= 0 and value % 5:
        raise ValueError(f"{label} must be a multiple of 5 MHz")
    maximum = 600 if forum else 340
    _number(value, 0, 1275 if allow_unassigned else maximum, label)
    if forum and not allow_unassigned and 0 < value <= 340:
        raise ValueError(
            f"Forum TMDS character rate {value} MHz is invalid: use 0 (legacy ≤340 MHz TMDS without FRL) "
            "or 345–600 MHz in 5 MHz steps (FRL 1 requires ≥345 MHz; FRL 2+ requires 600 MHz)."
        )
    return value // 5


def set_max_tmds_character_rate(
    edid: EdidData, rate_mhz: int, *, allow_unassigned: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set the Forum TMDS rate in 5 MHz steps. Unassigned codes are for offline drafts."""
    value = _tmds(rate_mhz, forum=True, allow_unassigned=allow_unassigned)
    index, data = _forum(edid, record_index)
    _put(data, 4, 255, value)
    return _replace(edid, index, data)


def _pack_legacy(data: bytes | bytearray, cru_packing: bool) -> bytes:
    """Reclaim empty HDMI fields without shortening latency pairs or moving opaque data."""
    payload = bytes(data)
    if not _boolean(cru_packing, "cru_packing"):
        return payload
    video = _hdmi_video(payload)
    # Both flags and lengths must be zero, and the video header must be last.
    # Image size, 3D declarations and unknown suffixes keep the complete header.
    if video is not None and payload[video[0]:] == b"\0\0":
        payload = payload[:7] + bytes([payload[7] & ~32]) + payload[8:video[0]]
    if len(payload) <= 8:
        # The physical address is mandatory and can itself end with zeros.
        return payload[:5] + payload[5:].rstrip(b"\0")
    return payload


def set_hdmi_tmds_clock(
    edid: EdidData, clock_mhz: int, *, allow_unassigned: bool = False, cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Set the legacy TMDS clock in 5 MHz steps. Unassigned codes are for offline drafts."""
    value = _tmds(clock_mhz, forum=False, allow_unassigned=allow_unassigned)
    index, data = _legacy(edid, record_index)
    _put(data, 6, 255, value)
    return _replace(edid, index, _pack_legacy(data, cru_packing))


def set_hdmi_physical_address(
    edid: EdidData, address: str, *, cru_packing: bool = False, record_index: int | None = None,
) -> EdidData:
    """Set four CEC nibbles in dotted notation."""
    value = _address(address)
    index, data = _legacy(edid, record_index)
    data[3:5] = value
    return _replace(edid, index, _pack_legacy(data, cru_packing))


def set_hdmi_deep_color(
    edid: EdidData,
    *,
    dc_30bit: bool | None = None,
    dc_36bit: bool | None = None,
    dc_48bit: bool | None = None,
    dc_y444: bool | None = None,
    supports_ai: bool | None = None,
    dual_link_dvi: bool | None = None,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Update legacy deep color, auxiliary infoframe and dual-link DVI flags."""
    index, data = _legacy(edid, record_index)
    payload = _deep_color_payload(
        bytes(data), dc_30bit=dc_30bit, dc_36bit=dc_36bit, dc_48bit=dc_48bit,
        dc_y444=dc_y444, supports_ai=supports_ai, dual_link_dvi=dual_link_dvi,
    )
    return _replace(edid, index, _pack_legacy(payload, cru_packing))


def _deep_color_payload(
    payload: bytes, *,
    dc_30bit: bool | None = None,
    dc_36bit: bool | None = None,
    dc_48bit: bool | None = None,
    dc_y444: bool | None = None,
    supports_ai: bool | None = None,
    dual_link_dvi: bool | None = None,
) -> bytes:
    data = bytearray(payload)
    for mask, value in (
        (16, dc_30bit),
        (32, dc_36bit),
        (64, dc_48bit),
        (8, dc_y444),
        (128, supports_ai),
        (1, dual_link_dvi),
    ):
        _bit(data, 5, mask, value)
    return bytes(data)


def set_hdmi_content_types(
    edid: EdidData,
    *,
    graphics: bool | None = None,
    photo: bool | None = None,
    cinema: bool | None = None,
    game: bool | None = None,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Edit the four content bits below the latency and HDMI video presence flags."""
    index, data = _legacy(edid, record_index)
    for mask, value in ((1, graphics), (2, photo), (4, cinema), (8, game)):
        _bit(data, 7, mask, value)
    return _replace(edid, index, _pack_legacy(data, cru_packing))


def set_hdmi_latency(
    edid: EdidData,
    *,
    video_ms: int | None = None,
    audio_ms: int | None = None,
    interlaced_video_ms: int | None = None,
    interlaced_audio_ms: int | None = None,
    include: bool | None = None,
    include_interlaced: bool | None = None,
    video_supported: bool | None = None,
    audio_supported: bool | None = None,
    interlaced_video_supported: bool | None = None,
    interlaced_audio_supported: bool | None = None,
    unknown: list[Literal["video", "audio", "interlaced_video", "interlaced_audio"]] | None = None,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Edit latency pairs. Names in unknown write code 0 without changing the other times."""
    values = (video_ms, audio_ms, interlaced_video_ms, interlaced_audio_ms)
    support = (video_supported, audio_supported, interlaced_video_supported, interlaced_audio_supported)
    for value in (include, include_interlaced, *support):
        if value is not None:
            _boolean(value, "Latency flag")
    channels = ("video", "audio", "interlaced_video", "interlaced_audio")
    if unknown is None:
        unknown = []
    if not isinstance(unknown, list) or any(key not in channels for key in unknown):
        raise ValueError("Unknown latency channels must be video, audio, interlaced_video or interlaced_audio")
    if len(set(unknown)) != len(unknown):
        raise ValueError("Duplicate unknown latency channel")
    requested = []
    for key, duration, flag in zip(channels, values, support, strict=True):
        if duration is not None and _number(duration, 0, 500, key + "_ms") % 2:
            raise ValueError(f"{key}_ms must be a multiple of 2 ms")
        supplied = duration is not None or flag is not None
        if key in unknown and supplied:
            raise ValueError(f"Cannot mark {key} latency unknown while setting its duration or support")
        requested.append(supplied or key in unknown)
    if not any(requested) and include is None and include_interlaced is None and cru_packing is False:
        return edid
    if include is False and (any(requested) or include_interlaced):
        raise ValueError("Cannot remove latency fields while setting them")
    if include_interlaced is False and any(requested[2:]):
        raise ValueError("Cannot remove interlaced latency fields while setting them")

    index, data = _legacy(edid, record_index)
    flags = data[7] if len(data) >= 8 else 0
    old_length = 2 * bool(flags & 128) + 2 * bool(flags & 64)
    interlaced = include_interlaced if include_interlaced is not None else bool(flags & 64) or any(requested[2:])
    present = include if include is not None else bool(flags & 128) or any(requested) or interlaced
    size = 2 + 2 * interlaced if present else 0
    if not old_length and not size and cru_packing is False:
        return edid
    pairs = data[8 : 8 + min(size, old_length)].ljust(size, b"\0")
    for slot in range(size):
        ms, flag = values[slot], support[slot]
        if flag is False:
            if ms is not None:
                raise ValueError("An unsupported latency cannot also be assigned a time")
            pairs[slot] = 255
        elif ms is not None:
            pairs[slot] = ms // 2 + 1
        elif channels[slot] in unknown or (flag and pairs[slot] == 255):
            pairs[slot] = 0
    _put(data, 7, 192, {0: 0, 2: 128, 4: 192}[size])
    data[8 : 8 + old_length] = pairs
    return _replace(edid, index, _pack_legacy(data, cru_packing))


def _hdmi_owner(edid: EdidData, index: int) -> tuple[int, int | None, int]:
    """Identify an HDMI row by its block, collection and occurrence, even for identical duplicates."""
    block, _, rows = selected(edid)
    matches = [i for i, row in enumerate(rows) if row.tag == 3 and row.payload.startswith(OUI_HDMI)]
    if index not in matches:
        raise ValueError("Adding TV resolutions moved the selected HDMI record")
    return block, edid.cta_collection_index, matches.index(index)


def _videos(
    payload: bytes,
    *,
    vics: bytes | None = None,
    image_size: int | None = None,
    stereo: bytes | None = None,
    stereo_flags: int = 0,
) -> bytes:
    """Replace only the variable-length video section, preserving any opaque tail."""
    section = _hdmi_video(payload)
    if section is None:
        presence = payload[7] if len(payload) > 7 else 0
        start = 8 + 2 * bool(presence & 128) + 2 * bool(presence & 64)
        end = start
        flags = 0
        old_vics = old_stereo = b""
    else:
        start, pos, end = section
        old_vics, old_stereo = payload[start + 2 : pos], payload[pos:end]
        flags = payload[start]
    if image_size is not None:
        flags = (flags & ~24) | (_number(image_size, 0, 3, "HDMI image size code") << 3)
    if stereo is not None:
        flags = (flags & 31) | stereo_flags
    else:
        stereo = old_stereo
    if vics is None:
        vics = old_vics
    if len(vics) > 7 or len(stereo) > 31:
        raise ValueError("HDMI video list exceeds the encoded length")
    if not flags and not vics and not stereo and section is None:
        return payload
    result = bytearray(payload)
    _put(result, 7, 32, 32)
    result[start:end] = bytes([flags, (len(vics) << 5) | len(stereo)]) + vics + stereo
    if len(result) > 31:
        raise ValueError("HDMI video data exceeds 31 payload bytes")
    return bytes(result)


def set_hdmi_vics(
    edid: EdidData,
    vics: list[int],
    *,
    image_size_code: int | None = None,
    add_missing_tv: bool = False,
    allow_unassigned: bool = False,
    allow_repeats: bool = False,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Set ordered HDMI VICs and optionally add missing regular TV modes in this collection.

    Unassigned or repeated codes require separate offline draft choices.
    """
    _boolean(add_missing_tv, "add_missing_tv")
    _boolean(allow_unassigned, "Allow unassigned HDMI codes")
    _boolean(allow_repeats, "allow_repeats")
    if not isinstance(vics, list):
        raise ValueError("HDMI VICs must be a list")
    for code in vics:
        _number(code, 0, 255, "HDMI VIC")
        if code not in HDMI_VICS and not allow_unassigned:
            raise ValueError(
                f"Invalid HDMI VIC {code}: must be codes 1-4 ({_hdmi_vics_legend()}) "
                "unless unassigned codes are allowed in an offline draft"
            )
    if not allow_repeats and len(set(vics)) != len(vics):
        dupes = sorted({v for v in vics if vics.count(v) > 1})
        raise ValueError(
            f"Duplicate HDMI VIC ({format_choices(dupes)}). "
            "Allow repeated codes for an offline draft or remove duplicates."
        )
    index, data = _legacy(edid, record_index)
    required = dict.fromkeys(HDMI_VICS[v] for v in vics if v in HDMI_VICS)
    present = set(_vics(edid))
    missing = [vic for vic in required if vic not in present]
    if missing and not add_missing_tv:
        labels = format_choices(format_vic(v) for v in sorted(missing))
        raise ValueError(
            f"Add matching CTA VICs before the HDMI list: {labels} "
            "(or pass add_missing_tv=True to add them automatically)"
        )
    if add_missing_tv and (conflicts := required.keys() & set(_vics(edid, restricted=True))):
        labels = format_choices(format_vic(v) for v in sorted(conflicts))
        raise ValueError(
            f"Cannot add regular TV resolutions for 4:2:0-only CTA VICs: {labels}. "
            "Use move_video_encoding(..., to_y420_only=False) to move them to a regular Video Data Block first."
        )

    # Replacing the HDMI list first can free exactly the space the TV modes need.
    # Keep the subsequent 3D and 4:2:0 remaps, including those in this HDMI record.
    payload = _videos(bytes(data), vics=bytes(vics), image_size=image_size_code)
    result = _replace(edid, index, _pack_legacy(payload, cru_packing))
    if missing:
        owner = _hdmi_owner(edid, index)
        for vic in missing:
            result = add_video_mode(result, vic)
            if _hdmi_owner(result, index) != owner:
                raise ValueError("Adding TV resolutions moved the selected HDMI record")
    return result


def set_hdmi_3d(
    edid: EdidData,
    entries: list[tuple[int, int, int]],
    *,
    structures_all: int = 0,
    mask: int | None = None,
    enabled: bool = True,
    cru_packing: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Write an optional common 3D bitmap and (SVD index, structure, detail) tuples."""
    _boolean(enabled, "3D enabled")
    _number(structures_all, 0, 65535, "3D structure bitmap")
    if not enabled and (structures_all or mask is not None or entries):
        raise ValueError("Cannot advertise structures while disabling 3D")
    if bad_bits := structures_all & ~0x817F:
        raise ValueError(
            f"Reserved bit in HDMI 3D structure bitmap 0x{structures_all:04X} "
            f"(reserved mask ~0x817F; disallowed bits 0x{bad_bits:04X}; valid bits: 0–6, 8, 15)"
        )
    index, data = _legacy(edid, record_index)
    count = min(16, len(_vics(edid)))
    raw = bytearray()
    flags = 128 if enabled else 0
    if structures_all:
        raw.extend(structures_all.to_bytes(2, "big"))
        flags |= 32 if mask is None else 64
    if mask is not None:
        if count == 0:
            raise ValueError(
                "No regular SVDs exist for HDMI 3D mask indexing (add a video mode to a regular Video Data Block first)"
            )
        _number(mask, 1, (1 << count) - 1, "HDMI 3D mask")
        if not structures_all:
            raise ValueError("A 3D mask needs common structures")
        raw.extend(mask.to_bytes(2, "big"))
    seen = set()
    for item in entries:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            raise ValueError("Expected HDMI 3D entries of (index, structure, detail)")
        pos, code, detail = item
        if count == 0:
            raise ValueError(
                "No regular SVDs exist for HDMI 3D indexing (add a video mode to a regular Video Data Block first)"
            )
        _number(pos, 0, count - 1, "3D SVD index")
        _number(code, 0, 8, "3D structure")
        _number(detail, 0, 10, "3D detail")
        if code == 7 or (code != 8 and detail) or 2 <= detail <= 5:
            raise ValueError(
                f"Invalid HDMI 3D structure or detail at entry ({pos}, {code}, {detail}): "
                "structure must be 0–6 or 8 (7 is reserved); detail must be 0 unless structure is 8 "
                "(side-by-side half), which accepts detail 0, 1, or 6–10"
            )
        if (pos, code) in seen:
            raise ValueError("Duplicate HDMI 3D entry")
        seen.add((pos, code))
        raw.append(pos << 4 | code)
        if code == 8:
            raw.append(detail << 4)
    payload = _videos(bytes(data), stereo=bytes(raw), stereo_flags=flags)
    return _replace(edid, index, _pack_legacy(payload, cru_packing))


def remap_3d(
    payload: bytes,
    positions: list[int | None],
    *,
    removed_vics: list[int] | None = None,
    new_count: int | None = None,
) -> bytes:
    """Carry HDMI aliases and 3D advertisements along with their original SVDs.

    Each original SVD position gives its new absolute position or None. Preserve
    the low reserved detail nibble and never grant an inserted mode 3D support.
    """
    if not payload.startswith(OUI_HDMI):
        raise ValueError("Expected an HDMI vendor record")
    section = _hdmi_video(payload)
    if section is None:
        return payload
    start, pos, end = section
    removed = set(removed_vics or ())
    vics = bytes(v for v in payload[start + 2 : pos] if HDMI_VICS.get(v) not in removed)
    if not payload[start] & 128:
        if pos != end:
            raise ValueError("Ambiguous HDMI 3D bytes without presence flag")
        return _videos(payload, vics=vics)

    def destination(index: int) -> int | None:
        if index >= len(positions):
            raise ValueError("HDMI 3D references a missing SVD")
        target = positions[index]
        if target is not None and (not 0 <= target < 16 or new_count is not None and target >= new_count):
            raise ValueError("HDMI 3D reference cannot be moved beyond the first 16 SVDs")
        return target

    multi = payload[start] >> 5 & 3
    if multi == 3 or pos + 2 * multi > end:
        raise ValueError("Invalid or incomplete HDMI 3D structure map")
    data = bytearray()
    flags = 128
    expanded_mask = False
    if multi:
        common = payload[pos : pos + 2]
        pos += 2
        mask = (1 << min(16, len(positions))) - 1
        if multi == 2:
            mask = int.from_bytes(payload[pos : pos + 2], "big")
            pos += 2
        mapped = 0
        for bit in range(16):
            if mask & (1 << bit):
                target = destination(bit)
                if target is not None:
                    mapped |= 1 << target
        if mapped:
            data.extend(common)
            size = new_count if new_count is not None else sum(i is not None for i in positions)
            if multi == 2 or mapped != (1 << min(16, size)) - 1:
                expanded_mask = multi == 1
                flags |= 64
                data.extend(mapped.to_bytes(2, "big"))
            else:
                flags |= 32

    while pos < end:
        index, code = divmod(payload[pos], 16)
        length = 1 + int(code >= 8)
        if pos + length > end:
            raise ValueError("Truncated per-VIC HDMI 3D entry")
        target = destination(index)
        if target is not None:
            data.append(target << 4 | code)
            data.extend(payload[pos + 1 : pos + length])
        pos += length
    if not data and payload[start + 1] & 31:
        flags = 0
    try:
        return _videos(payload, vics=vics, stereo=bytes(data), stereo_flags=flags)
    except ValueError as exc:
        if expanded_mask and "exceeds 31 payload bytes" in str(exc):
            raise ValueError(
                "HDMI video data exceeds 31 payload bytes because preserving HDMI 3D while removing a VIC in "
                "slots 1–16 expands 3D_Multi_present from 1 (no mask) to 2 (adds a 2-byte 3D_MASK). "
                "Remove another VIC/3D entry or adjust HDMI 3D first."
            ) from exc
        raise


def set_freesync_range(
    edid: EdidData,
    min_hz: int,
    max_hz: int,
    *,
    enabled: bool = True,
    version: int | None = None,
    legacy_max_hz: int | None = None,
    upgrade_version: bool = False,
    record_index: int | None = None,
) -> EdidData:
    """Create or change an AMD FreeSync range, optionally updating v3 legacy fallback or upgrading to v3."""
    match = find_record(edid, 3, OUI_AMD, record_index)
    payload = _freesync_payload(
        match[1].payload if match else None, min_hz, max_hz, enabled=enabled, version=version,
        legacy_max_hz=legacy_max_hz, upgrade_version=upgrade_version,
    )
    return write_record(edid, match[0] if match else None, 3, payload)


def _freesync_payload(
    payload: bytes | None,
    min_hz: int,
    max_hz: int,
    *,
    enabled: bool,
    version: int | None = None,
    restrict: bool = False,
    legacy_max_hz: int | None = None,
    upgrade_version: bool = False,
) -> bytes:
    _boolean(enabled, "enabled")
    upgrade = _boolean(upgrade_version, "upgrade_version")
    _number(min_hz, 1, 255, "FreeSync minimum")
    _number(max_hz, min_hz, 4095, "FreeSync maximum")
    if version is not None:
        _number(version, 1, 3, "FreeSync version")
    if payload is not None:
        original = _parse_amd_vsdb(payload)
        if original.version > 3:
            raise ValueError(
                f"AMD FreeSync version {original.version} cannot be edited in place; "
                "replace the AMD record explicitly to change its version"
            )
        if version is not None and version != original.version:
            if original.version in (1, 2) and version == 3 and upgrade:
                data = bytearray(payload).ljust(15, b"\0")
                data[3] = 3
                change_max = True
            else:
                hint = (
                    " Pass upgrade_version=True to upgrade v1/v2 to v3."
                    if original.version in (1, 2) and version == 3
                    else ""
                )
                raise ValueError(
                    f"Existing AMD FreeSync record is version {original.version}, requested version {version}. "
                    f"Replace the AMD record explicitly to change its version.{hint}"
                )
        else:
            version = original.version
            data = bytearray(payload)
            change_max = original.max_refresh_rate_hz != max_hz
            # A v3 panel may advertise a lower ceiling to legacy readers.
            # Narrowing its extended range must never raise that ceiling.
            restrict |= version == 3 and max_hz <= original.max_refresh_rate_hz
    else:
        version = version if version is not None else (3 if max_hz > 255 else 1)
        data = bytearray(OUI_AMD + bytes([version])).ljust({1: 8, 2: 13, 3: 15}[version], b"\0")
        change_max = True
    if version < 3 and max_hz > 255:
        raise ValueError(
            f"FreeSync rates above 255 Hz require version 3 (got {max_hz} Hz on version {version}). "
            "Pass version=3, upgrade_version=True to upgrade."
        )
    if legacy_max_hz is not None:
        if version != 3:
            raise ValueError(
                f"legacy_max_hz applies only to FreeSync version 3 (current version: {version})"
            )
        _number(legacy_max_hz, 0, 255, "FreeSync legacy_max_hz")
        if legacy_max_hz > max_hz:
            raise ValueError(
                f"FreeSync legacy_max_hz ({legacy_max_hz} Hz) cannot exceed max_hz ({max_hz} Hz)"
            )
        if enabled and 0 < legacy_max_hz < min_hz:
            raise ValueError(
                f"FreeSync minimum ({min_hz} Hz) would exceed legacy_max_hz ({legacy_max_hz} Hz)"
            )
    _bit(data, 4, 1, enabled)
    data[5] = min_hz
    if change_max:
        data[6] = min(max_hz, data[6] if restrict else 255)  # legacy fallback
        if version == 3:
            data[13] = max_hz & 255
            _put(data, 14, 3, (max_hz >> 8) & 3)
            _put(data, 20, 3, max_hz >> 10)
    if legacy_max_hz is not None:
        data[6] = legacy_max_hz
    updated = bytes(data)
    if restrict and enabled and 0 < updated[6] < min_hz and updated != payload:
        raise ValueError(
            f"FreeSync minimum ({min_hz} Hz) would exceed the legacy fallback maximum ({updated[6]} Hz) "
            f"on version 3. Pass legacy_max_hz (up to {min(255, max_hz)} Hz) to update it."
        )
    return updated


def set_dolby_vision(
    edid: EdidData,
    *,
    payload: bytes | None = None,
    version: int | None = None,
    global_dimming: bool | None = None,
    yuv422_12bit: bool | None = None,
    target_min_pq: int | None = None,
    target_max_pq: int | None = None,
    target_min_nits: float | None = None,
    target_max_nits: float | None = None,
    record_index: int | None = None,
) -> EdidData:
    """Edit one known Dolby Vision profile, create v0/v1/v2 with version, or supply a complete payload."""
    if version is not None:
        _number(version, 0, 2, "Dolby Vision version")
    if target_min_pq is not None and target_min_nits is not None:
        raise ValueError("Specify either target_min_pq or target_min_nits, not both")
    if target_max_pq is not None and target_max_nits is not None:
        raise ValueError("Specify either target_max_pq or target_max_nits, not both")
    match = find_record(edid, 7, b"\x01" + OUI_DOLBY, record_index)
    if payload is None:
        if match:
            payload = match[1].payload[1:]
        elif version is not None:
            size = {0: 17, 1: 7, 2: 7}[version]
            initial = bytearray(size)
            initial[0] = version << 5
            payload = OUI_DOLBY + bytes(initial)
        else:
            raise ValueError(
                "A complete Dolby Vision payload is required for a new record "
                "(or pass version=0, 1, or 2 to create one with default fields)"
            )
    if not isinstance(payload, bytes):
        raise ValueError("Dolby Vision payload must be bytes")
    profile = _parse_dolby_vision_vsvdb(payload).profile
    if profile is None:
        raw_version = payload[3] >> 5 if len(payload) >= 4 else "?"
        raise ValueError(
            f"Unsupported Dolby Vision version {raw_version} layout ({len(payload)} payload bytes; "
            "expected v0=20 bytes, v1=10 or 13 bytes, or v2>=10 bytes)"
        )
    if version is not None and version != profile.version:
        raise ValueError(
            f"Existing Dolby Vision record is version {profile.version}, requested version {version}"
        )
    active_version: int = profile.version
    data = bytearray(payload)
    _bit(data, 3, 1, yuv422_12bit)
    _bit(data, 3 if active_version == 0 else 4, 1 if active_version == 1 else 4, global_dimming)
    if active_version == 1:
        if target_min_nits is not None:
            if type(target_min_nits) not in (int, float) or not math.isfinite(target_min_nits):
                raise ValueError(f"Dolby Vision v1 target_min_nits must be 0–1 cd/m², got {target_min_nits!r}")
            if not 0 <= target_min_nits <= 1:
                raise ValueError(
                    f"Dolby Vision v1 target_min_nits must be 0–1 cd/m² (got {target_min_nits:g})"
                )
            code = max(0, min(127, round(127 * math.sqrt(target_min_nits))))
            data[5] = (data[5] & 1) | (code << 1)
        if target_max_nits is not None:
            if type(target_max_nits) not in (int, float) or not math.isfinite(target_max_nits):
                raise ValueError(f"Dolby Vision v1 target_max_nits must be 100–6450 cd/m², got {target_max_nits!r}")
            if not 100 <= target_max_nits <= 6450:
                raise ValueError(
                    f"Dolby Vision v1 target_max_nits must be 100–6450 cd/m² in 50 cd/m² steps "
                    f"(got {target_max_nits:g})"
                )
            code = max(0, min(127, round((target_max_nits - 100) / 50)))
            data[4] = (data[4] & 1) | (code << 1)
    else:
        if target_min_nits is not None:
            pq = _pq_to_code(target_min_nits)
            target_min_pq = max(0, min(31, round(pq / 20))) * 20 if active_version == 2 else pq
        if target_max_nits is not None:
            pq = _pq_to_code(target_max_nits)
            target_max_pq = 2055 + max(0, min(31, round((pq - 2055) / 65))) * 65 if active_version == 2 else pq
    for slot, pq_code in enumerate((target_min_pq, target_max_pq)):
        if pq_code is None:
            continue
        _number(pq_code, 0, 4095, "Dolby Vision PQ code")
        if active_version == 1:
            raise ValueError(
                "Dolby Vision version 1 encodes luminance directly, without PQ codes; "
                "use target_min_nits (0–1 cd/m²) or target_max_nits (100–6450 cd/m²)"
            )
        if active_version == 0:
            shift = 4 if slot == 0 else 0
            _put(data, 16, 15 << shift, (pq_code & 15) << shift)
            data[17 + slot] = pq_code >> 4
        else:
            origin, step, hi_code = ((0, 20, 620), (2055, 65, 4070))[slot]
            value, remainder = divmod(pq_code - origin, step)
            if remainder or not 0 <= value <= 31:
                label = "minimum" if slot == 0 else "maximum"
                if pq_code < origin:
                    nearest = f"nearest valid: {origin} ({_pq_luminance(origin):.4g} cd/m²)"
                elif pq_code > hi_code:
                    nearest = f"nearest valid: {hi_code} ({_pq_luminance(hi_code):.4g} cd/m²)"
                else:
                    lower = origin + ((pq_code - origin) // step) * step
                    upper = lower + step
                    nearest = (
                        f"nearest valid: {lower} ({_pq_luminance(lower):.4g} cd/m²) "
                        f"or {upper} ({_pq_luminance(upper):.4g} cd/m²)"
                    )
                raise ValueError(
                    f"Dolby Vision version 2 {label} PQ code {pq_code} cannot be represented exactly "
                    f"(valid range {origin}–{hi_code}, step {step}; {nearest})."
                )
            _put(data, 4 + slot, 248, value << 3)
    checked = _parse_dolby_vision_vsvdb(bytes(data)).profile
    if (
        checked and checked.target_min_pq is not None and checked.target_max_pq is not None
        and checked.target_min_pq > checked.target_max_pq
    ):
        raise ValueError(
            f"Dolby Vision minimum PQ exceeds maximum PQ ({checked.target_min_pq} > {checked.target_max_pq})"
        )
    return write_record(edid, match[0] if match else None, 7, b"\x01" + bytes(data))
