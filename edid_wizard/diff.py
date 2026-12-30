"""Compare parsed fields independently from the complete byte buffers."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import fields, is_dataclass
from typing import Any

from .format import _audio_codec_name, format_all_fields
from .layout import cta_descriptors
from .modes import ESTABLISHED_III
from .parser.base import parse_cvt_timing, parse_standard_timing
from .parser.displayid import _VESA_OUI
from .parser.models import (
    BaseBlock,
    CtaBlock,
    CtaRecord,
    DetailedTiming,
    DisplayDescriptor,
    DisplayIdBlock,
    DisplayIdEnumeratedTiming,
    DisplayIdEotf,
    DisplayIdTiming,
    EdidData,
    HdrStaticMetadata,
    ShortAudioDescriptor,
)

__all__ = [
    "compare_documents",
    "diff_bytes",
    "diff_dict_lists",
    "diff_dicts",
    "diff_edid_fields_text",
]

# A field path always refers to a physical block and a record in wire order.
# Exclude aggregate aliases, serialized copies and calculated checksums. The
# byte pane compares the complete document separately, including all of these.
_IGNORED = {
    "raw",
    "raw_payload",
    "raw_byte",
    "offset",
    "record_index",
    "index",
    "slot",
    "svd_index",
    "parse_warnings",
    "issues",
    "checksum",
}
_CTA_HEADER = {
    "revision",
    "underscan",
    "basic_audio",
    "ycbcr444",
    "ycbcr422",
    "native_dtds",
    "detailed_timings",
    "cta_3d_structures",
    "records",
}
_LIST_NAMES = {
    1: "audio_data_block",
    2: "video_data_block",
    6: "video_formats",
}
_EXTENDED_LIST_NAMES = {
    13: "video_preferences",
    14: "y420_video_data_block",
    20: "speaker_locations",
    34: "displayid_timings",
    35: "displayid_enumerated_timings",
    42: "displayid_enumerated_timings",
}


def _record_name(row: CtaRecord) -> str:
    if isinstance(row.decoded, list):
        if row.tag == 7 and row.payload:
            return _EXTENDED_LIST_NAMES.get(row.payload[0], "items")
        return _LIST_NAMES.get(row.tag, "items")
    if isinstance(row.decoded, HdrStaticMetadata):
        return "hdr_static"
    name = type(row.decoded).__name__
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _displayid_payload_indices(value: DisplayIdBlock) -> set[int]:
    """Physical records kept as payloads in the structured comparison."""
    represented = {t.record_index for t in value.timings}
    represented.update(t.record_index for t in value.enumerated_timings)
    represented.update(t.record_index for t in value.code_lists)
    represented.update(t.record_index for t in value.nested_cta_records)
    represented.update(t.record_index for t in value.eotfs)
    represented.update(t.record_index for t in value.interfaces)
    represented.update(t.record_index for t in value.timing_ranges)
    represented.update(t.record_index for t in value.adaptive_sync)
    # Only the singleton metadata below lacks a physical record index.
    metadata = {
        0: value.product_identity,
        0x20: value.product_identity,
        1: value.display_params,
        0x21: value.display_params,
        0x12: value.tiled_topology,
        0x28: value.tiled_topology,
    }
    return {
        i for i, record in enumerate(value.data_blocks)
        if i not in represented and not metadata.get(record.tag)
    }


def _cta_descriptor_leaves(prefix: str, desc: bytes, revision: int) -> Iterator[tuple[str, Any]]:
    """Emit structured leaves for non-DTD descriptors stored in a CTA-861 extension."""
    if len(desc) != 18:
        yield f"{prefix}.payload", desc.hex()
        return
    tag = desc[3]
    yield f"{prefix}.tag", tag
    if desc[2] or desc[4]:
        yield f"{prefix}.header", desc[:5].hex()
    if tag == 0xFA:
        for slot, pos in enumerate(range(5, 17, 2)):
            pair = desc[pos : pos + 2]
            try:
                timing = parse_standard_timing(pair, revision)
            except ValueError:
                yield f"{prefix}.standard_timings[{slot}].raw", pair.hex()
                continue
            if timing is not None:
                yield f"{prefix}.standard_timings[{slot}].h_active", timing.h_active
                yield f"{prefix}.standard_timings[{slot}].aspect_ratio", timing.aspect_ratio
                yield f"{prefix}.standard_timings[{slot}].refresh_rate", timing.refresh_rate
        if desc[17] != 10:
            yield f"{prefix}.trailer", desc[17]
    elif tag == 0xF7:
        if desc[5] != 10:
            yield f"{prefix}.revision", desc[5]
        for bit, dmt_id in enumerate(ESTABLISHED_III):
            if desc[6 + bit // 8] & (128 >> (bit % 8)):
                yield f"{prefix}.established_timings_iii[{bit}]", dmt_id
        if (desc[11] & 0x0F) or any(desc[12:18]):
            yield f"{prefix}.reserved", bytes([desc[11] & 0x0F, *desc[12:18]]).hex()
    elif tag == 0xF8:
        if desc[5] != 1:
            yield f"{prefix}.version", desc[5]
        for slot, pos in enumerate(range(6, 18, 3)):
            cvt_code = desc[pos : pos + 3]
            try:
                cvt = parse_cvt_timing(cvt_code)
            except ValueError:
                yield f"{prefix}.cvt_timings[{slot}].raw", cvt_code.hex()
                continue
            if cvt is not None:
                yield f"{prefix}.cvt_timings[{slot}].v_active", cvt.v_active
                yield f"{prefix}.cvt_timings[{slot}].aspect_ratio", cvt.aspect_ratio
                yield f"{prefix}.cvt_timings[{slot}].preferred_rate", cvt.preferred_rate
                yield from _leaves(f"{prefix}.cvt_timings[{slot}].rates", cvt.rates)
                yield f"{prefix}.cvt_timings[{slot}].reduced_blanking", cvt.reduced_blanking
    else:
        yield f"{prefix}.payload", desc[5:].hex()


def _leaves(path: str, value: Any, *, index_eotfs: bool = False, revision: int = 4) -> Iterator[tuple[str, Any]]:
    """Emit native, JSON-safe scalar values even when adding or removing a whole section."""
    if value is None:
        return
    if isinstance(value, bytes):
        yield path, value.hex()
    elif isinstance(value, (tuple, list)):
        for index, item in enumerate(value):
            yield from _leaves(f"{path}[{index}]", item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(f"{path}.{key}", item)
    elif isinstance(value, ShortAudioDescriptor) and _audio_codec_name(value) is None:
        yield f"{path}.payload", value.raw.hex()
    elif isinstance(value, CtaRecord):
        yield f"{path}.tag", value.tag
        if value.tag == 7 and value.payload:
            yield f"{path}.extended_tag", value.payload[0]
        if value.error:
            yield f"{path}.error", value.error
        if value.decoded is None:
            yield f"{path}.payload", value.payload.hex()
        else:
            yield from _leaves(f"{path}.{_record_name(value)}", value.decoded)
    elif isinstance(value, DisplayDescriptor):
        yield f"{path}.tag", value.tag
        if value.text is not None:
            field_name = {0xFC: "monitor_name", 0xFF: "monitor_serial"}.get(value.tag, "text")
            yield f"{path}.{field_name}", value.text
        elif value.dcm_coefficients is not None:
            for color, (a3, a2) in zip(("red", "green", "blue"), value.dcm_coefficients, strict=True):
                yield f"{path}.dcm.{color}_a3", a3 / 100
                yield f"{path}.dcm.{color}_a2", a2 / 100
        elif value.tag not in (0xFD, 0xFA, 0xF7, 0xF8, 0x10):
            yield f"{path}.payload", value.raw[5:].hex()
    elif not isinstance(value, type) and is_dataclass(value):
        for field in fields(value):
            name = field.name
            if name in _IGNORED:
                continue
            if isinstance(value, CtaBlock) and value.records and name not in _CTA_HEADER:
                continue
            if (
                isinstance(value, BaseBlock)
                and value.descriptors
                and name
                in {
                    "other_descriptors",
                    "detailed_timings",
                    "monitor_name",
                    "monitor_serial",
                }
            ):
                continue
            if isinstance(value, DisplayIdBlock):
                if name in {"data_blocks", "timings", "enumerated_timings", "eotfs"}:
                    continue
                if name == "eotf" and value.eotfs:
                    # The singular attribute aliases the last decoded curve.
                    physical = index_eotfs or len(value.eotfs) > 1
                    for curve in value.eotfs:
                        prefix = f"{path}.records[{curve.record_index}]" if physical else path
                        yield from _leaves(f"{prefix}.eotf", curve)
                    continue
            key = name + "_code" if isinstance(value, HdrStaticMetadata) and name.endswith("luminance") else name
            yield from _leaves(f"{path}.{key}", getattr(value, name))
        if isinstance(value, CtaBlock):
            try:
                descriptors = cta_descriptors(value.raw)
            except ValueError:
                descriptors = ()
            for desc_index, desc in enumerate(descriptors):
                if desc[:2] == b"\x00\x00":
                    yield from _cta_descriptor_leaves(f"{path}.descriptors[{desc_index}]", desc, revision)
        if isinstance(value, DisplayIdEotf) and value.raw_payload:
            # White, individual and parametric selectors can change with identical samples.
            yield f"{path}.control", value.raw_payload[0]
        if isinstance(value, DetailedTiming) and value.interlaced:
            yield f"{path}.frame_v_active", value.frame_v_active
            yield f"{path}.frame_v_total", value.frame_v_total
        if isinstance(value, DisplayIdBlock):
            payloads = _displayid_payload_indices(value)
            for index, record in enumerate(value.data_blocks):
                prefix = f"{path}.records[{index}]"
                yield f"{prefix}.tag", record.tag
                yield f"{prefix}.revision", record.revision
                if index in payloads:
                    yield f"{prefix}.payload", record.payload.hex()
            groups: tuple[Sequence[DisplayIdTiming | DisplayIdEnumeratedTiming], ...] = (
                value.timings,
                value.enumerated_timings,
            )
            for group in groups:
                for index, timing in enumerate(group):
                    kind = "timings" if isinstance(timing, DisplayIdTiming) else "enumerated_timings"
                    prefix = f"{path}.records[{timing.record_index}]" if value.data_blocks else path
                    slot = timing.slot if value.data_blocks else index
                    yield from _leaves(f"{prefix}.{kind}[{slot}]", timing)
    else:
        yield path, value


def _document_fields(edid: EdidData, indexed_eotfs: set[int]) -> Iterator[tuple[str, Any]]:
    yield from _leaves("base", edid.base)
    if not edid.extensions:
        # Also support callers constructing EdidData directly.
        yield from _leaves("cta", edid.cta)
        yield from _leaves("displayid", edid.displayid)
        return
    for ext in edid.extensions:
        prefix = f"extensions[{ext.index}]"
        yield f"{prefix}.tag", ext.tag
        if ext.error:
            yield f"{prefix}.error", ext.error
        if ext.decoded is not None:
            name = {
                0x02: "cta", 0x10: "vtb", 0x40: "display_info", 0x50: "localized", 0x60: "dpvl", 0x70: "displayid",
            }.get(ext.tag, "data")
            yield from _leaves(
                f"{prefix}.{name}",
                ext.decoded,
                index_eotfs=ext.index in indexed_eotfs,
                revision=edid.base.edid_revision,
            )
        elif ext.tag == 0xF0 and not ext.error:
            for offset, tag in enumerate(ext.raw[1:127], 1):
                if tag:
                    yield f"{prefix}.block_map[{offset}]", tag


def _indexed_eotfs(original: EdidData, modified: EdidData) -> set[int]:
    """Use physical record labels on both sides if either has repeated transfer records."""
    return {
        ext.index for doc in (original, modified) for ext in doc.extensions
        if isinstance(ext.decoded, DisplayIdBlock) and sum(r.tag == 0x0E for r in ext.decoded.data_blocks) > 1
    }


def _field_changes(original: EdidData, modified: EdidData) -> list[dict[str, Any]]:
    indexed_eotfs = _indexed_eotfs(original, modified)
    before = dict(_document_fields(original, indexed_eotfs))
    after = dict(_document_fields(modified, indexed_eotfs))
    changes = []
    covered = set()
    for key in dict.fromkeys((*before, *after)):
        a, b = before.get(key), after.get(key)
        if type(a) is not type(b) or a != b:
            changes.append({"field": key, "original": a, "modified": b})
            covered.add(key.split(".", 1)[0])
    # A damaged or opaque block can differ without a decoded change. Explain
    # those edits at the physical byte location instead of implying equality.
    for start in range(0, max(len(original.raw), len(modified.raw)), 128):
        prefix = f"extensions[{start // 128}]" if start else "base"
        if prefix in covered:
            continue
        a_block, b_block = original.raw[start : start + 128], modified.raw[start : start + 128]
        if a_block == b_block:
            continue
        for offset in range(max(len(a_block), len(b_block))):
            av = a_block[offset] if offset < len(a_block) else None
            bv = b_block[offset] if offset < len(b_block) else None
            if av != bv:
                changes.append({"field": f"{prefix}.bytes[{offset}]", "original": av, "modified": bv})
    return changes


def compare_documents(original: EdidData, modified: EdidData) -> dict[str, Any]:
    """Return one comparison model for CLI and web clients. Count actual offsets only."""
    fields_changed = _field_changes(original, modified)
    bytes_changed = diff_bytes(original.raw, modified.raw)
    return {
        "field_diffs": fields_changed,
        "byte_changes": bytes_changed,
        "total_field_changes": len(fields_changed),
        "total_byte_changes": sum(row["offset"] != "length_mismatch" for row in bytes_changed),
    }


def _is_section_header(label: str) -> bool:
    return label.startswith("— ") and label.endswith(" —")


def _fields_to_ordered_dict(pairs: list[tuple[str, str]]) -> dict[str, str]:
    """Preserve empty values and repeated occurrences while omitting presentation headings."""
    counts: dict[str, int] = {}
    result: dict[str, str] = {}
    for label, text in pairs:
        if _is_section_header(label):
            continue
        counts[label] = counts.get(label, 0) + 1
        key = label if counts[label] == 1 else f"{label} [{counts[label]}]"
        result[key] = text
    return result


def _opaque_displayid_changes(original: EdidData, modified: EdidData) -> Iterator[str]:
    """Report payload edits hidden by identical tag, revision and length summaries."""
    for left, right in zip(original.extensions, modified.extensions, strict=False):
        a, b = left.decoded, right.decoded
        if left.raw == right.raw or not isinstance(a, DisplayIdBlock) or not isinstance(b, DisplayIdBlock):
            continue
        opaque = _displayid_payload_indices(a) & _displayid_payload_indices(b)
        # These records carry raw data in JSON alongside named fields in the text summary.
        opaque.difference_update(row.record_index for block in (a, b) for row in block.brightness_ranges)
        for index in sorted(opaque):
            old, new = a.data_blocks[index], b.data_blocks[index]
            x, y = old.payload, new.payload
            if old.tag != new.tag or old.revision != new.revision or len(x) != len(y) or x == y:
                continue
            if old.tag == 0x0E:
                continue  # The transfer summary includes opaque records with their payloads.
            if old.tag == 0x7E and not old.revision and (
                (a.displayport and x.startswith(_VESA_OUI)) or (b.displayport and y.startswith(_VESA_OUI))
            ):
                continue
            offsets = [i for i, byte in enumerate(x) if byte != y[i]]
            before = bytes(x[i] for i in offsets).hex(" ").upper()
            after = bytes(y[i] for i in offsets).hex(" ").upper()
            label = f"Extension {left.index} · DID Record {index} (0x{old.tag:02X})"
            yield f"{label} · payload bytes {offsets}: {before} -> {after}"


def diff_edid_fields_text(edid1: EdidData, edid2: EdidData) -> list[str]:
    """Report human-readable field changes. Never parse these lines to reconstruct JSON."""
    indexed_eotfs = _indexed_eotfs(edid1, edid2)
    before = _fields_to_ordered_dict(format_all_fields(edid1, indexed_eotfs=indexed_eotfs))
    after = _fields_to_ordered_dict(format_all_fields(edid2, indexed_eotfs=indexed_eotfs))
    result = []
    for key in dict.fromkeys((*before, *after)):
        if key != "Checksum" and before.get(key) != after.get(key):
            result.append(f"{key}: {before.get(key, '(absent)')} -> {after.get(key, '(absent)')}")
    if result:
        result.extend(_opaque_displayid_changes(edid1, edid2))
    elif edid1.raw != edid2.raw:
        for row in _field_changes(edid1, edid2):
            result.append(f"{row['field']}: {row['original']} -> {row['modified']}")
    return result


def diff_dicts(orig: Any, modified: Any, path: str = "") -> list[dict[str, Any]]:
    """Recursively compare two dicts; return a list of field-diff records.

    Each record is ``{"field": <dotted path>, "original": ..., "modified": ...}``.
    Lists are compared element-wise via :func:`diff_dict_lists`. Scalars
    that differ produce a single record at the current path.
    """
    diffs: list[dict[str, Any]] = []

    if isinstance(orig, dict) and isinstance(modified, dict):
        all_keys = set(list(orig.keys()) + list(modified.keys()))
        for key in sorted(all_keys):
            child_path = f"{path}.{key}" if path else key
            o_val = orig.get(key)
            m_val = modified.get(key)
            if o_val != m_val:
                if isinstance(o_val, dict) and isinstance(m_val, dict):
                    diffs.extend(diff_dicts(o_val, m_val, child_path))
                elif isinstance(o_val, list) and isinstance(m_val, list):
                    diffs.extend(diff_dict_lists(o_val, m_val, child_path))
                else:
                    diffs.append(
                        {
                            "field": child_path,
                            "original": o_val,
                            "modified": m_val,
                        }
                    )
    elif orig != modified:
        diffs.append({"field": path or "(root)", "original": orig, "modified": modified})

    return diffs


def diff_dict_lists(orig: list[Any], modified: list[Any], path: str) -> list[dict[str, Any]]:
    """Compare two lists element-by-element with index suffixes in the path."""
    diffs: list[dict[str, Any]] = []
    max_len = max(len(orig), len(modified))
    for i in range(max_len):
        child_path = f"{path}[{i}]"
        if i >= len(orig):
            diffs.append({"field": child_path, "original": None, "modified": modified[i]})
        elif i >= len(modified):
            diffs.append({"field": child_path, "original": orig[i], "modified": None})
        elif orig[i] != modified[i]:
            if isinstance(orig[i], dict) and isinstance(modified[i], dict):
                diffs.extend(diff_dicts(orig[i], modified[i], child_path))
            else:
                diffs.append({"field": child_path, "original": orig[i], "modified": modified[i]})
    return diffs


# ---------------------------------------------------------------------------
# Byte-level diff (used by the web UI's /api/diff endpoint)
# ---------------------------------------------------------------------------


def diff_bytes(orig_raw: bytes, mod_raw: bytes) -> list[dict[str, Any]]:
    """Compare two raw EDID blobs byte-by-byte over the union of offsets.

    Returns one record per differing offset, formatted as hex strings so
    the result can be JSON-serialized without further conversion.

    When the two blobs differ in length (a common case when an extension
    block is added or stripped — each extension is 128 bytes), every
    offset in the tail of the longer blob is emitted as a record with
    the missing side set to ``None`` so the UI can distinguish "byte
    removed" from "byte unchanged". The leading length_mismatch record is
    metadata, excluded from the changed-byte total.
    """
    byte_changes: list[dict[str, Any]] = []
    orig_len = len(orig_raw)
    mod_len = len(mod_raw)
    if orig_len != mod_len:
        byte_changes.append(
            {
                "offset": "length_mismatch",
                "original": f"{orig_len} bytes",
                "modified": f"{mod_len} bytes",
            }
        )
    max_len = max(orig_len, mod_len)
    for offset in range(max_len):
        if offset >= orig_len:
            byte_changes.append(
                {
                    "offset": f"0x{offset:04X}",
                    "original": None,
                    "modified": f"0x{mod_raw[offset]:02X}",
                }
            )
        elif offset >= mod_len:
            byte_changes.append(
                {
                    "offset": f"0x{offset:04X}",
                    "original": f"0x{orig_raw[offset]:02X}",
                    "modified": None,
                }
            )
        elif orig_raw[offset] != mod_raw[offset]:
            byte_changes.append(
                {
                    "offset": f"0x{offset:04X}",
                    "original": f"0x{orig_raw[offset]:02X}",
                    "modified": f"0x{mod_raw[offset]:02X}",
                }
            )
    return byte_changes
