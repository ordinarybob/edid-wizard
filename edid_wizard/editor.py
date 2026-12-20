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

from ._invariants import validate_complete_edid
from .diagnostics import compare_observations, observations
from .format import cta_record_summary
from .layout import (
    EXTENSIONS,
    Record,
    cta_collection,
    cta_descriptors,
    cta_records,
    displayid_records,
    extension_override,
    vtb_sections,
)
from .modes import CTA_MODES, DMT_MODES, DMT_STANDARD_CODES, ESTABLISHED_III, VideoMode
from .modifier._adaptive import drm_vrr_range
from .modifier._common import EditingDocument
from .modifier._depth import six_bpc_restriction
from .modifier._descriptors import base_slots, is_padding
from .modifier._parameters import describe_parameters
from .modifier.blocks import EXTENSION_KINDS
from .modifier.dispatch import apply_modification_from_op, iter_modifier_specs
from .parser import (
    AUDIO_EXTENSION_NAMES,
    AUDIO_FORMAT_NAMES,
    ESTABLISHED_TIMINGS,
    SAMPLE_RATES_KHZ,
    CvtTiming,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdTiming,
    EdidData,
    Extension,
    LocalizedBlock,
    StandardTiming,
    parse_edid,
)
from .parser._common import AUDIO_CODEC_FLAGS, SPEAKER_IDS, SPEAKER_LAYOUTS
from .parser.displayid import displayid_version_issue
from .signals import HDMI_VICS, Mode, Signal, inventory
from .timing import TIMING_METHODS, _recover_refresh_hz
from .validation import (
    DSC_SLICES,
    FRL_GBPS,
    drm_inferred_modes,
    link_limits,
    validate_candidate,
    validate_draft,
    validate_export,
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
    b"\x46\xd0\x00": "Dolby", b"\x8b\x84\x90": "HDR10+",
    b"\x5c\x12\xca": "Microsoft", b"\xfb\xbb\x1a": "UHD Alliance",
    b"\x4b\x04\x00": "NVIDIA", b"\xfa\x10\x00": "Apple", b"\x6e\x0c\x00": "ASUS",
    b"\xb9\x14\x00": "MStar", b"\x47\xe0\x00": "InFocus", b"\xfa\x12\x00": "THX",
}


def _edit_rates(timing: DetailedTiming | DisplayIdTiming) -> dict[str, float | None]:
    """Recover manual targets for opening and for a paste across clock precisions."""
    if isinstance(timing, DetailedTiming):
        ht, vt, step = timing.h_total, timing.frame_v_total, 10
    else:
        ht, vt = timing.h_active + timing.h_blank, timing.v_active + timing.v_blank
        step = 1 if timing.timing_type == 7 else 10

    def recover(tick: int) -> float | None:
        # CRU rounds a copied clock upward before running Init at the destination.
        clock = (timing.pixel_clock_khz + tick - 1) // tick * tick
        return _recover_refresh_hz(clock, ht, vt, interlaced=timing.interlaced, clock_step_khz=tick)

    return {"edit_refresh_hz": recover(step), "other_step_refresh_hz": recover(1 if step == 10 else 10)}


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
        if isinstance(value, StandardTiming):
            result["v_active"] = value.v_active
        if isinstance(value, CvtTiming):
            result["h_active"] = value.h_active
        if isinstance(value, DisplayDescriptor):
            result["text"] = value.text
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
        raise ValueError("Cannot represent a nonfinite display field")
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
        if r.revision is None and (summary := cta_record_summary(r.tag, p)):
            rows[-1]["summary"] = summary
    return rows


def _extension(section: Extension) -> dict[str, Any]:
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
            if raw[1] == 3:
                result["free"] = 123 - sum(len(r.wire) for r in rows) - 18 * len(cta_descriptors(raw))
            if raw[1] >= 2:
                result["header"] = {
                    "underscan": bool(raw[3] & 128), "basic_audio": bool(raw[3] & 64),
                    "ycbcr444": bool(raw[3] & 32), "ycbcr422": bool(raw[3] & 16), "native_dtds": raw[3] & 15,
                }
        if tag == 0x10:
            result["free"] = 122 - sum(len(r) for group in vtb_sections(raw) for r in group)
        if isinstance(section.decoded, LocalizedBlock):
            result["free"] = 122 - sum(t.size for t in section.decoded.tables)
        if tag == 0x70:
            rows = displayid_records(raw)
            if issue := displayid_version_issue(raw[1]):
                result["version_issue"] = issue
            result["records"] = _records(rows)
            result["name"] = f"DisplayID {raw[1] >> 4}.{raw[1] & 15}"
            result["free"] = 121 - sum(len(r.wire) for r in rows)
        if tag == 0xF0:
            result["map"] = [n for n in raw[1:127] if n]
    except ValueError as exc:
        result["error"] = str(exc)
    return result


def inspect_document(edid: EdidData) -> dict[str, Any]:
    """Return the same physical inventory for file, device and operation results."""
    modes = inventory(edid)
    warnings = observations(edid, modes)
    limits = None
    drm_range = None
    try:
        limits = _json_value(link_limits(edid))
        if band := drm_vrr_range(edid):
            drm_range = {"min_hz": band[0], "max_hz": band[1]}
    except ValueError as exc:
        warnings.append(str(exc))
    return {
        "sha256": hashlib.sha256(edid.raw).hexdigest(), "size": len(edid.raw),
        "display_name": edid.display_name, "product_information": _json_value(edid.product_information),
        "base": _json_value(edid.base), "free_descriptors": sum(is_padding(s) for s in base_slots(edid.base.raw)),
        "extensions": [_extension(e) for e in edid.extensions],
        "extension_override": extension_override(edid.raw),
        "effective_extension_count": edid.effective_extension_count,
        "modes": _json_value(modes.modes), "limits": limits, "drm_vrr_range": drm_range,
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
        "cta_modes": _json_value(CTA_MODES), "dmt_modes": _json_value(DMT_MODES),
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
        raise ValueError("Expected a finite JSON number")
    return value


def strict_json(text: str) -> Any:
    """Do not normalize duplicate fields, non-finite numbers or oversized plans."""
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_PLAN_BYTES:
        raise ValueError("Expected at most 1 MiB of UTF-8 JSON")
    try:
        return json.loads(text, parse_constant=_number, parse_float=_number, object_pairs_hook=_unique_keys)
    except RecursionError as exc:
        raise ValueError("JSON nesting is too deep") from exc


def _operations(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not all(isinstance(op, dict) for op in value):
        raise ValueError("Expected an ordered list of operations")
    if len(value) > MAX_OPERATIONS:
        raise ValueError(f"Use at most {MAX_OPERATIONS} operations in one edit")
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


def edit_with_origins(
    source: bytes, operations: list[dict[str, Any]], *, original: bytes | None = None,
) -> tuple[EdidData, tuple[int | None, ...], bool]:
    """Track surviving request slots across a plan, including automatic map changes."""
    document = EditingDocument.track(parse_edid(source))
    from_original = False
    for i, step in enumerate(_operations(operations), start=1):
        try:
            if step.get("type") != "remove_extension":
                validate_complete_edid(document.raw)
            updated = apply_modification_from_op(document, step)
            params = step.get("params", {})
            if (step["type"] == "edit_list" and params.get("group") == "property"
                    and bytes.fromhex(params["source"]) != (original if original is not None else source)):
                raise ValueError("Restore properties only from the display or file opened for editing")
            if (original is not None and step["type"] == "edit_list" and params.get("group") == "extensions"
                    and params.get("action") == "reset" and bytes.fromhex(params["source"]) == original):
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
    return parse_edid(document.raw), document.block_origins, from_original


def change_advice(before: EdidData, after: EdidData) -> list[str]:
    """Explain driver effects of changed ranges after validating the proposed bytes."""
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


def validate_export_with_advice(before: EdidData, after: EdidData) -> list[str]:
    """Preserve advice about valid file edits even if the target later rejects them."""
    validate_export(before.raw, after.raw)
    return change_advice(before, after)


def warning_groups(warnings: list[str], existing: set[str]) -> dict[str, list[str]]:
    """Preserve display order within each group, including warnings about relocated records."""
    return {
        "existing_warnings": [w for w in warnings if w in existing],
        "new_warnings": [w for w in warnings if w not in existing],
    }


def review_document(original: bytes, candidate: bytes) -> dict[str, Any]:
    """Explain separate file and hardware checks without authorizing either."""
    errors: list[str] = []
    draft: list[str] = []
    activation: list[str] = []
    warnings: list[str] = []
    existing: set[str] = set()
    try:
        validate_draft(candidate)
    except ValueError as exc:
        draft.append(str(exc))
    try:
        after, before = parse_edid(candidate), parse_edid(original)
        warnings, existing = compare_observations(before, after)
        warnings.extend(validate_export_with_advice(before, after))
    except ValueError as exc:
        errors.append(str(exc))
    if not errors:
        try:
            validate_candidate(original, candidate)
        except ValueError as exc:
            activation.append(str(exc))
    return {
        "sha256": hashlib.sha256(candidate).hexdigest(),
        "original_sha256": hashlib.sha256(original).hexdigest(), "changed": candidate != original,
        "can_draft": not draft, "draft_errors": draft,
        "valid_export": not errors, "can_activate": not errors and not activation,
        "errors": errors, "activation_errors": errors or activation,
        "warnings": warnings, **warning_groups(warnings, existing),
    }
