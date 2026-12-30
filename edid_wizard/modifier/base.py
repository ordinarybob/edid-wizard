"""Revision-aware base block and short timing edits.

Wire encodings follow VESA E-EDID A1 and A2 §§3.4–3.10, and VTB-EXT
Release A §§2.4–2.6. Timing setters replace only the named list.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from decimal import Decimal

from .._pnp_id_codec import encode_pnp_id
from ..layout import checksum_block, vtb_sections
from ..modes import ESTABLISHED_III
from ..parser._common import ESTABLISHED_TIMINGS, SRGB_CHROMATICITY
from ..parser.base import (
    CVT_ASPECTS,
    CVT_RATES,
    DCM_BASE_VERSIONS,
    DCM_HEADER,
    _descriptor_issues,
    parse_cvt_timing,
    parse_range_limits,
    parse_standard_timing,
    range_formula_issues,
    standard_aspects,
)
from ._common import DESCRIPTOR_TAG_NAMES, EdidData, format_choices, rebuild_base_edid
from ._descriptors import (
    DUMMY,
    base_slots,
    boolean,
    integer,
    is_padding,
    is_timing,
    matching_slots,
    pack_cru_properties,
    replace_descriptors,
    validate_vtb_links,
    vtb_index,
    write_slots,
    write_vtb,
)


def _srgb_coords_text() -> str:
    coords = [
        ((SRGB_CHROMATICITY[2 + i] << 2) | ((SRGB_CHROMATICITY[i // 4] >> (6 - 2 * (i % 4))) & 3)) / 1024
        for i in range(8)
    ]
    return (
        f"red ({coords[0]:.4f}, {coords[1]:.4f}), green ({coords[2]:.4f}, {coords[3]:.4f}), "
        f"blue ({coords[4]:.4f}, {coords[5]:.4f}), white ({coords[6]:.4f}, {coords[7]:.4f})"
    )


_TIMING_SUPPORT_NAMES: dict[int, str] = {
    0: "default GTF",
    1: "range limits only",
    2: "secondary GTF",
    4: "CVT",
}


def _commit(edid: EdidData, base: bytearray) -> EdidData:
    if base == edid.base.raw:
        return edid
    return rebuild_base_edid(edid, checksum_block(bytes(base)))


def _apply_bit(byte: int, mask: int, flag: bool | None) -> int:
    if flag is None:
        return byte
    return byte | mask if boolean("Feature flag", flag) else byte & ~mask


_ASPECT_RATIO_TO_CODE = {ratio: code for code, ratio in enumerate(standard_aspects(4))}


def _number(name: str, value: float, low: float, high: float) -> float:
    if type(value) not in (float, int) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"{name} must be in {low}-{high}, got {value!r}")
    return value


def _encode_manufacturer_id(manufacturer_id: str) -> tuple[int, int]:
    b0, b1 = encode_pnp_id(manufacturer_id)
    return b0, b1


def set_manufacturer_id(
    edid: EdidData, manufacturer_id: str, *, cru_device_id: bool = False, allow_nonletters: bool = False,
) -> EdidData:
    """Set a three-letter PNP code or explicitly replace the whole seven-character CRU device ID."""
    base = bytearray(edid.base.raw)
    boolean("allow_nonletters", allow_nonletters)
    if boolean("cru_device_id", cru_device_id):
        if not isinstance(manufacturer_id, str) or not manufacturer_id.isascii():
            raise ValueError("A CRU device ID must use ASCII characters")
        device = manufacturer_id.strip().upper()
        if not re.fullmatch(r"[@-_]{3}[0-9A-F]{4}", device):
            raise ValueError("A CRU device ID needs three PNP characters and four hexadecimal digits")
        manufacturer_id = device[:3]
        nonletters = not manufacturer_id.isalpha()
        if allow_nonletters != nonletters:
            raise ValueError("Confirm nonletter PNP codes only for a CRU device ID that needs an offline draft")
        base[10:12] = int(device[3:], 16).to_bytes(2, "little")
    elif allow_nonletters:
        raise ValueError("Nonletter PNP codes require a CRU device ID")
    elif not isinstance(manufacturer_id, str) or len(manufacturer_id) != 3 or not all(
        "A" <= ch <= "Z" for ch in manufacturer_id
    ):
        raise ValueError("Manufacturer ID must be exactly 3 uppercase ASCII letters (A-Z)")
    base[8:10] = encode_pnp_id(manufacturer_id, allow_nonletters=allow_nonletters)
    return _commit(edid, base)


def set_model_code(edid: EdidData, model_code: int) -> EdidData:
    base = bytearray(edid.base.raw)
    base[10:12] = integer("Model code", model_code, 0, 65535).to_bytes(2, "little")
    return _commit(edid, base)


def set_serial_number(edid: EdidData, serial: int) -> EdidData:
    base = bytearray(edid.base.raw)
    base[12:16] = integer("Serial number", serial, 0, 0xFFFFFFFF).to_bytes(4, "little")
    return _commit(edid, base)


def _property_payload(row: bytes) -> bytes:
    """CRU stops at the first NUL or LF. Spaces before it belong to the text."""
    return row[5:].partition(b"\0")[0].partition(b"\n")[0]


def _text_descriptor(tag: int, title: str, text: str, previous: bytes | None) -> bytes:
    if not isinstance(text, str) or not 1 <= len(text) <= 13:
        raise ValueError(f"{title} must be 1-13 characters")
    if not all(32 <= ord(c) <= 126 for c in text):
        raise ValueError(f"{title} must contain only ASCII printable characters")
    value = text.encode("ascii")
    if previous:
        old = (_property_payload(previous) if tag in (0xFC, 0xFF)
               else previous[5:].partition(b"\n")[0].rstrip(b" \0"))
        if old == value:
            return previous
    payload = value if len(value) == 13 else (value + b"\n").ljust(13, b" ")
    return bytes([0, 0, 0, tag, 0]) + payload


def _set_text(edid: EdidData, tag: int, title: str, text: str, create: bool) -> EdidData:
    slots = base_slots(edid.base.raw)
    matches = matching_slots(slots, tag)
    previous = slots[matches[0]] if matches else None
    # A direct name or serial edit can repair legacy padding without changing
    # the visible text. Merely rearranging the descriptors keeps their bytes.
    if previous and tag in (0xFC, 0xFF) and b"\0" in previous[5:]:
        previous = None
    row = _text_descriptor(tag, title, text, previous)
    if not boolean("create", create) and not matches:
        raise ValueError(f"No {title.lower()} descriptor found")
    return replace_descriptors(edid, tag, [row])


def set_monitor_name(edid: EdidData, name: str, *, create: bool = False) -> EdidData:
    return _set_text(edid, 0xFC, "Monitor name", name, create)


def set_monitor_serial(edid: EdidData, serial: str, *, create: bool = False) -> EdidData:
    """Edit the serial string independently of the numeric serial in bytes 12–15."""
    return _set_text(edid, 0xFF, "Monitor serial", serial, create)


def set_display_text(edid: EdidData, text: str, *, create: bool = False) -> EdidData:
    return _set_text(edid, 0xFE, "Display text", text, create)


def set_display_color_management(
    edid: EdidData, slot: int, *,
    red_a3: float, red_a2: float, green_a3: float, green_a2: float, blue_a3: float, blue_a2: float,
) -> EdidData:
    """Set DCM coefficients in decimal units in one zero-based EDID descriptor slot."""
    if edid.base.raw[18:20] not in DCM_BASE_VERSIONS:
        raise ValueError("Display color management requires EDID 1.3 or 1.4")
    slots = base_slots(edid.base.raw)
    row = slots[integer("slot", slot, 0, 3)]
    if not row.startswith(DCM_HEADER) and not (slot and is_padding(row)):
        raise ValueError(
            "Choose a version 3 color management (Display Color Management) descriptor or an unused slot after slot 1"
        )
    data = bytearray(DCM_HEADER)
    for name, value in (
        ("red_a3", red_a3), ("red_a2", red_a2), ("green_a3", green_a3),
        ("green_a2", green_a2), ("blue_a3", blue_a3), ("blue_a2", blue_a2),
    ):
        scaled = Decimal(str(_number(name, value, -327.68, 327.67))) * 100
        if scaled != int(scaled):
            raise ValueError(f"{name} must be in steps of 0.01")
        data.extend(int(scaled).to_bytes(2, "little", signed=True))
    slots[slot] = bytes(data)
    return write_slots(edid, slots)


def remove_display_descriptor(edid: EdidData, slot: int) -> EdidData:
    """Remove a display descriptor by physical slot. Use the timing API for DTDs."""
    slots = base_slots(edid.base.raw)
    row = slots[integer("slot", slot, 0, 3)]
    if is_timing(row) or is_padding(row):
        raise ValueError("Select a live display descriptor")
    tag = row[3]
    required = (edid.base.edid_revision == 3 and tag in (0xFC, 0xFD)) or (tag == 0xFD and edid.base.raw[24] & 1)
    if required and len(matching_slots(slots, tag, multiple=True)) == 1:
        raise ValueError("This EDID revision or feature requires the selected descriptor")
    slots[slot] = DUMMY
    return write_slots(edid, slots)


def set_display_range_limits(
    edid: EdidData,
    *,
    min_v_rate_hz: int | None = None,
    max_v_rate_hz: int | None = None,
    min_h_rate_khz: int | None = None,
    max_h_rate_khz: int | None = None,
    max_pixel_clock_mhz: float | None = None,
    create: bool = False,
    timing_support: int | None = None,
    formula_data: bytes | None = None,
) -> EdidData:
    """Use absolute rates and the actual pixel clock, including any CVT correction."""
    slots = base_slots(edid.base.raw)
    matches = matching_slots(slots, 0xFD)
    if not boolean("create", create) and not matches:
        raise ValueError("No display range limits descriptor found")
    row, enable = _range_descriptor(
        edid.base.edid_revision, slots[matches[0]] if matches else None,
        min_v_rate_hz, max_v_rate_hz, min_h_rate_khz, max_h_rate_khz, max_pixel_clock_mhz,
        timing_support=timing_support, formula_data=formula_data,
    )
    result = replace_descriptors(edid, 0xFD, [row])
    return _enable_frequency_flag(result) if enable else result


def _enable_frequency_flag(edid: EdidData) -> EdidData:
    base = bytearray(edid.base.raw)
    base[24] |= 1
    return _commit(edid, base)


def _range_descriptor(
    revision: int, previous: bytes | None,
    min_v_rate_hz: int | None, max_v_rate_hz: int | None, min_h_rate_khz: int | None, max_h_rate_khz: int | None,
    max_pixel_clock_mhz: float | None, *, timing_support: int | None = None, formula_data: bytes | None = None,
) -> tuple[bytes, bool]:
    modern = revision == 4
    if previous is not None:
        desc = bytearray(previous)
        old = parse_range_limits(previous, revision)
    else:
        desc = bytearray(b"\0\0\0\xfd" + bytes(6) + bytes([int(modern)]) + b"\n" + b" " * 6)
        old = None
    support = desc[10] if timing_support is None else integer("timing_support", timing_support, 0, 4)
    allowed_support = (0, 1, 2, 4) if modern else (0, 2)
    if support not in allowed_support:
        allowed_text = format_choices(f"{c} ({_TIMING_SUPPORT_NAMES[c]})" for c in allowed_support)
        raise ValueError(
            f"Unsupported timing_support mode {support} for EDID 1.{revision} (allowed: {allowed_text})"
        )
    changed = support != desc[10]
    if formula_data is not None:
        if not isinstance(formula_data, bytes) or len(formula_data) != 7 or support not in (2, 4):
            raise ValueError(
                "Formula data must be seven bytes (7 bytes) for timing support 2 (secondary GTF) or 4 (CVT)"
            )
        issue = next(range_formula_issues(support, formula_data), None)
        if issue:
            raise ValueError(issue)
        if support == 4 and formula_data[1] & 0xFC:
            raise ValueError("Use max_pixel_clock_mhz to specify CVT clock precision instead of formula byte 1")
        desc[11:] = formula_data
    elif changed:
        if support in (2, 4):
            example = "secondary GTF (starts with 00)" if support == 2 else "CVT (starts with 11)"
            raise ValueError(
                f"Supply formula_data (7 bytes) when changing to {_TIMING_SUPPORT_NAMES[support]} "
                f"(for example, {example})"
            )
        desc[11:] = b"\n" + b" " * 6
    desc[10] = support

    def rate(name: str, supplied: int | None, pos: int) -> int:
        if supplied is None and old is not None:
            return int(getattr(old, name))
        value = integer(name, supplied, 1, 510 if modern else 255)
        desc[4] = _apply_bit(desc[4], 1 << (pos - 5), value > 255)
        desc[pos] = value - 255 if value > 255 else value
        return value

    vmin = rate("min_v_rate_hz", min_v_rate_hz, 5)
    vmax = rate("max_v_rate_hz", max_v_rate_hz, 6)
    hmin = rate("min_h_rate_khz", min_h_rate_khz, 7)
    hmax = rate("max_h_rate_khz", max_h_rate_khz, 8)
    if vmin > vmax:
        raise ValueError(
            f"Minimum vertical rate (min_v_rate_hz={vmin} Hz) must be <= "
            f"maximum vertical rate (max_v_rate_hz={vmax} Hz)"
        )
    if hmin > hmax:
        raise ValueError(
            f"Minimum horizontal rate (min_h_rate_khz={hmin} kHz) must be <= "
            f"maximum horizontal rate (max_h_rate_khz={hmax} kHz)"
        )
    if max_pixel_clock_mhz is None and old is None:
        raise ValueError("max_pixel_clock_mhz is required for a new display range limits descriptor")
    clock = old.max_pixel_clock_mhz if old is not None and max_pixel_clock_mhz is None else max_pixel_clock_mhz
    if clock is not None and (max_pixel_clock_mhz is not None or changed or formula_data is not None):
        _number("max_pixel_clock_mhz", clock, 0.25 if support == 4 else 10, 2550)
        step = 0.25 if support == 4 else 10
        if clock % step:
            raise ValueError(
                f"max_pixel_clock_mhz ({clock:g} MHz) must be a multiple of {step} MHz "
                f"for {_TIMING_SUPPORT_NAMES[support]} mode"
            )
        desc[9] = math.ceil(clock / 10)
        if support == 4:
            desc[12] = (desc[12] & 3) | (int((desc[9] * 10 - clock) * 4) << 2)
    enable = (changed or old is None) and (support == 2 or modern and support in (0, 4))
    return bytes(desc), enable


_PROPERTY_TAGS = {"range": 0xFD, "name": 0xFC, "serial": 0xFF}


def set_property_inclusion(
    edid: EdidData, include: list[str], *, omit: list[str] | None = None,
    name: str | None = None, text_serial: str | None = None,
    limits: tuple[int, int, int, int, float] | None = None, range_template: bytes | None = None,
    cru_inclusion: bool = False,
) -> EdidData:
    """Choose range, name and serial after timings. A full block needs explicit omissions.

    Supply limits as minimum and maximum vertical Hz, minimum and maximum
    horizontal kHz, and the pixel clock in MHz. A missing range can reuse the
    validated formula of its previously excluded 18-byte descriptor.
    cru_inclusion encodes a fitted range from just the five limits, ties
    bit 0 to a fitted EDID 1.4 range and allows EDID 1.3 draft omissions.
    """
    boolean("cru_inclusion", cru_inclusion)
    for keys in (include, [] if omit is None else omit):
        if (not isinstance(keys, list) or any(not isinstance(k, str) or k not in _PROPERTY_TAGS for k in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("Choose each property at most once from range, name and serial")
    revision = edid.base.edid_revision
    slots = base_slots(edid.base.raw)
    values: dict[str, bytes] = {}
    for key, tag in _PROPERTY_TAGS.items():
        if matches := matching_slots(slots, tag):
            values[key] = slots[matches[0]]
            slots[matches[0]] = DUMMY
    if (revision >= 3 or edid.base.raw[24] & 2) and not any(map(is_timing, slots)):
        raise ValueError("Add a preferred detailed timing before arranging the properties")
    if name is not None:
        values["name"] = _text_descriptor(0xFC, "Monitor name", name, values.get("name"))
    if text_serial is not None:
        values["serial"] = _text_descriptor(0xFF, "Monitor serial", text_serial, values.get("serial"))

    want_range = "range" in include
    template: bytes | None = None
    if range_template is not None:
        if want_range:
            if (
                "range" in values
                or limits is None
                or not isinstance(range_template, bytes)
                or len(range_template) != 18
                or range_template[:4] != b"\0\0\0\xfd"
            ):
                raise ValueError("A range template requires a missing descriptor and five limits")
            # Reuse the formula only. Check the template before writing any values.
            if issue := next(_descriptor_issues(range_template, revision, edid.base.raw[24] | 1), None):
                raise ValueError(issue)
            template = range_template
        elif (
            "range" not in values
            and limits is not None
        ):
            if (
                not isinstance(range_template, bytes)
                or len(range_template) != 18
                or range_template[:4] != b"\0\0\0\xfd"
            ):
                raise ValueError("A range template requires a missing descriptor and five limits")
            if issue := next(_descriptor_issues(range_template, revision, edid.base.raw[24] | 1), None):
                raise ValueError(issue)
            template = range_template
    enable = False
    if limits is not None:
        if not isinstance(limits, tuple) or len(limits) != 5 or any(value is None for value in limits):
            raise ValueError("Provide five complete frequency limits")
        values["range"], enable = _range_descriptor(revision, values.get("range", template), *limits)
        if want_range and template is not None:
            enable = template[10] == 2 or revision == 4 and template[10] in (0, 4)

    available = [i for i, row in enumerate(slots) if is_padding(row)]
    priority = [key for key in _PROPERTY_TAGS if key in include]
    for key in priority:
        if key not in values:
            raise ValueError(f"Enter a value for {key} before including it")
    placed, missing = priority[:len(available)], priority[len(available):]
    if not cru_inclusion:
        if revision == 3 and "name" not in placed:
            raise ValueError("EDID 1.3 requires a monitor name")
        if (revision == 3 or edid.base.raw[24] & 1) and "range" not in placed:
            raise ValueError("This EDID revision or feature requires frequency limits")
    if (omit or []) != missing:
        raise ValueError("Review which properties cannot fit before applying these changes")
    if cru_inclusion and "range" in placed:
        # PropertiesClass::WriteRangeLimits writes only the five limits.
        # Keep hidden formulas intact and never round a CVT clock to fit.
        fitted = parse_range_limits(values["range"], revision)
        values["range"], _ = _range_descriptor(
            revision, None, fitted.min_v_rate_hz, fitted.max_v_rate_hz,
            fitted.min_h_rate_khz, fitted.max_h_rate_khz, fitted.max_pixel_clock_mhz,
        )
    for index, key in zip(available, placed, strict=False):
        slots[index] = values[key]
    result = _commit(edid, pack_cru_properties(edid.base.raw, slots, range_flag=cru_inclusion))
    if not cru_inclusion and enable and "range" in placed:
        return _enable_frequency_flag(result)
    return result


# EstablishedResolutionListClass in CRU 1.5.3 reads and writes three bytes.
_CRU_ESTABLISHED_MASK = bytes.fromhex("2f cf 00")
CRU_ESTABLISHED_TIMINGS = tuple(
    label for pos, bit, label in ESTABLISHED_TIMINGS if _CRU_ESTABLISHED_MASK[pos - 35] & (1 << bit)
)


def _cru_established(base: bytes | bytearray) -> bytes:
    return bytes(base[35 + i] & mask for i, mask in enumerate(_CRU_ESTABLISHED_MASK))


def _canonicalize_established_timing_label(label: str) -> str:
    if not isinstance(label, str):
        raise ValueError("Expected established timing labels")
    return "".join(label.split()).lower().removesuffix("hz")


def set_established_timings(edid: EdidData, timings: list[str], *, cru_mask: bool = False) -> EdidData:
    """Set the 17 EDID flags while retaining the seven manufacturer bits.

    With cru_mask, select only CRU's 11 presets and clear all other bits
    in the three established timing bytes, including manufacturer bits.
    """
    boolean("cru_mask", cru_mask)
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of established timing labels")
    wanted = {_canonicalize_established_timing_label(label) for label in timings}
    unknown = wanted.difference(label for _, _, label in ESTABLISHED_TIMINGS)
    if unknown:
        raise ValueError(
            f"Unknown established timing(s): {format_choices(repr(u) for u in sorted(unknown))}"
        )
    if cru_mask and not wanted.issubset(CRU_ESTABLISHED_TIMINGS):
        extras = sorted(wanted.difference(CRU_ESTABLISHED_TIMINGS))
        raise ValueError(
            f"Only the 11 CRU established resolutions are allowed when cru_mask is enabled "
            f"(not supported: {format_choices(extras)})"
        )
    base = bytearray(edid.base.raw)
    for pos, bit, label in ESTABLISHED_TIMINGS:
        base[pos] = _apply_bit(base[pos], 1 << bit, label in wanted)
    if cru_mask:
        base[35:38] = _cru_established(base)
    return _commit(edid, base)


def set_established_timings_iii(edid: EdidData, dmt_codes: list[int]) -> EdidData:
    """Set the 44 Established Timings III flags using VESA DMT identifiers."""
    if edid.base.edid_revision != 4:
        raise ValueError("Established Timings III requires EDID 1.4")
    if not isinstance(dmt_codes, (list, tuple)) or any(
        type(code) is not int or code not in ESTABLISHED_III for code in dmt_codes
    ):
        invalid = [c for c in dmt_codes if type(c) is not int or c not in ESTABLISHED_III] if isinstance(
            dmt_codes, (list, tuple),
        ) else [dmt_codes]
        raise ValueError(
            f"Invalid DMT codes for Established Timings III: {format_choices(invalid)}"
        )
    rows = base_slots(edid.base.raw)
    slots = matching_slots(rows, 0xF7)
    row = bytearray(rows[slots[0]] if slots else b"\0\0\0\xf7\0\x0a" + bytes(12))
    if row[5] != 10:
        raise ValueError("Unsupported Established Timings III descriptor revision")
    for bit, code in enumerate(ESTABLISHED_III):
        pos = 6 + bit // 8
        row[pos] = _apply_bit(row[pos], 128 >> (bit % 8), code in dmt_codes)
    return replace_descriptors(edid, 0xF7, [bytes(row)] if dmt_codes else [])


def _standard_pair(entry: tuple[int, str, int], revision: int) -> bytes:
    if not isinstance(entry, (list, tuple)) or len(entry) != 3:
        raise ValueError("A standard timing requires width, aspect ratio and refresh rate")
    width, aspect, refresh = entry
    integer("h_active", width, 256, 2288)
    if width % 8:
        raise ValueError("h_active must be 256-2288 in steps of 8")
    integer("refresh_rate", refresh, 60, 123)
    aspects = standard_aspects(revision)
    if aspect not in aspects:
        raise ValueError(
            f"aspect_ratio ({aspect!r}) must be one of {format_choices(aspects)} for EDID 1.{revision}"
        )
    code = aspects.index(aspect)
    pair = bytes([width // 8 - 31, code << 6 | (refresh - 60)])
    if pair == b"\1\1":
        raise ValueError("This standard timing encodes to the EDID unused-slot sentinel (0x0101)")
    return pair


def _standard_descriptors(pairs: list[bytes]) -> list[bytes]:
    return [
        b"\0\0\0\xfa\0" + b"".join(pairs[i:i + 6]).ljust(12, b"\1") + b"\n"
        for i in range(0, len(pairs), 6)
    ]


def _timing_list_offsets(edid: EdidData, tag: int | None = None) -> list[int]:
    """Find each occupied row. Do not let an unreadable entry disappear on a neighboring edit."""
    raw = edid.base.raw
    offsets: list[int] = []
    if tag is None:
        offsets.extend(range(38, 54, 2))
    else:
        slots = base_slots(raw)
        for i in matching_slots(slots, tag, multiple=True):
            start = 54 + 18 * i
            if tag == 0xFA:
                offsets.extend(range(start + 5, start + 17, 2))
            elif tag == 0xF8:
                if slots[i][5] != 1:
                    raise ValueError(f"Unsupported CVT descriptor revision in slot {i + 1}")
                offsets.extend(range(start + 6, start + 18, 3))
            elif tag == 0xF7 and slots[i][5] != 10:
                raise ValueError(f"Unsupported Established Timings III descriptor revision in slot {i + 1}")
    used = []
    for offset in offsets:
        try:
            if tag == 0xF8:
                present = parse_cvt_timing(raw[offset:offset + 3]) is not None
            else:
                present = parse_standard_timing(raw[offset:offset + 2], edid.base.edid_revision) is not None
        except ValueError as exc:
            label = DESCRIPTOR_TAG_NAMES.get(tag, f"descriptor 0x{tag:02X}") if tag is not None else ""
            where = f"descriptor slot {(offset - 54) // 18 + 1} ({label}), " if tag is not None else ""
            raise ValueError(f"Repair {where}byte {offset} before editing this list. {exc}") from exc
        if present:
            used.append(offset)
    return used


def _replace_timing_rows(edid: EdidData, offsets: list[int], rows: list[bytes]) -> EdidData:
    base = bytearray(edid.base.raw)
    for offset, row in zip(offsets, rows, strict=True):
        base[offset:offset + len(row)] = row
    return _commit(edid, base)


def _combined_standard(edid: EdidData, pairs: list[bytes]) -> EdidData:
    """Edit the eight base slots and all six-entry 0xFA descriptors as one ordered list."""
    raw = edid.base.raw
    slots = base_slots(raw)
    existing = matching_slots(slots, 0xFA, multiple=True)
    occupied = _timing_list_offsets(edid) + _timing_list_offsets(edid, 0xFA)
    if len(pairs) == len(occupied):
        result = _replace_timing_rows(edid, occupied, pairs)
    else:
        base = bytearray(raw)
        # CRU fills the base first. Reuse existing descriptors before claiming space.
        records = _standard_descriptors(pairs[8:])
        preferred = edid.base.edid_revision >= 3 or raw[24] & 2
        free = [i for i, row in enumerate(slots) if is_padding(row) and (i or not preferred)]
        chosen = sorted((existing + free)[:len(records)])
        if len(chosen) != len(records):
            raise ValueError("No room for another standard timing descriptor without replacing other data")
        for i in existing[len(records):]:
            slots[i] = DUMMY
        for i, record in zip(chosen, records, strict=True):
            slots[i] = record[:17] + slots[i][17:] if i in existing else record
        base[38:54] = b"".join(pairs[:8]).ljust(16, b"\1")
        base[54:126] = b"".join(slots)
        result = _commit(edid, base)
    validate_vtb_links(result)
    return result


def set_standard_timings(
    edid: EdidData, timings: list[tuple[int, str, int]], *,
    target: str = "base", extension_index: int | None = None, allow_partial_base: bool = False,
) -> EdidData:
    """Edit standard timings. Use combined for one base and additional list.

    Set allow_partial_base for a VTB standard list in a CRU offline draft
    before all eight base slots have been filled.
    """
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of standard timings")
    if boolean("allow_partial_base", allow_partial_base) and (
        target != "vtb" or not timings or len(edid.base.standard_timings) == 8
    ):
        raise ValueError("allow_partial_base requires VTB standard timings and a free base slot")
    if target != "vtb" and extension_index is not None:
        raise ValueError("An extension_index requires target='vtb'")
    if target == "base" and len(timings) > 8:
        raise ValueError("At most 8 standard timings fit in the base list")
    revision = edid.base.edid_revision
    pairs = [_standard_pair(t, revision) for t in timings]
    if target == "vtb":
        index = vtb_index(edid, extension_index)
        result = write_vtb(edid, index, 2, pairs)
        if pairs:
            validate_vtb_links(result, allow_partial_base=allow_partial_base)
        return result
    if target in ("additional", "combined"):
        if revision < 2:
            raise ValueError("Additional standard timing descriptors require EDID 1.2 or later")
        if target == "combined":
            return _combined_standard(edid, pairs)
        used = _timing_list_offsets(edid, 0xFA)
        if pairs and len(pairs) == len(used):
            return _replace_timing_rows(edid, used, pairs)
        return replace_descriptors(edid, 0xFA, _standard_descriptors(pairs), multiple=True)
    if target != "base":
        raise ValueError("Expected 'base', 'additional', 'combined' or 'vtb' for standard timings")
    vtbs = [f"extension {e.index} ({e.raw[4]} timing(s))" for e in edid.extensions if e.tag == 0x10 and e.raw[4]]
    if len(pairs) < 8 and vtbs:
        raise ValueError(
            f"Remove VTB standard timings in {format_choices(vtbs)} before reducing the base standard timing "
            f"count below 8 (requested {len(pairs)})"
        )
    used = _timing_list_offsets(edid)
    if len(pairs) == len(used):
        return _replace_timing_rows(edid, used, pairs)
    base = bytearray(edid.base.raw)
    base[38:54] = b"".join(pairs).ljust(16, b"\1")
    return _commit(edid, base)


def _cvt_code(
    entry: tuple[int, str, int, list[int], bool], vtb: bool, inherited: Counter[bytes] | None = None,
) -> bytes:
    if not isinstance(entry, (list, tuple)) or len(entry) != 5:
        raise ValueError("CVT requires height, aspect, preferred rate, supported rates and 60 Hz RB support")
    height, aspect, preferred, rates, reduced = entry
    integer("v_active", height, 2, 8192)
    if height % 2 or aspect not in CVT_ASPECTS:
        raise ValueError("CVT requires an even height and a supported aspect ratio")
    if type(preferred) is not int or preferred not in CVT_RATES:
        raise ValueError("CVT preferred rate must be 50, 60, 75 or 85 Hz")
    if not isinstance(rates, (tuple, list)) or any(type(r) is not int or r not in CVT_RATES for r in rates):
        raise ValueError("CVT supported rates must use 50, 60, 75 or 85 Hz")
    boolean("reduced_blanking", reduced)
    size = height // 2 - 1
    mask = sum(16 >> i for i, r in enumerate(CVT_RATES) if r in rates) | int(reduced)
    row = bytes([size & 255, (size >> 8) << 4 | CVT_ASPECTS.index(aspect) << 2, CVT_RATES.index(preferred) << 5 | mask])
    if preferred not in rates and not (preferred == 60 and reduced):
        # A VTB can contain the printed DMT fallback codes. Preserve an
        # existing triple through moves and edits to other rows only.
        if not vtb or not inherited or not inherited[row]:
            raise ValueError("The preferred CVT rate must be supported")
        inherited[row] -= 1
    parsed = parse_cvt_timing(row, vtb=vtb)
    if parsed is None or not parsed.h_active or (not vtb and not row[0]):
        raise ValueError("Reserved CVT size code")
    return row


def set_cvt_timings(
    edid: EdidData, timings: list[tuple[int, str, int, list[int], bool]], *,
    target: str = "base", extension_index: int | None = None,
) -> EdidData:
    """Set CVT code priority. Each row gives lines, aspect, preferred Hz, standard rates and RB60."""
    if not isinstance(timings, (list, tuple)):
        raise ValueError("Expected a list of CVT codes")
    if target == "vtb":
        index = vtb_index(edid, extension_index)
        inherited = Counter(vtb_sections(edid.extension(index).raw)[1])
        return write_vtb(edid, index, 1, [_cvt_code(row, True, inherited) for row in timings])
    codes = [_cvt_code(row, False) for row in timings]
    if target != "base" or extension_index is not None:
        raise ValueError("Expected a base or VTB timing list")
    if edid.base.edid_revision != 4:
        raise ValueError("CVT code descriptors require EDID 1.4")
    used = _timing_list_offsets(edid, 0xF8)
    if codes and len(codes) == len(used):
        return _replace_timing_rows(edid, used, codes)
    rows = [b"\0\0\0\xf8\0\1" + b"".join(codes[i:i + 4]).ljust(12, b"\0") for i in range(0, len(codes), 4)]
    return replace_descriptors(edid, 0xF8, rows, multiple=True)


def _xy_code(value: float) -> int:
    """Nearest ten-bit fractional coordinate, clipping 1.0 to the last representable step."""
    return min(1023, round(_number("Chromaticity value", value, 0.0, 1.0) * 1024))


def set_chromaticity(
    edid: EdidData, *,
    red_x: float | None = None, red_y: float | None = None,
    green_x: float | None = None, green_y: float | None = None,
    blue_x: float | None = None, blue_y: float | None = None,
    white_x: float | None = None, white_y: float | None = None,
) -> EdidData:
    """Quantize xy coordinates to the nearest 10-bit value, with 1.0 at the upper endpoint."""
    base = bytearray(edid.base.raw)
    for i, value in enumerate((red_x, red_y, green_x, green_y, blue_x, blue_y, white_x, white_y)):
        if value is not None:
            code = _xy_code(value)
            shift = 6 - 2 * (i % 4)
            pos = 25 + i // 4
            base[pos] = (base[pos] & ~(3 << shift)) | ((code & 3) << shift)
            base[27 + i] = code >> 2
    if base[25:35] != edid.base.raw[25:35] and base[25:35] != SRGB_CHROMATICITY:
        base[24] &= ~4
    return _commit(edid, base)


def set_base_features(
    edid: EdidData, *,
    screen_width_cm: int | None = None, screen_height_cm: int | None = None,
    aspect_ratio: float | None = None, gamma: float | None = None, gamma_unspecified: bool = False,
    dpms_standby: bool | None = None, dpms_suspend: bool | None = None,
    dpms_active_off: bool | None = None, digital_bit_depth: int | None = None,
    digital_interface: int | None = None, dfp_compatible: bool | None = None,
    analog_level: int | None = None, blank_to_black_setup: bool | None = None,
    separate_sync: bool | None = None, composite_sync: bool | None = None,
    sync_on_green: bool | None = None, serration: bool | None = None,
    color_type: int | None = None, srgb_default: bool | None = None,
    preferred_timing_native: bool | None = None, continuous_frequency: bool | None = None,
    default_gtf: bool | None = None, manufacture_week: int | None = None,
    manufacture_year: int | None = None, model_year: int | None = None,
    apply_srgb_defaults: bool = False, adjust_range_support: bool = False,
) -> EdidData:
    """Edit the input type already present. Depth, interface, signal level and color use EDID codes."""
    boolean("apply_srgb_defaults", apply_srgb_defaults)
    boolean("adjust_range_support", adjust_range_support)
    base = bytearray(edid.base.raw)
    modern = base[18:20] == b"\x01\x04"
    if model_year is not None:
        if not modern or manufacture_week is not None or manufacture_year is not None:
            raise ValueError("A model year requires EDID 1.4 and excludes a manufacture date")
        base[16:18] = bytes([255, integer("model_year", model_year, 2006, 2245) - 1990])
    if manufacture_week is not None:
        if modern and base[16] == 255 and manufacture_year is None:
            raise ValueError("Supply the manufacture year when replacing a model year")
        base[16] = integer("manufacture_week", manufacture_week, 0, 54 if modern else 53)
    if manufacture_year is not None:
        if base[16] == 255:
            base[16] = 0
        base[17] = integer("manufacture_year", manufacture_year, 2006 if modern else 1990, 2245) - 1990

    if not base[20] & 128 and any(v is not None for v in (digital_bit_depth, digital_interface, dfp_compatible)):
        raise ValueError("A digital video input is required, this EDID has an analog input")
    analog_flags = (serration, sync_on_green, composite_sync, separate_sync, blank_to_black_setup)
    if analog_level is not None or any(flag is not None for flag in analog_flags):
        if base[20] & 128:
            raise ValueError("Analog signal level, setup and sync require an analog video input")
        if analog_level is not None:
            base[20] = (base[20] & 31) | integer("analog_level", analog_level, 0, 3) << 5
        for bit, enabled in enumerate(analog_flags):
            base[20] = _apply_bit(base[20], 1 << bit, enabled)
        # A1 Table 3.9 bit 0 declares a requirement. A2 Table 3.11 note 2
        # requires serration support for either form of composite sync.
        if modern and (base[20] ^ edid.base.raw[20]) & 7 and base[20] & 6 and not base[20] & 1:
            raise ValueError("EDID 1.4 composite sync and sync on green require serration support")
    if digital_bit_depth is not None or digital_interface is not None:
        if not modern:
            raise ValueError("digital_bit_depth and digital_interface require EDID 1.4")
        if digital_bit_depth is not None:
            base[20] = (base[20] & 0x8F) | integer("digital_bit_depth", digital_bit_depth, 0, 6) << 4
        if digital_interface is not None:
            base[20] = (base[20] & 0xF0) | integer("digital_interface", digital_interface, 0, 5)
    if dfp_compatible is not None:
        if base[18:20] != b"\x01\x03":
            raise ValueError("DFP compatibility requires EDID 1.3")
        base[20] = _apply_bit(base[20], 1, dfp_compatible)

    if aspect_ratio is not None:
        if not modern or screen_width_cm is not None or screen_height_cm is not None:
            raise ValueError("An aspect-only specification requires EDID 1.4 and excludes physical size")
        aspect = _number("aspect_ratio", aspect_ratio, 100 / 354, 3.54)
        # E-EDID Table 3.12 stores the long-to-short ratio in hundredths.
        value = round(100 * max(aspect, 1 / aspect)) - 99
        base[21:23] = bytes([value, 0] if aspect >= 1 else [0, value])
    else:
        # In Table 3.12 the nonzero partner of a zero byte encodes an
        # aspect ratio. It must never be reused as a length in centimetres.
        if modern and bool(base[21]) != bool(base[22]) and (screen_width_cm is None) != (screen_height_cm is None):
            raise ValueError("Set both physical dimensions when replacing an aspect ratio")
        if screen_width_cm is not None:
            base[21] = integer("screen_width_cm", screen_width_cm, 0, 255)
        if screen_height_cm is not None:
            base[22] = integer("screen_height_cm", screen_height_cm, 0, 255)
        resizing = screen_width_cm is not None or screen_height_cm is not None
        if modern and resizing and bool(base[21]) != bool(base[22]):
            raise ValueError("Set both physical dimensions or use aspect_ratio for an aspect-only display")
    if boolean("gamma_unspecified", gamma_unspecified):
        if gamma is not None:
            raise ValueError("gamma and gamma_unspecified cannot be set together")
        if base[19] < 3 and base[23] != 255:
            raise ValueError("The editor only supports clearing gamma on EDID 1.3 or 1.4")
        base[23] = 255
    elif gamma is not None:
        value100 = Decimal(str(_number("gamma", gamma, 1.0, 3.54))) * 100
        if value100 != int(value100):
            raise ValueError("gamma must be in steps of 0.01")
        base[23] = int(value100) - 100

    base[24] = _apply_bit(base[24], 128, dpms_standby)
    base[24] = _apply_bit(base[24], 64, dpms_suspend)
    base[24] = _apply_bit(base[24], 32, dpms_active_off)
    if color_type is not None:
        base[24] = (base[24] & ~24) | integer("color_type", color_type, 0, 3) << 3
    if srgb_default is True and apply_srgb_defaults:
        base[25:35] = SRGB_CHROMATICITY
        base[23] = 120
    if srgb_default is True and base[25:35] != SRGB_CHROMATICITY:
        raise ValueError(
            f"sRGB requires the standard sRGB primaries and white point ({_srgb_coords_text()}). "
            "Pass apply_srgb_defaults=True to set them along with gamma 2.2."
        )
    # A2 Table 3.14 note 3 specifies the coordinates. Gamma 2.2 is an
    # editor convention. A1 §6.1 even illustrates an sRGB display at 2.50.
    inherited_srgb = bool(base[24] & 4) and base[23] == edid.base.raw[23]
    if srgb_default is True and base[23] != 120 and not inherited_srgb:
        current_gamma = "unspecified" if base[23] == 255 else f"{(100 + base[23]) / 100:.2f}"
        raise ValueError(
            f"The editor uses gamma 2.2 for new EDID sRGB declarations (current gamma is {current_gamma}). "
            "Pass apply_srgb_defaults=True to set sRGB primaries and gamma 2.2."
        )
    if base[23] != edid.base.raw[23] and base[23] != 120:
        base[24] &= ~4
    base[24] = _apply_bit(base[24], 4, srgb_default)
    if not modern and (preferred_timing_native is not None or continuous_frequency is not None):
        raise ValueError("Native preferred and continuous frequency flags require EDID 1.4")
    if default_gtf is not None and modern:
        raise ValueError("Use the EDID 1.4 timing support and continuous frequency fields")
    if continuous_frequency is not None:
        limits = edid.base.display_range_limits
        if continuous_frequency and limits is None:
            raise ValueError(
                "Continuous frequency requires a display range limits descriptor "
                "(Display Range Limits in base slots 1–4). "
                "Add one first with set_display_range_limits(..., create=True)."
            )
        if not continuous_frequency and limits is not None and limits.timing_support != 1:
            if adjust_range_support:
                slots = base_slots(bytes(base))
                matches = matching_slots(slots, 0xFD)
                updated_row, _ = _range_descriptor(
                    edid.base.edid_revision, slots[matches[0]], None, None, None, None, None, timing_support=1,
                )
                slots[matches[0]] = updated_row
                base[54:126] = b"".join(slots)
            else:
                mode_name = _TIMING_SUPPORT_NAMES.get(limits.timing_support, f"mode {limits.timing_support}")
                raise ValueError(
                    f"Choose range limits only (timing support 1) before clearing continuous frequency "
                    f"(currently {limits.timing_support}, {mode_name}). "
                    "Pass adjust_range_support=True to switch to range limits only automatically."
                )
    base[24] = _apply_bit(base[24], 2, preferred_timing_native)
    base[24] = _apply_bit(base[24], 1, continuous_frequency if modern else default_gtf)
    return _commit(edid, base)
