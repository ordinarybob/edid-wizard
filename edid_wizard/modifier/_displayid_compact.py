"""DisplayID 1.x compact detailed timings and local descriptor ordering."""

from __future__ import annotations

from decimal import Decimal

from ..parser.displayid import displayid_record_label
from ..parser.models import EdidData
from ._common import format_choices
from ._displayid_section import _flag, _integer, _reject, _required, _scaled, _Section


def _code(name: str, value: int, bits: int, unit: int = 1) -> int:
    limit = (1 << bits) * unit
    _integer(name, value, unit, limit)
    if value % unit:
        raise ValueError(f"{name}={value} must be a multiple of {unit} (valid range: {unit}–{limit})")
    return value // unit - 1


def _nearest_type6_sizes(size_mm: int) -> tuple[int, int]:
    low = 1
    high = 65536
    for multiplier in range(1, 17):
        max_size = 4096 * multiplier
        below = max(multiplier, min(max_size, (size_mm // multiplier) * multiplier))
        above = min(max_size, max(multiplier, ((size_mm + multiplier - 1) // multiplier) * multiplier))
        if below <= size_mm and below > low:
            low = below
        if above >= size_mm and above < high:
            high = above
    return low, high


def _type6_image(data: bytearray, image_size_mm: int | None, aspect_ratio: float | None) -> None:
    if image_size_mm is None and aspect_ratio is None:
        return
    if image_size_mm is not None:
        _integer("image_size_mm", image_size_mm, 0, 65536)
        if image_size_mm == 0:
            if aspect_ratio is not None:
                raise ValueError("Cannot set the aspect ratio while clearing image size (image_size_mm=0)")
            data[2] &= ~64
            del data[14:]
            return
    if len(data) == 14:
        _required(image_size_mm=image_size_mm, aspect_ratio=aspect_ratio)
        data[2] |= 64
        data.extend(bytes(3))
    if aspect_ratio is not None:
        encoded = _scaled("aspect_ratio", aspect_ratio, 256, 3, 765)
        if encoded % 3:
            step = Decimal(3) / Decimal(256)
            nearest = max(1, min(255, round(Decimal(str(aspect_ratio)) / step))) * step
            raise ValueError(
                f"Type VI image aspect ratio ({aspect_ratio}) must use steps of 3/256 "
                f"(about 0.01171875; nearest valid value: {float(nearest):.6g})"
            )
        data[14] = encoded // 3
    if image_size_mm is not None:
        previous = (1 + (data[16] >> 4)) * (1 + data[15] + ((data[16] & 15) << 8))
        if image_size_mm == previous:
            return
        for multiplier in range(1, 17):
            unit, remainder = divmod(image_size_mm, multiplier)
            if remainder == 0 and unit <= 4096:
                word = ((multiplier - 1) << 12) | (unit - 1)
                data[15:17] = word.to_bytes(2, "little")
                return
        low, high = _nearest_type6_sizes(image_size_mm)
        raise ValueError(
            f"Type VI image size {image_size_mm} mm cannot be encoded using a 12-bit value (1–4096) "
            f"and multiplier (1–16); nearest representable sizes are {low} mm and {high} mm"
        )


def set_displayid_compact_timing(
    edid: EdidData, timing_type: int, index: int, *, pixel_clock_khz: int | None = None,
    h_active: int | None = None, h_blank: int | None = None, h_front_porch: int | None = None,
    h_sync_width: int | None = None, h_sync_positive: bool | None = None,
    v_active: int | None = None, v_blank: int | None = None, v_front_porch: int | None = None,
    v_sync_width: int | None = None, v_sync_positive: bool | None = None,
    interlaced: bool | None = None, preferred: bool | None = None, stereo: int | None = None,
    image_size_mm: int | None = None, aspect_ratio: float | None = None,
    record_index: int | None = None, create: bool = False,
) -> EdidData:
    """Change or insert one Type II or VI timing. Type VI image size is the vertical size in mm."""
    if type(timing_type) is not int or timing_type not in (2, 6):
        raise ValueError("Compact timing_type must be 2 or 6")
    section = _Section(edid)
    short = timing_type == 2
    row, items = section.descriptors(4 if short else 0x13, record_index, index, create)
    if create:
        _required(pixel_clock_khz=pixel_clock_khz, h_active=h_active, h_blank=h_blank, h_front_porch=h_front_porch,
                  h_sync_width=h_sync_width, v_active=v_active, v_blank=v_blank, v_front_porch=v_front_porch,
                  v_sync_width=v_sync_width)
    data = bytearray(items[index] or bytes(11 if short else 14))
    if short:
        _reject("Type II", image_size_mm=image_size_mm, aspect_ratio=aspect_ratio)
        if pixel_clock_khz is not None:
            data[:3] = _code("pixel_clock_khz", pixel_clock_khz, 24, 10).to_bytes(3, "little")
        if h_active is not None:
            ha = _code("h_active", h_active, 9, 8)
            data[4], data[5] = ha & 255, (data[5] & 254) | (ha >> 8)
        if h_blank is not None:
            data[5] = (data[5] & 1) | (_code("h_blank", h_blank, 7, 8) << 1)
        if h_front_porch is not None:
            data[6] = (data[6] & 15) | (_code("h_front_porch", h_front_porch, 4, 8) << 4)
        if h_sync_width is not None:
            data[6] = (data[6] & 240) | _code("h_sync_width", h_sync_width, 4, 8)
        if v_active is not None:
            va = _code("v_active", v_active, 12)
            data[7], data[8] = va & 255, (data[8] & 240) | (va >> 8)
        if v_blank is not None:
            data[9] = _code("v_blank", v_blank, 8)
        if v_front_porch is not None:
            data[10] = (data[10] & 15) | (_code("v_front_porch", v_front_porch, 4) << 4)
        if v_sync_width is not None:
            data[10] = (data[10] & 240) | _code("v_sync_width", v_sync_width, 4)
        _flag(data, 3, h_sync_positive, 8, "h_sync_positive")
        _flag(data, 3, v_sync_positive, 4, "v_sync_positive")
        _flag(data, 3, preferred, 128, "preferred")
        _flag(data, 3, interlaced, 16, "interlaced")
    else:
        if pixel_clock_khz is not None:
            value = _code("pixel_clock_khz", pixel_clock_khz, 22) | ((data[2] & 192) << 16)
            data[:3] = value.to_bytes(3, "little")
        for pos, name, active in ((3, "h_active", h_active), (5, "v_active", v_active)):
            if active is not None:
                dimension = _code(name, active, 14) | ((data[pos + 1] & 192) << 8)
                data[pos:pos + 2] = dimension.to_bytes(2, "little")
        if h_blank is not None:
            hb = _code("h_blank", h_blank, 12)
            data[7], data[9] = hb & 255, (data[9] & 240) | (hb >> 8)
        if h_front_porch is not None:
            fp = _code("h_front_porch", h_front_porch, 12)
            data[8], data[9] = fp & 255, (data[9] & 15) | ((fp >> 8) << 4)
        if h_sync_width is not None:
            data[10] = _code("h_sync_width", h_sync_width, 8)
        if v_blank is not None:
            data[11] = _code("v_blank", v_blank, 8)
        if v_front_porch is not None:
            data[12] = _code("v_front_porch", v_front_porch, 8)
        if v_sync_width is not None:
            data[13] = (data[13] & 240) | _code("v_sync_width", v_sync_width, 4)
        _flag(data, 4, h_sync_positive, 128, "h_sync_positive")
        _flag(data, 6, v_sync_positive, 128, "v_sync_positive")
        _flag(data, 2, preferred, 128, "preferred")
        _flag(data, 13, interlaced, 128, "interlaced")
        _type6_image(data, image_size_mm, aspect_ratio)
    pos = 3 if short else 13
    if stereo is not None:
        data[pos] = (data[pos] & ~0x60) | (_integer("stereo", stereo, 0, 2) << 5)
    if data[pos] & 0x60 == 0x60:
        raise ValueError("Reserved DisplayID stereo code 3 (allowed: 0 none, 1 field-sequential, 2 3D supported)")
    if interlaced is not None or v_active is not None:
        # Both formats store the full-frame line count minus one.
        interlace_bit = 16 if short else 128
        active_low = data[7 if short else 5]
        if data[pos] & interlace_bit and not active_low & 1:
            raise ValueError(f"Interlaced vertical active lines must be even (got odd value {v_active})")
    items[index] = bytes(data)
    return section.write_descriptors(row, items)


_DESCRIPTOR_TAGS = (4, 5, 0x11, 0x13, 0x24, 0x2A, 0x2B)


def _items(edid: EdidData, record_index: int, index: int) -> tuple[_Section, list[bytes]]:
    section = _Section(edid)
    _integer("record_index", record_index, 0, len(section.records) - 1)
    tag = section.records[record_index].tag
    if tag not in _DESCRIPTOR_TAGS:
        allowed = format_choices(displayid_record_label(t) for t in _DESCRIPTOR_TAGS)
        raise ValueError(
            f"Record {record_index} ({displayid_record_label(tag)}) is not a compact timing, "
            f"timing formula, or Adaptive-Sync record (allowed: {allowed})"
        )
    _, items = section.descriptors(tag, record_index, index, False)
    return section, items


def remove_displayid_descriptor(edid: EdidData, record_index: int, index: int) -> EdidData:
    """Remove one local descriptor. Removing the last also removes the empty record."""
    section, items = _items(edid, record_index, index)
    del items[index]
    return section.write_descriptors(record_index, items)


def move_displayid_descriptor(edid: EdidData, record_index: int, index: int, to_index: int) -> EdidData:
    """Move one compact, formula or Adaptive-Sync descriptor within its physical record."""
    section, items = _items(edid, record_index, index)
    _integer("to_index", to_index, 0, len(items) - 1)
    items.insert(to_index, items.pop(index))
    return section.write_descriptors(record_index, items)
