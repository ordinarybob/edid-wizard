"""Local EDID authoring, inspection and delivery review shared by both interfaces.

The source, the working copy and the target device reading are distinct.
No method in this module opens a device or stages a boot override.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import fields, is_dataclass
from fractions import Fraction
from typing import Any

from ._capabilities import _rows
from ._invariants import validate_complete_edid
from ._validation_contract import nominal_hz_rounded
from .diagnostics import (
    assess_signal_stress,
    classified_observations,
    compare_observations,
    drm_mode_aliases,
    observations,
)
from .format import (
    _audio_codec_name,
    _vision_v1_note,
    cta_record_summary,
    cta_transmission_note,
    displayid_adaptive_rates,
    displayid_transfer_summaries,
    dpvl_fields,
)
from .layout import (
    EXTENSIONS,
    Record,
    cta_collection,
    cta_descriptors,
    cta_records,
    cta_start,
    displayid_records,
    extension_override,
    vtb_sections,
)
from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES, ESTABLISHED_III, VideoMode
from .modifier._adaptive import drm_vrr_range
from .modifier._common import EditingDocument
from .modifier._depth import six_bpc_restriction
from .modifier._descriptors import InvalidDescriptorHeader, base_slots, integer, is_padding
from .modifier._displayid_section import _Section as _DisplayIdSection
from .modifier._parameters import describe_parameters, parameters
from .modifier.base import CRU_ESTABLISHED_TIMINGS, _property_payload, _timing_list_offsets
from .modifier.blocks import EXTENSION_KINDS
from .modifier.dispatch import _select, apply_modification_from_op, iter_modifier_specs
from .modifier.displayid import _timing_insertion
from .modifier.program import plan_timing, program_timing
from .parser import (
    AUDIO_EXTENSION_NAMES,
    AUDIO_FORMAT_NAMES,
    ESTABLISHED_TIMINGS,
    SAMPLE_RATES_KHZ,
    CvtTiming,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdBlock,
    DisplayIdEotf,
    DisplayIdTiming,
    DolbyVisionVsdb,
    DpvlBlock,
    EdidData,
    Extension,
    HfVsdb,
    LocalizedBlock,
    ShortAudioDescriptor,
    StandardTiming,
    parse_edid,
)
from .parser._common import AUDIO_CODEC_FLAGS, SPEAKER_IDS, SPEAKER_LAYOUTS
from .parser._cta_aux import OUI_UWA
from .parser.displayid import displayid_version_issue, tile_fields
from .signals import HDMI_VICS, Inventory, Mode, Signal, displayid_aspect_code, inventory
from .timing import TIMING_METHODS, TimingParams, _cru_starting_signal, _recover_refresh_hz
from .validation import (
    DSC_SLICES,
    FRL_GBPS,
    LinkLimits,
    displayid_rb3_rates,
    drm_inferred_modes,
    hdmi_vrr_ceiling,
    hdmi_vrr_signals,
    hdmi_vrr_unmodeled,
    link_limits,
    validate_candidate_report,
    validate_draft_report,
    validate_export,
    validate_export_report,
)
from .video_formats import video_format_catalog

MAX_PLAN_BYTES = 1 << 20
MAX_OPERATIONS = 512

_CTA = {
    1: "Audio formats", 2: "TV resolutions", 3: "Vendor data", 4: "Speaker allocation",
    5: "VESA display transfer characteristics", 6: "Video format", 7: "Extended data",
}
_CTA_EXTENDED = {
    0: "Video capability", 1: "Vendor video", 2: "VESA display device", 3: "VESA timing extension",
    4: "HDMI video", 5: "Colorimetry", 6: "Static HDR metadata", 7: "Dynamic HDR metadata",
    8: "Native video resolution", 13: "Video format preference", 14: "4:2:0 only resolutions",
    15: "4:2:0 capability map", 17: "Vendor audio", 18: "HDMI audio", 19: "Room configuration",
    20: "Speaker location", 32: "InfoFrame data", 33: "Product information",
    34: "DisplayID Type VII detailed timing", 35: "DisplayID Type VIII timing codes",
    42: "DisplayID Type X formula timing", 120: "Extension count override",
    121: "HDMI Forum sink capability", 122: "HDMI Forum source-based tone mapping",
}
_DISPLAYID = {
    0: "Product identification", 1: "Display parameters", 2: "Color characteristics",
    3: "Type I detailed timings", 4: "Type II detailed timings", 5: "Type III short timings",
    6: "Type IV timing codes", 7: "VESA DMT bitmap", 8: "CTA video bitmap",
    9: "Timing range", 10: "Product serial", 11: "ASCII text", 12: "Display device",
    13: "Power sequencing", 14: "Transfer characteristics", 15: "Display interface", 16: "Stereo display",
    17: "Type V short timings", 18: "Tiled display", 19: "Type VI detailed timings",
    32: "Product identification", 33: "Display parameters", 34: "Type VII detailed timings",
    35: "Type VIII timing codes", 36: "Type IX formula timings", 37: "Dynamic timing range",
    38: "Display interface features", 39: "Stereo display", 40: "Tiled display", 41: "Container ID",
    42: "Type X formula timings", 43: "Adaptive Sync", 44: "AR/VR head-mounted display",
    45: "AR/VR layer", 46: "Brightness range", 126: "Vendor data", 127: "Vendor data",
    129: "CTA data blocks",
}
_VENDOR_NAMES = {
    b"\x03\x0c\x00": "HDMI", b"\xd8\x5d\xc4": "HDMI Forum", b"\x1a\x00\x00": "AMD FreeSync",
    b"\x46\xd0\x00": "Dolby", b"\x8b\x84\x90": "HDR10+", OUI_UWA: "UWA",
    b"\x5c\x12\xca": "Microsoft", b"\xfb\xbb\x1a": "UHD Alliance",
    b"\x4b\x04\x00": "NVIDIA", b"\xfa\x10\x00": "Apple", b"\x6e\x0c\x00": "ASUS",
    b"\xb9\x14\x00": "MStar", b"\x47\xe0\x00": "InFocus", b"\xfa\x12\x00": "THX",
}


def _edit_rates(timing: DetailedTiming | DisplayIdTiming) -> dict[str, float | None]:
    """Recover manual targets for opening and for a paste across clock precisions."""
    if isinstance(timing, DetailedTiming):
        # CRU recovers edit targets from the stored active and blank counts.
        # A 1.4 base timing's wire rate also includes the separate borders.
        ht = timing.h_active + timing.h_blanking
        vt, step = timing.frame_v_active + timing.frame_v_blanking, 10
    else:
        ht, vt = timing.h_active + timing.h_blank, timing.v_active + timing.v_blank
        step = 1 if timing.timing_type == 7 else 10
    return _signal_rates(timing.pixel_clock_khz, ht, vt, timing.interlaced, step)


def _signal_rates(clock_khz: int, ht: int, vt: int, interlaced: bool, step: int) -> dict[str, float | None]:
    def recover(tick: int) -> float | None:
        # CRU rounds a copied clock upward before running Init at the destination.
        clock = (clock_khz + tick - 1) // tick * tick
        return _recover_refresh_hz(clock, ht, vt, interlaced=interlaced, clock_step_khz=tick)

    return {"edit_refresh_hz": recover(step), "other_step_refresh_hz": recover(1 if step == 10 else 10)}


def _preview_signal(t: TimingParams, kind: int) -> dict[str, Any]:
    result: dict[str, Any] = _json_value(t)
    ht, vt = t.h_active + t.h_blanking, t.v_active + t.v_blanking
    result.update(_signal_rates(t.pixel_clock_khz, ht, vt, t.interlaced, 1 if kind == 7 else 10))
    result.update(refresh_rate=t.refresh_rate, frame_rate=t.frame_rate)
    if not kind:
        # Frame units are explicit even when a source DTD could not hold this calculation.
        for field in ("v_active", "v_blanking", "v_front_porch", "v_sync_width"):
            result["frame_" + field] = result.pop(field)
        result.update(sync_type=3, h_total=t.h_total, h_rate_khz=t.h_rate_khz, frame_v_total=t.v_total)
    return result


def _resolve_displayid_preview_meta(
    source_edid: EdidData,
    planned_edid: EdidData,
    extension_index: int | None,
    *,
    created_displayid: bool,
    old: DisplayIdTiming | None,
    p: Mapping[str, Any],
    kind: int,
    t: TimingParams,
) -> tuple[int, bool, bool, int]:
    """Return (revision, preferred, ycbcr420, aspect_code) for a DisplayID preview."""
    grid = t.h_active, t.v_active
    if old is not None:
        raw_pref = p.get("preferred")
        raw_y420 = p.get("ycbcr420")
        preferred = old.preferred if raw_pref is None else raw_pref
        y420 = old.ycbcr420 if raw_y420 is None else raw_y420
        aspect = old.aspect_code if (old.h_active, old.v_active) == grid else displayid_aspect_code(*grid)
        revision = old.revision
        if kind == 7 and p.get("record_index") is None:
            if preferred and y420:
                raise ValueError(
                    "Cannot enable both preferred and YCbCr 4:2:0 on the same Type VII timing revision"
                )
            if revision < 2 and raw_y420 is True and not preferred:
                revision = 2
            elif revision >= 2 and raw_pref is True and not y420:
                revision = 0
    else:
        did_edid = planned_edid
        if extension_index is not None and did_edid.displayid_index != extension_index:
            did_edid = did_edid.with_extension(extension_index)
        after_did = did_edid.displayid
        before_did = (
            source_edid.displayid
            if extension_index is None or source_edid.displayid_index == extension_index
            else None
        )
        # Support both pre-insertion and post-insertion PlannedTiming.edid contracts.
        before_rows = before_did.timings if (before_did is not None and not created_displayid) else []
        after_rows = after_did.timings if after_did is not None else []
        if len(after_rows) == len(before_rows) + 1:
            inserted = after_rows[-1]
            for prev_row, cur_row in zip(before_rows, after_rows, strict=False):
                if (
                    prev_row.timing_type != cur_row.timing_type
                    or prev_row.revision != cur_row.revision
                    or prev_row.h_active != cur_row.h_active
                    or prev_row.v_active != cur_row.v_active
                    or prev_row.pixel_clock_khz != cur_row.pixel_clock_khz
                    or prev_row.preferred != cur_row.preferred
                    or prev_row.ycbcr420 != cur_row.ycbcr420
                    or prev_row.stereo != cur_row.stereo
                    or prev_row.aspect_code != cur_row.aspect_code
                ):
                    inserted = cur_row
                    break
            return inserted.revision, inserted.preferred, inserted.ycbcr420, inserted.aspect_code
        preferred = bool(p["preferred"]) if "preferred" in p else False
        y420 = bool(p["ycbcr420"]) if "ycbcr420" in p else False
        _, _, _, flags = _timing_insertion(
            _DisplayIdSection(did_edid), index=p.get("position"), record_index=p.get("record_index"),
            create=p.get("create", False), preferred=preferred, ycbcr420=y420,
            cru_type_i=p.get("cru_type_i", False),
        )
        revision = flags & 7
        aspect = displayid_aspect_code(*grid)
    if preferred and revision >= 2:
        raise ValueError(
            f"Preferred flag cannot be set on DisplayID timing revision {revision} (requires revision 0 or 1)"
        )
    if y420 and (kind != 7 or revision < 2):
        kind_label = "I" if kind == 1 else "VII"
        raise ValueError(
            f"YCbCr 4:2:0 flag requires a DisplayID Type VII timing at revision 2 or newer "
            f"(got Type {kind_label} revision {revision})"
        )
    return revision, preferred, y420, aspect


def preview_timing(raw: bytes, operation: dict[str, Any]) -> dict[str, Any]:
    """Calculate an uncommitted signal. Never edit the document or issue an approval."""
    if operation.get("type") == "cru_starting_timing":
        p = operation.get("params")
        if set(operation) != {"type", "params"}:
            extra = sorted(set(operation) - {"type", "params"})
            raise ValueError(
                "A CRU starting timing preview accepts only type and params for the target timing list "
                f"(unexpected: {', '.join(extra)})"
            )
        if not isinstance(p, dict) or set(p) != {"target"}:
            raise ValueError(
                "A CRU starting timing preview needs params containing only 'target' "
                "for the target timing list (base, cta, vtb, or displayid)"
            )
        if p["target"] not in ("base", "cta", "vtb", "displayid"):
            raise ValueError(
                f"Unknown target timing list {p['target']!r} for CRU starting timing preview; "
                "choose base, cta, vtb, or displayid"
            )
        validate_complete_edid(raw)
        base = parse_edid(raw).base
        first = base.detailed_timings[0] if base.detailed_timings else None
        t = _cru_starting_signal(first, bool(base.raw[20] & 128))
        result = _preview_signal(t, 0)
        result.update(cru_start=True, h_border=0, v_border=0, stereo_mode=0)
        # CalculateNative leaves the measured rate in the EDID form. SetType
        # reruns Init for DisplayID, recovering the rate at its own clock step.
        if first is not None and p["target"] != "displayid":
            scale = 2_000_000 if t.interlaced else 1_000_000
            result["edit_refresh_hz"] = (t.pixel_clock_khz * scale // (t.h_total * t.v_total)) / 1000
        return result
    if operation.get("type") != "program_timing":
        raise ValueError(
            f"Timing preview supports only a custom resolution timing calculation, got {operation.get('type')!r}"
        )
    if not isinstance(operation.get("params"), dict):
        raise ValueError("Timing preview 'params' must be a JSON object")
    extra_op = sorted(operation.keys() - {"type", "params", "extension"})
    if extra_op:
        raise ValueError(
            f"Unexpected timing preview field(s) for program_timing: {', '.join(extra_op)}. "
            "Allowed fields are: type, params, extension"
        )
    if "extension" in operation and type(operation["extension"]) is not int:
        raise ValueError("Timing preview 'extension' must be a physical block number (integer)")
    validate_complete_edid(raw)
    p = parameters(program_timing, operation["params"], label="Timing preview")
    edid = _select(parse_edid(raw), "timing", p, operation.get("extension"))
    planned = plan_timing(edid, **p, clipboard=True)
    t = planned.timing
    kind = planned.kind
    previous = planned.previous
    result = _preview_signal(t, kind)
    resolved_meta: dict[str, Any] = {
        "resolved_target": planned.target,
        "resolved_extension_index": planned.extension_index,
        "resolved_method": planned.method,
        "created_displayid": planned.created_displayid,
        "constraint_issues": list(planned.constraint_issues),
        "auto_notes": list(planned.auto_notes),
    }
    if not kind:
        separate = planned.target == "base" and planned.edid.base.raw[18:20] == b"\x01\x04"
        for field, value, maximum in (
            ("h_border", planned.h_border, 255),
            ("v_border", planned.v_border, 255),
            ("stereo_mode", p.get("stereo_mode"), 7),
        ):
            result[field] = integer(field, getattr(previous, field, 0) if value is None else value, 0, maximum)
        if separate and (result["h_border"] or result["v_border"]):
            # Keep preview and encoded EDID 1.4 totals identical, including inherited borders.
            ht = t.h_active + t.h_blanking + 2 * result["h_border"]
            vt = t.v_active + t.v_blanking + (4 if t.interlaced else 2) * result["v_border"]
            frame = t.pixel_clock_khz * 1000 / (ht * vt)
            result.update(
                h_total=ht, frame_v_total=vt, h_rate_khz=t.pixel_clock_khz / ht,
                frame_rate=frame, refresh_rate=frame * (2 if t.interlaced else 1),
            )
        result.update(resolved_meta)
        return result
    old = previous if isinstance(previous, DisplayIdTiming) else None
    revision, preferred, y420, aspect = _resolve_displayid_preview_meta(
        edid,
        planned.edid,
        planned.extension_index,
        created_displayid=planned.created_displayid,
        old=old,
        p=p,
        kind=kind,
        t=t,
    )
    raw_stereo = p.get("stereo")
    raw_aspect = p.get("aspect_code")
    result.update(
        timing_type=kind, revision=revision, preferred=preferred, ycbcr420=y420,
        stereo=integer("stereo", (old.stereo if old else 0) if raw_stereo is None else raw_stereo, 0, 2),
        aspect_code=integer("aspect_code", aspect if raw_aspect is None else raw_aspect, 0, 8),
        h_blank=result.pop("h_blanking"), v_blank=result.pop("v_blanking"),
        **resolved_meta,
    )
    return result


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, Fraction):
        # OVT clocks retain the 1000/1001 ratio through transport calculations.
        value = value.numerator if value.denominator == 1 else float(value)
    if isinstance(value, Mapping):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(v) for v in value]
    if not isinstance(value, type) and is_dataclass(value):
        result = {f.name: _json_value(getattr(value, f.name)) for f in fields(value)}
        if isinstance(value, (DetailedTiming, DisplayIdTiming)):
            result.update(_edit_rates(value))
        if isinstance(value, DetailedTiming):
            for name in ("h_total", "frame_v_total", "frame_v_active", "frame_v_blanking",
                         "frame_v_front_porch", "frame_v_sync_width", "refresh_rate", "h_rate_khz", "frame_rate"):
                result[name] = getattr(value, name)
        if isinstance(value, ShortAudioDescriptor):
            result["codec_name"] = _audio_codec_name(value)
        if isinstance(value, DolbyVisionVsdb) and value.profile and (note := _vision_v1_note(value.raw_payload)):
            result["profile"] = {"reader_note": note, **result["profile"]}
        if isinstance(value, StandardTiming):
            result["v_active"] = value.v_active
        if isinstance(value, CvtTiming):
            result["h_active"] = value.h_active
        if isinstance(value, DisplayDescriptor):
            result["text"] = value.text
            if value.dcm_coefficients is None:
                del result["dcm_coefficients"]
        if isinstance(value, DisplayIdEotf):
            result["has_transfer_data"] = value.has_transfer_data
        if isinstance(value, DisplayIdTiming):
            result.update(refresh_rate=value.refresh_rate, frame_rate=value.frame_rate)
        if isinstance(value, Mode):
            # Keep the original shape of modes without formula-specific fields.
            if value.requested_vblank_us is None:
                del result["requested_vblank_us"]
            if value.fractional_signal is None:
                del result["fractional_signal"]
            if details := value.formula_summary():
                result["formula_summary"] = details
        if isinstance(value, Signal):
            result.update(label=value.label, rate=value.rate, ceiling_hz=value.ceiling_hz, h_rate_khz=value.h_rate_khz)
        if isinstance(value, VideoMode):
            result.update(actual_refresh_hz=value.actual_refresh_hz)
        return result
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"Cannot represent a nonfinite display field ({value!r})")
    return value


def _records(records: Sequence[Record], base_offset: int = 0) -> list[dict[str, Any]]:
    rows = []
    for i, r in enumerate(records):
        oui = b""
        nested = []
        p = r.payload
        if r.revision is not None:
            name = _DISPLAYID.get(r.tag, f"DisplayID 0x{r.tag:02X}")
            if r.tag == 0x81:
                nested = _records(tuple(cta_collection(p, 0, len(p))), base_offset + r.offset + 3)
            if r.tag in (0x7E, 0x7F):
                name = f"{name} ({p[:3].hex('-').upper()})"
        elif r.tag == 7:
            name = _CTA_EXTENDED.get(p[0], f"Extended CTA 0x{p[0]:02X}")
            if p[0] in (1, 17):
                oui = p[1:4]
                name = "video" if p[0] == 1 else "audio"
        else:
            name = _CTA.get(r.tag, f"CTA tag {r.tag}")
            if r.tag == 3:
                oui = p[:3]
                name = "capabilities"
        if oui:
            vendor = _VENDOR_NAMES.get(oui, f"Vendor {oui[::-1].hex('-').upper()}")
            name = f"{vendor} {name}"
        rows.append({
            "index": i, "offset": base_offset + r.offset, "size": len(r.wire), "name": name, "tag": r.tag,
            "revision": r.revision, "wire": r.wire.hex(), "payload": p.hex(), "children": nested,
        })
        if r.revision is not None and r.tag in (0x12, 0x28) and len(p) >= 22:
            # CRU's editable prefix is a preview, never evidence of a valid tile for Linux.
            rows[-1]["tile_fields"] = _json_value(tile_fields(p[:22], r.tag == 0x28))
        if r.revision is None and (summary := cta_record_summary(r.tag, p)):
            rows[-1]["summary"] = summary
    return rows


def _extension(section: Extension, calculated_rates: Mapping[tuple[int, int], str]) -> dict[str, Any]:
    tag, raw = section.tag, section.raw
    result: dict[str, Any] = {
        "index": section.index, "tag": tag, "name": EXTENSIONS.get(tag, f"Unknown extension 0x{tag:02X}"),
        "raw": raw.hex(), "decoded": _json_value(section.decoded), "error": section.error,
        "checksum_valid": not sum(raw) % 256, "records": [], "free": None,
    }
    if section.error:
        return result
    try:
        if tag == 2:
            rows = cta_records(raw)
            result["records"] = _records(rows)
            if raw[1] in (1, 2, 3):
                # Legacy CEA keeps the original descriptor offset. Only
                # revision 3 can reclaim padding inside the collection.
                start = 4 + sum(len(r.wire) for r in rows) if raw[1] == 3 else cta_start(raw)
                result["free"] = 127 - start - 18 * len(cta_descriptors(raw))
            if raw[1] >= 2:
                result["header"] = {
                    "underscan": bool(raw[3] & 128), "basic_audio": bool(raw[3] & 64),
                    "ycbcr444": bool(raw[3] & 32), "ycbcr422": bool(raw[3] & 16), "native_dtds": raw[3] & 15,
                }
        if tag == 0x10:
            result["free"] = 122 - sum(len(r) for group in vtb_sections(raw) for r in group)
        if isinstance(section.decoded, DpvlBlock):
            result["dpvl_fields"] = dpvl_fields(section.decoded)
        if isinstance(section.decoded, LocalizedBlock):
            result["free"] = 122 - sum(t.size for t in section.decoded.tables)
        if tag == 0x70:
            rows = displayid_records(raw)
            if issue := displayid_version_issue(raw[1]):
                result["version_issue"] = issue
            result["records"] = _records(rows)
            result["name"] = f"DisplayID {raw[1] >> 4}.{raw[1] & 15}"
            result["free"] = 121 - sum(len(r.wire) for r in rows)
            if isinstance(section.decoded, DisplayIdBlock):
                for index, summary in displayid_transfer_summaries(section.decoded).items():
                    result["records"][index]["summary"] = summary
            if calculated_rates and result["decoded"]:
                for item in result["decoded"]["adaptive_sync"]:
                    if text := calculated_rates.get((item["min_hz"], item["max_hz"])):
                        item["calculated_rates"] = text
        if tag == 0xF0:
            result["map"] = [n for n in raw[1:127] if n]
    except ValueError as exc:
        result["error"] = str(exc)
    return result


def _property_text(edid: EdidData) -> dict[str, str]:
    """Keep editable text up to NUL or LF. Display labels deliberately trim trailing spaces."""
    names = {0xFC: "name", 0xFF: "text_serial"}
    values: dict[str, str] = {}
    for row in edid.base.descriptors:
        if isinstance(row, DisplayDescriptor) and row.tag in names:
            payload = _property_payload(row.raw)
            if payload:
                values.setdefault(names[row.tag], payload.decode("ascii", errors="replace"))
    return values


def _timing_list_issues(edid: EdidData) -> dict[str, dict[str, str | bool]]:
    """A damaged entry can still be cleared deliberately. A bad header needs a slot repair."""
    issues: dict[str, dict[str, str | bool]] = {}
    for name, tag in (("standard", None), ("additional", 0xFA), ("cvt", 0xF8), ("established-iii", 0xF7)):
        try:
            _timing_list_offsets(edid, tag)
        except ValueError as exc:
            reason = str(exc)
            blocked = isinstance(exc, InvalidDescriptorHeader)
            if blocked:
                reason += " In Four descriptor slots, remove that descriptor, then re-enter the valid rows."
            issues[name] = {"message": reason, "blocked": blocked}
    return issues


def _vrr_bounds(
    edid: EdidData,
    modes: Inventory,
    link: LinkLimits,
    drm_band: tuple[int, int] | None,
) -> dict[str, Any]:
    """Compute read-only VRR ceiling, rate, and feature bounds mirroring goals.py."""
    hdmi_base_hz: float | None = None
    hdmi_ceiling_hz: float | None = None
    hdmi_listed_ceiling_hz: float | None = None
    hdmi_rates: list[int] = []
    if link.vrr_min > 0:
        listed = hdmi_vrr_signals(edid, modes, link)
        possible = hdmi_vrr_unmodeled(edid, modes, link)
        by_mode = hdmi_vrr_ceiling(link, (*listed, *possible), by_mode=True)
        achievable = hdmi_vrr_ceiling(link, listed)
        listed_ceiling = max((s.hz for s in listed if not s.interlaced and s.hz >= 50), default=0.0)
        hdmi_base_hz = float(by_mode) if by_mode > 0 else None
        hdmi_ceiling_hz = float(achievable) if achievable > 0 else None
        hdmi_listed_ceiling_hz = float(listed_ceiling) if listed_ceiling > 0 else None
        hdmi_rates = sorted({nominal_hz_rounded(s.hz) for s in listed if not s.interlaced and s.hz >= 50})

    dp_fixed_min_hz: float | None = None
    dp_fixed_max_hz: float | None = None
    if drm_band is not None:
        aliases: list[Signal]
        try:
            aliases = [s for _, s in drm_mode_aliases(edid, modes)]
        except ValueError:
            aliases = []
        fixed_signals = [s for mode in modes.modes for s in mode.signals()] + aliases
        if fixed_signals:
            dp_fixed_min_hz = float(min(s.floor_hz for s in fixed_signals))
            dp_fixed_max_hz = float(max(s.ceiling_hz for s in fixed_signals))

    rb3_rates = (
        sorted(displayid_rb3_rates(modes))
        if any(isinstance(ext.decoded, DisplayIdBlock) and ext.decoded.adaptive_sync for ext in edid.extensions)
        else []
    )

    hf_rows = [row.decoded for row in _rows(edid) if isinstance(row.decoded, HfVsdb)]
    has_cinema_vrr = any(hf.cinema_vrr for hf in hf_rows)
    has_qms = any(hf.qms for hf in hf_rows)

    return {
        "hdmi_base_hz": hdmi_base_hz,
        "hdmi_ceiling_hz": hdmi_ceiling_hz,
        "hdmi_listed_ceiling_hz": hdmi_listed_ceiling_hz,
        "hdmi_rates": hdmi_rates,
        "dp_fixed_min_hz": dp_fixed_min_hz,
        "dp_fixed_max_hz": dp_fixed_max_hz,
        "displayid_rb3_rates": rb3_rates,
        "has_cinema_vrr": has_cinema_vrr,
        "has_qms": has_qms,
    }


def inspect_document(
    edid: EdidData, *, modes: Inventory | None = None,
    calculated_rates: Mapping[tuple[int, int], str] | None = None,
) -> dict[str, Any]:
    """Return the same physical inventory for file, device and operation results."""
    if modes is None:
        modes = inventory(edid)
    if calculated_rates is None:
        calculated_rates = displayid_adaptive_rates(edid, modes)
    warnings = observations(edid, modes)
    limits = None
    drm_range = None
    vrr_bounds = None
    try:
        link = link_limits(edid, strict=True)
        limits = _json_value(link)
        band: tuple[int, int] | None = None
        try:
            band = drm_vrr_range(edid)
        except ValueError as exc:
            warnings.append(str(exc))
        if band:
            drm_range = {"min_hz": band[0], "max_hz": band[1]}
        vrr_bounds = _vrr_bounds(edid, modes, link, band)
    except ValueError as exc:
        warnings.append(str(exc))
    return {
        "sha256": hashlib.sha256(edid.raw).hexdigest(), "size": len(edid.raw),
        "display_name": edid.display_name, "product_information": _json_value(edid.product_information),
        "property_text": _property_text(edid), "timing_list_issues": _timing_list_issues(edid),
        "base": _json_value(edid.base), "free_descriptors": sum(is_padding(s) for s in base_slots(edid.base.raw)),
        "extensions": [_extension(e, calculated_rates) for e in edid.extensions],
        "extension_override": extension_override(edid.raw),
        "effective_extension_count": edid.effective_extension_count,
        "modes": _json_value(modes.modes), "limits": limits, "drm_vrr_range": drm_range,
        "vrr_bounds": vrr_bounds,
        "six_bpc_restriction": six_bpc_restriction(edid),
        "warnings": list(dict.fromkeys(warnings)), "unresolved": modes.unresolved,
    }


def editor_catalog() -> dict[str, Any]:
    """Machine-readable labels, reference modes and exact parameters."""
    return {
        "operations": {
            spec.name: {"section": spec.section, "params": describe_parameters(spec.setter_fn)}
            for spec in iter_modifier_specs()
        },
        "timing_methods": dict(TIMING_METHODS), "extensions": dict(EXTENSION_KINDS),
        "established": [item[2] for item in ESTABLISHED_TIMINGS], "established_iii": list(ESTABLISHED_III),
        "cru_established": list(CRU_ESTABLISHED_TIMINGS),
        "cta_modes": {str(k): {**_json_value(v), "transmission": cta_transmission_note(k)}
                      for k, v in CTA_MODES.items()},
        "dmt_modes": _json_value(DMT_MODES),
        "hdmi_vics": _json_value(HDMI_VICS),
        "dmt_standard_codes": _json_value(DMT_STANDARD_CODES),
        "formats": _json_value(AUDIO_FORMAT_NAMES), "sample_rates": list(SAMPLE_RATES_KHZ),
        "audio_extensions": _json_value(AUDIO_EXTENSION_NAMES), "video_formats": video_format_catalog(),
        "audio_codec_flags": _json_value(AUDIO_CODEC_FLAGS), "speaker_layouts": _json_value(SPEAKER_LAYOUTS),
        "speaker_ids": _json_value(SPEAKER_IDS),
        "dsc_slices": _json_value(DSC_SLICES), "frl_gbps": list(FRL_GBPS),
        "cta": _json_value(_CTA), "extended_cta": _json_value(_CTA_EXTENDED), "displayid": _json_value(_DISPLAYID),
    }


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key {key!r}")
        result[key] = value
    return result


def _number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Expected a finite JSON number, got {token!r}")
    return value


def strict_json(text: str) -> Any:
    """Do not normalize duplicate fields, non-finite numbers or oversized plans."""
    if not isinstance(text, str):
        raise ValueError("Expected JSON text")
    byte_count = len(text.encode("utf-8"))
    if byte_count > MAX_PLAN_BYTES:
        raise ValueError(
            f"Expected at most 1 MiB ({MAX_PLAN_BYTES} bytes) of UTF-8 JSON, got {byte_count} bytes"
        )
    try:
        return json.loads(text, parse_constant=_number, parse_float=_number, object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep (simplify nested objects or arrays)") from exc


def _operations(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(op, dict) for op in value):
        raise ValueError("Expected an ordered list of operations (JSON array of operation objects)")
    if len(value) > MAX_OPERATIONS:
        raise ValueError(f"Use at most {MAX_OPERATIONS} operations in one edit (got {len(value)})")
    return value


def parse_operations(text: str) -> list[dict[str, Any]]:
    return _operations(strict_json(text))


class OperationError(ValueError):
    """A failed step in an atomic edit. No earlier result is committed."""

    def __init__(self, index: int, reason: str) -> None:
        super().__init__(f"Operation {index}: {reason}")
        self.index = index
        self.reason = reason


def edit_document(source: bytes, operations: list[dict[str, Any]]) -> EdidData:
    """Apply a plan in order, reparsing the exact result. Never modify the source."""
    return edit_with_origins(source, operations)[0]


def _use_excluded(step: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    """Supply only values hidden earlier in this plan, through the normal setter checks."""
    params = step.get("params")
    if not saved or not isinstance(params, dict):
        return step
    values = params.copy()
    if step.get("type") == "set_property_inclusion" and isinstance(params.get("include"), list):
        for key, field in (("name", "name"), ("serial", "text_serial"), ("range", "limits")):
            if key in params["include"] and field in saved:
                values.setdefault(field, saved[field])
        if "limits" in values and "range_template" in saved:
            values.setdefault("range_template", saved["range_template"])
    elif step.get("type") == "copy_resolutions" and (params.get("match_descriptors") or params.get("cru_mask")):
        for field, argument in (("name", "retained_name"), ("text_serial", "retained_serial")):
            if field in saved:
                values.setdefault(argument, saved[field])
    else:
        return step
    return {**step, "params": values}


def _remember_excluded(
    saved: dict[str, Any], before: EdidData, after: EdidData, step: dict[str, Any],
) -> None:
    """Keep local values from immediately before exclusion, including preceding edits."""
    if step["type"] in ("set_property_inclusion", "copy_resolutions"):
        base = before.base
        saved.update(_property_text(before))
        if limits := base.display_range_limits:
            saved["limits"] = [limits.min_v_rate_hz, limits.max_v_rate_hz, limits.min_h_rate_khz,
                               limits.max_h_rate_khz, limits.max_pixel_clock_mhz]
            for row in base.descriptors:
                if isinstance(row, DisplayDescriptor) and row.tag == 0xFD:
                    saved["range_template"] = row.raw.hex()
                    break
        params = step["params"] if step["type"] == "set_property_inclusion" else {}
        saved["include"] = params.get("include", [])
        for field in ("name", "text_serial", "limits", "range_template"):
            if field in params:
                saved[field] = params[field]
    if saved:
        for row in after.base.descriptors:
            if isinstance(row, DisplayDescriptor):
                if row.tag == 0xFC:
                    saved.pop("name", None)
                elif row.tag == 0xFF:
                    saved.pop("text_serial", None)
                elif row.tag == 0xFD:
                    saved.pop("limits", None)
                    saved.pop("range_template", None)


def edit_with_origins(
    source: bytes, operations: list[dict[str, Any]], *, original: bytes | None = None,
    excluded: dict[str, Any] | None = None,
) -> tuple[EdidData, tuple[int | None, ...], bool]:
    """Track surviving request slots across a plan, including automatic map changes."""
    document = EditingDocument.track(parse_edid(source))
    from_original = False
    saved: dict[str, Any] = {}
    for i, step in enumerate(_operations(operations), start=1):
        try:
            # A reviewed CRU repair may start with an overlong tile. Its selected row is
            # byte-matched before trimming and all framing must pass immediately after it.
            fields = step.get("params")
            tile_repair = (step.get("type") == "set_displayid_tiled_topology"
                           and isinstance(fields, dict) and "reviewed_tile" in fields)
            if step.get("type") != "remove_extension" and not tile_repair:
                validate_complete_edid(document.raw)
            step = _use_excluded(step, saved)
            updated = apply_modification_from_op(document, step)
            if tile_repair:
                validate_complete_edid(updated.raw)
            _remember_excluded(saved, document, updated, step)
            params = step.get("params", {})
            reset = step["type"] == "edit_list" and params.get("action") == "reset"
            if reset:
                # A reset can restore physical identifiers verbatim, even on
                # same-type blocks. Transfers from another device use copy operations.
                local = params["group"] in ("property", "hdmi") or params.get("restore_local")
                if original is not None or local:
                    baseline = original if original is not None else source
                    if bytes.fromhex(params["source"]) != baseline:
                        raise ValueError(
                            "Reset only from the display or file opened for editing. "
                            "To bring settings or extensions from another file, use copy_resolutions or "
                            "copy_extension instead."
                        )
            if original is not None and reset and params["group"] == "extensions":
                document = EditingDocument.track(updated)
                from_original = True
            elif isinstance(updated, EditingDocument):
                document = updated
            else:
                # A replacement with no retained positions cannot inherit sibling identities.
                document = EditingDocument.track(updated, (None,) * len(updated.extensions))
        except ValueError as exc:
            raise OperationError(i, str(exc)) from exc
    validate_complete_edid(document.raw)
    result = parse_edid(document.raw)
    if excluded is not None:
        excluded.clear()
        excluded.update(saved)
    return result, document.block_origins, from_original


def change_advice(before: EdidData, after: EdidData) -> list[str]:
    """Explain driver effects of the changes after validating the proposed bytes."""
    if before.raw == after.raw:
        return []
    warnings = []
    try:
        prior, band = drm_vrr_range(before), drm_vrr_range(after)
    except ValueError:
        # Ambiguous descriptors do not establish an effective range.
        pass
    else:
        if prior and not band:
            warnings.append("Linux loses the DisplayPort VRR range from the base EDID.")
        elif band and band != prior and band[1] - band[0] <= 10:
            warnings.append(
                f"This DisplayPort range spans {band[1] - band[0]} Hz. "
                "Intel i915 and AMD amdgpu in the Linux versions reviewed require more than 10 Hz."
            )
    if before.raw[128:] != after.raw[128:]:
        try:
            limits = link_limits(after)
            if limits.hdmi and 0 < limits.amd_min <= limits.amd_max <= limits.amd_min + 10:
                previous = link_limits(before)
                if (limits.amd_min, limits.amd_max) != (previous.amd_min, previous.amd_max):
                    warnings.append(
                        "For FreeSync over HDMI, the reviewed amdgpu driver requires more than 10 Hz "
                        "between the minimum and maximum. HDMI Forum VRR is a separate setting."
                    )
        except ValueError:
            # Conflicting records are reported by the regular link checks.
            pass
    if before.raw[24] & 1 and (
        not after.raw[24] & 1 or before.base.display_range_limits != after.base.display_range_limits
    ):
        try:
            inferred = drm_inferred_modes(before, inventory(before))
            if inferred - drm_inferred_modes(after, inventory(after)):
                warnings.append("The changed range can remove modes Linux infers from the display limits.")
        except ValueError as exc:
            warnings.append(f"Could not compare the modes Linux infers from the display limits. {exc}")
    return warnings


def validate_export_with_advice(
    before: EdidData, after: EdidData, *, allow_experimental: bool = False,
) -> list[str]:
    """Preserve advice about valid file edits even if the target later rejects them."""
    validate_export(before.raw, after.raw, allow_experimental=allow_experimental)
    return change_advice(before, after)


def warning_groups(warnings: list[str], existing: set[str]) -> dict[str, list[str]]:
    """Preserve display order within each group, including warnings about relocated records."""
    return {
        "existing_warnings": [w for w in warnings if w in existing],
        "new_warnings": [w for w in warnings if w not in existing],
    }


def review_document(
    original: bytes,
    candidate: bytes,
    *,
    allow_trial_overrides: bool = False,
    allow_experimental: bool = False,
) -> dict[str, Any]:
    """Explain separate file, hardware, and signal-stress checks without authorizing either."""
    draft_report = validate_draft_report(candidate, edited_from=original)
    draft_issues = [issue.to_dict() for issue in draft_report.issues]
    draft_active = (*draft_report.blocking, *draft_report.trial_confirmable)
    draft = list(dict.fromkeys(issue.message for issue in draft_active))

    errors: list[str] = []
    activation: list[str] = []
    warnings: list[str] = []
    existing: set[str] = set()
    export_issues: list[dict[str, object]] = []
    activation_issues: list[dict[str, object]] = []
    trial_confirmable_issues: list[dict[str, object]] = []
    hard_blocking_errors: list[str] = []
    experimental_issues: list[dict[str, object]] = []
    ok_for_supervised_trial = False
    signal_stress: list[dict[str, str]] = []
    signal_stress_errors: list[str] = []
    signal_stress_warnings: list[str] = []
    cat_obs: list[dict[str, object]] = []
    try:
        after, before = parse_edid(candidate), parse_edid(original)
    except ValueError as exc:
        msg = str(exc)
        errors.append(msg)
        hard_blocking_errors.append(msg)
        export_issues.append({
            "code": "parse_error",
            "tier": "structural_integrity",
            "scope": "export",
            "message": msg,
            "location": "",
            "remediation": "",
            "confirmable_for_trial": False,
        })
    else:
        warnings, existing = compare_observations(before, after)
        cat_obs = [issue.to_dict() for issue in classified_observations(after)]
        stress_findings = assess_signal_stress(before, after)
        signal_stress = [
            {"severity": finding.severity, "code": finding.code, "message": finding.message}
            for finding in stress_findings
        ]
        signal_stress_errors = [finding.message for finding in stress_findings if finding.severity == "error"]
        signal_stress_warnings = [finding.message for finding in stress_findings if finding.severity != "error"]

        export_report = validate_export_report(
            original, candidate, allow_trial_overrides=allow_trial_overrides, allow_experimental=allow_experimental,
        )
        export_issues = [issue.to_dict() for issue in export_report.issues]
        export_active = (
            export_report.hard_blocking
            if allow_experimental
            else export_report.blocking
            if allow_trial_overrides
            else (*export_report.blocking, *export_report.trial_confirmable)
        )
        errors = list(dict.fromkeys(issue.message for issue in export_active))
        hard_blocking_errors = list(dict.fromkeys(issue.message for issue in export_report.hard_blocking))
        seen_exp: set[tuple[str, str]] = set()
        for issue in export_report.experimental_overrides:
            dedup_key = (issue.code, issue.message)
            if dedup_key not in seen_exp:
                seen_exp.add(dedup_key)
                experimental_issues.append(issue.to_dict())
        if not export_report.hard_blocking:
            if not export_report.blocking or allow_experimental:
                warnings.extend(change_advice(before, after))
            candidate_report = validate_candidate_report(
                original, candidate, allow_trial_overrides=allow_trial_overrides, allow_experimental=allow_experimental,
            )
            activation_issues = [issue.to_dict() for issue in candidate_report.issues]
            trial_confirmable_issues = [issue.to_dict() for issue in candidate_report.trial_confirmable]
            ok_for_supervised_trial = candidate_report.ok_for_supervised_trial
            for issue in candidate_report.hard_blocking:
                if issue.message not in hard_blocking_errors:
                    hard_blocking_errors.append(issue.message)
            for issue in candidate_report.experimental_overrides:
                dedup_key = (issue.code, issue.message)
                if dedup_key not in seen_exp:
                    seen_exp.add(dedup_key)
                    experimental_issues.append(issue.to_dict())
            cand_active = (
                candidate_report.hard_blocking
                if allow_experimental
                else candidate_report.blocking
                if allow_trial_overrides
                else (*candidate_report.blocking, *candidate_report.trial_confirmable)
            )
            activation = list(dict.fromkeys(issue.message for issue in cand_active))
            if not allow_trial_overrides and not allow_experimental:
                for msg in signal_stress_errors:
                    if msg not in activation:
                        activation.append(msg)
        else:
            trial_confirmable_issues = [issue.to_dict() for issue in export_report.trial_confirmable]
            ok_for_supervised_trial = False

    can_activate = not errors and not activation
    can_experimental_activate = not draft and not hard_blocking_errors
    requires_experimental_override = can_experimental_activate and not can_activate

    return {
        "sha256": hashlib.sha256(candidate).hexdigest(),
        "original_sha256": hashlib.sha256(original).hexdigest(),
        "changed": candidate != original,
        "can_draft": not draft,
        "draft_errors": draft,
        "valid_export": not errors,
        "can_activate": can_activate,
        "can_experimental_activate": can_experimental_activate,
        "requires_experimental_override": requires_experimental_override,
        "hard_blocking_errors": hard_blocking_errors,
        "experimental_issues": experimental_issues,
        "errors": errors,
        "activation_errors": errors or activation,
        "warnings": warnings,
        **warning_groups(warnings, existing),
        "draft_issues": draft_issues,
        "export_issues": export_issues,
        "activation_issues": activation_issues,
        "trial_confirmable_issues": trial_confirmable_issues,
        "ok_for_supervised_trial": ok_for_supervised_trial,
        "signal_stress": signal_stress,
        "signal_stress_errors": signal_stress_errors,
        "signal_stress_warnings": signal_stress_warnings,
        "categorized_observations": cat_obs,
    }
