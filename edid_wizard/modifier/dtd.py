"""Lossless detailed timing edits for E-EDID, CTA-861 and VTB-EXT.

The public low-level fields use the counts stored on the wire. Use the preset
operation for full-frame geometry. E-EDID A2 Tables 3.20–3.22 and 3.38 define
the descriptor encoding. CTA-861-G Table 52 and §7.5.12 define the global
native prefix and short video references to base and CTA detailed timings.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict

from ..layout import (
    checksum_block,
    cta_descriptors,
    cta_records,
    cta_start,
    pack_cta,
    vtb_sections,
)
from ..parser.base import _parse_detailed_timing
from ..parser.models import CtaBlock, DetailedTiming, VtbBlock
from ..timing import calculate_timing
from ._common import EdidData, find_cta_block_index, format_choices, rebind, replace_extension
from ._cta_records import rewrite_collections
from ._cta_video import _reference
from ._descriptors import (
    DUMMY,
    base_slots,
    boolean,
    integer,
    is_padding,
    is_timing,
    vtb_index,
    write_slots,
    write_vtb,
)


def _check_12bit(name: str, val: int) -> None:
    integer(name, val, 0, 4095)


def _check_10bit(name: str, val: int) -> None:
    integer(name, val, 0, 1023)


def _check_6bit(name: str, val: int) -> None:
    integer(name, val, 0, 63)


def _encode_dtd(
    *,
    pixel_clock_khz: int,
    h_active: int, h_blanking: int, h_front_porch: int, h_sync_width: int,
    v_active: int, v_blanking: int, v_front_porch: int, v_sync_width: int,
    h_sync_positive: bool | None, v_sync_positive: bool | None, interlaced: bool,
    h_image_size_mm: int = 0, v_image_size_mm: int = 0, h_border: int = 0, v_border: int = 0,
    sync_type: int = 3, stereo_mode: int = 0, serrated: bool | None = None, sync_on_green: bool | None = None,
) -> bytes:
    """Pack the wire fields. Public writes also validate geometry in _validated()."""
    if type(pixel_clock_khz) is not int or pixel_clock_khz <= 0 or pixel_clock_khz % 10:
        raise ValueError("pixel_clock_khz must be a positive multiple of 10")
    if pixel_clock_khz > 655350:
        raise ValueError(f"Pixel clock {pixel_clock_khz} kHz exceeds maximum (655350 kHz)")
    _check_12bit("h_active", h_active)
    _check_12bit("h_blanking", h_blanking)
    _check_12bit("v_active", v_active)
    _check_12bit("v_blanking", v_blanking)
    _check_10bit("h_front_porch", h_front_porch)
    _check_10bit("h_sync_width", h_sync_width)
    _check_6bit("v_front_porch", v_front_porch)
    _check_6bit("v_sync_width", v_sync_width)
    _check_12bit("h_image_size_mm", h_image_size_mm)
    _check_12bit("v_image_size_mm", v_image_size_mm)
    integer("h_border", h_border, 0, 255)
    integer("v_border", v_border, 0, 255)
    integer("stereo_mode", stereo_mode, 0, 7)
    integer("sync_type", sync_type, 0, 3)
    flags = (int(boolean("interlaced", interlaced)) << 7) | (sync_type << 3)
    flags |= ((stereo_mode & 6) << 4) | (stereo_mode & 1)
    if sync_type >= 2:
        if sync_on_green is not None:
            raise ValueError("Sync on green applies only to analog sync")
        flags |= int(boolean("h_sync_positive", h_sync_positive)) << 1
    else:
        if h_sync_positive is not None:
            raise ValueError("Horizontal polarity applies only to digital sync")
        flags |= int(not boolean("sync_on_green", sync_on_green)) << 1
    if sync_type == 3:
        if serrated is not None:
            raise ValueError("Serrations apply only to composite sync")
        flags |= int(boolean("v_sync_positive", v_sync_positive)) << 2
    else:
        if v_sync_positive is not None:
            raise ValueError("Vertical polarity requires digital separate sync")
        flags |= int(boolean("serrated", serrated)) << 2

    def pair(a: int, b: int) -> bytes:
        return bytes([a & 255, b & 255, ((a >> 8) << 4) | (b >> 8)])

    pulse = bytes([
        h_front_porch & 255, h_sync_width & 255, ((v_front_porch & 15) << 4) | (v_sync_width & 15),
        (h_front_porch >> 8) << 6 | (h_sync_width >> 8) << 4 | (v_front_porch >> 4) << 2 | v_sync_width >> 4,
    ])
    return (
        (pixel_clock_khz // 10).to_bytes(2, "little") + pair(h_active, h_blanking) + pair(v_active, v_blanking)
        + pulse + pair(h_image_size_mm, v_image_size_mm) + bytes([h_border, v_border, flags])
    )


def _validated(t: DetailedTiming) -> bytes:
    raw = _encode_dtd(**asdict(t))
    if min(t.h_active, t.v_active, t.h_sync_width, t.v_sync_width) <= 0:
        raise ValueError("Active dimensions and sync widths must be positive")
    if t.h_front_porch + t.h_sync_width > t.h_blanking:
        raise ValueError(
            f"Horizontal front porch ({t.h_front_porch}) + sync width ({t.h_sync_width}) = "
            f"{t.h_front_porch + t.h_sync_width} exceeds horizontal blanking ({t.h_blanking})"
        )
    if t.v_front_porch + t.v_sync_width > t.v_blanking:
        raise ValueError(
            f"Vertical front porch ({t.v_front_porch}) + sync width ({t.v_sync_width}) = "
            f"{t.v_front_porch + t.v_sync_width} exceeds vertical blanking ({t.v_blanking})"
        )
    if bool(t.h_image_size_mm) != bool(t.v_image_size_mm):
        raise ValueError("Set both image dimensions, or use zero for both to clear them")
    return raw


_DESC_START = 54
_DESC_SIZE = 18


def _base_descriptor_offset(index: int) -> int:
    return _DESC_START + _DESC_SIZE * index


def _count_base_dtds(base_raw: bytes) -> int:
    return sum(map(is_timing, base_slots(base_raw)))


def _find_empty_base_slot(base_raw: bytes) -> int | None:
    return next((i for i, row in enumerate(base_slots(base_raw)) if is_padding(row)), None)


def _location(edid: EdidData, target: str, extension_index: int | None) -> int:
    if target == "base":
        if extension_index is not None and (type(extension_index) is not int or extension_index != 0):
            raise ValueError("A base timing cannot select an extension")
        return 0
    if target == "vtb":
        return vtb_index(edid, extension_index)
    if target != "cta":
        raise ValueError(f"Invalid target {target!r}, expected 'base', 'cta' or 'vtb'")
    if extension_index is None:
        extension_index = find_cta_block_index(edid)
    if extension_index is None:
        raise ValueError("No CTA-861 block found in EDID")
    ext = edid.extension(extension_index)
    if ext.tag != 2 or ext.error:
        raise ValueError(f"Extension {extension_index} is not a readable CTA-861 block")
    return extension_index


def _descriptors(edid: EdidData, block: int) -> list[bytes]:
    if block == 0:
        return base_slots(edid.base.raw)
    ext = edid.extension(block)
    if ext.tag == 2:
        return list(cta_descriptors(ext.raw))
    return list(vtb_sections(ext.raw)[0])


def _timings(edid: EdidData, block: int) -> list[bytes]:
    return [r for r in _descriptors(edid, block) if is_timing(r)]


def _position(index: int, count: int, *, insert: bool = False) -> int:
    if type(index) is not int or not 0 <= index < count + int(insert):
        raise ValueError(f"DTD index {index} out of range ({count} timings)")
    return index


def _write_list(edid: EdidData, block: int, timings: list[bytes], *, fixed: bool = False) -> EdidData:
    """Reorder timings without re-encoding any unrelated display descriptor."""
    rows = _descriptors(edid, block)
    if fixed:
        values = iter(timings)
        rows = [next(values) if is_timing(row) else row for row in rows]
    elif block == 0:
        if not timings and (edid.base.edid_revision >= 3 or edid.base.raw[24] & 2):
            raise ValueError(
                "The first base descriptor must contain a preferred timing. "
                "Replace this timing instead of removing it, or promote another timing to slot 1 first."
            )
        # Retain display descriptors in their existing slots unless insertion
        # needs one of those slots to keep all detailed timings at the front.
        metadata = [(i, r) for i, r in enumerate(rows) if not is_timing(r) and not is_padding(r)]
        if len(timings) + len(metadata) > 4:
            raise ValueError(
                "No empty descriptor slot available in the base block "
                "(all 4 slots are occupied; remove a descriptor or add this timing in a CTA or DisplayID extension)"
            )
        rows = timings + [DUMMY] * (4 - len(timings))
        pos = len(timings)
        for n, (i, row) in enumerate(metadata):
            pos = max(pos, min(i, 4 - len(metadata) + n))
            rows[pos] = row
            pos += 1
    else:
        rows = timings + [r for r in rows if not is_timing(r)]
    if block == 0:
        return write_slots(edid, rows)
    ext = edid.extension(block)
    if ext.tag == 0x10:
        return write_vtb(edid, block, 0, rows)
    raw = ext.raw
    if raw[1] == 3:
        records = [r.wire for r in cta_records(raw)]
        used = sum(map(len, records))
        needed = used + 18 * len(rows)
        if needed > 123:
            raise ValueError(
                f"No room for another DTD in CTA block (extension {block}): "
                f"need {needed} bytes, limit 123 bytes ({needed - 123} bytes over). "
                "Remove a record or move this timing to another extension or DisplayID."
            )
        updated = pack_cta(raw, records, rows)
    elif raw[1] in (1, 2):
        pos = cta_start(raw)
        if pos + len(rows) * 18 > 127:
            raise ValueError(
                f"No room for another DTD in CTA block (extension {block}): "
                f"need {len(rows) * 18} bytes, only {max(0, 127 - pos)} bytes free. "
                "Remove a timing or move it to another extension."
            )
        updated = checksum_block((raw[:2] + bytes([pos]) + raw[3:pos] + b"".join(rows)).ljust(128, b"\0"))
    else:
        raise ValueError(f"Unsupported CTA revision {raw[1]}")
    return replace_extension(edid, block, updated)


def _order(edid: EdidData) -> dict[int, list[int | None]]:
    """Index only the DTDs counted by CTA, in physical EDID order."""
    order: dict[int, list[int | None]] = {}
    count = 0
    for block in [0, *(e.index for e in edid.extensions if e.tag == 2 and not e.error)]:
        size = len(_timings(edid, block))
        order[block] = list(range(count, count + size))
        count += size
    return order


def remap_dtd_references(
    edid: EdidData, order: Sequence[int | None], *, blocks: frozenset[int] | None = None,
    restore_native: bool = False, preserve: bool = False,
) -> EdidData:
    """Repair CTA positional references after editing a timing or extension list.

    The document already contains the new rows. Each position in order names
    its old zero-based ordinal, or None for a new row or duplicate. VTB-EXT
    does not participate in this index. An explicit move changes priority.
    A carrier conversion instead preserves every reference and native assignment.
    """
    mapping = {old: new for new, old in enumerate(order) if old is not None}
    if len(mapping) != sum(old is not None for old in order):
        raise ValueError("Each surviving detailed timing must have one distinct old position")
    def translate(value: int) -> int | None:
        if 129 <= value <= 144:
            new = mapping.get(value - 129)
            if new is None:
                if preserve:
                    raise ValueError("Cannot convert a referenced detailed timing to VTB")
                return None
            if new >= 16:
                raise ValueError("CTA cannot reference a detailed timing past position 16")
            return new + 129
        return value

    result = rewrite_collections(edid, lambda row: _reference(row, translate), blocks=blocks)
    if blocks is not None and not restore_native:
        # Only a whole CTA reset restores the shared header while restricting
        # the saved document's ordinal translation to a subset of records.
        return result
    # CTA byte 3 applies globally. replace_extension propagates a changed
    # native prefix to every revision 2+ CTA section without touching data.
    for e in result.extensions:
        if e.tag != 2 or e.raw[1] < 2 or e.error:
            continue
        native = e.raw[3] & 15
        retained = sum(old < native for old in mapping)
        for i, old in enumerate(order):
            if i >= retained:
                break
            if old is None:
                retained += 1
        if retained > 15:
            raise ValueError("The native CTA prefix cannot exceed 15 detailed timings")
        if retained != native:
            if preserve:
                raise ValueError("Conversion would change which detailed timings are native")
            flags = (e.raw[3] & 0xF0) | retained
            updated = checksum_block(e.raw[:3] + bytes([flags]) + e.raw[4:])
            return replace_extension(result, e.index, updated)
    return result


def _remap(edid: EdidData, order: dict[int, list[int | None]]) -> EdidData:
    return remap_dtd_references(edid, [i for positions in order.values() for i in positions])


def _image_size(edid: EdidData, width: int, height: int) -> tuple[int, int]:
    """Use a matching image size, or fit the picture within the known screen."""
    preferred = edid.base.detailed_timings
    lists = [preferred]
    lists.extend(
        ext.decoded.detailed_timings for ext in edid.extensions
        if not ext.error and isinstance(ext.decoded, (CtaBlock, VtbBlock))
    )
    matches = {
        (t.h_image_size_mm, t.v_image_size_mm)
        for timings in lists for t in timings
        if t.h_image_size_mm and t.v_image_size_mm and (width, height) == (t.h_active, t.frame_v_active)
    }
    if matches:
        # A single sample grid can describe pictures with different aspect ratios.
        return next(iter(matches)) if len(matches) == 1 else (0, 0)
    features = edid.base.features
    if preferred and preferred[0].h_image_size_mm > 16 and preferred[0].v_image_size_mm > 9:
        w, h = preferred[0].h_image_size_mm, preferred[0].v_image_size_mm
    elif features and features.screen_width_cm and features.screen_height_cm:
        w, h = 10 * features.screen_width_cm, 10 * features.screen_height_cm
    else:
        return 0, 0
    if width * h >= height * w:
        return w, max(1, (w * height + width // 2) // width)
    return max(1, (h * width + height // 2) // height), h


def set_detailed_timing(
    edid: EdidData, index: int, *, target: str = "base", extension_index: int | None = None,
    pixel_clock_khz: int | None = None,
    h_active: int | None = None, h_blanking: int | None = None,
    h_front_porch: int | None = None, h_sync_width: int | None = None,
    v_active: int | None = None, v_blanking: int | None = None,
    v_front_porch: int | None = None, v_sync_width: int | None = None,
    h_sync_positive: bool | None = None, v_sync_positive: bool | None = None, interlaced: bool | None = None,
    h_image_size_mm: int | None = None, v_image_size_mm: int | None = None,
    h_border: int | None = None, v_border: int | None = None,
    sync_type: int | None = None, stereo_mode: int | None = None,
    serrated: bool | None = None, sync_on_green: bool | None = None,
) -> EdidData:
    """Replace selected fields, preserving omitted settings, borders and signaling."""
    block = _location(edid, target, extension_index)
    rows = _timings(edid, block)
    _position(index, len(rows))
    previous = _parse_detailed_timing(rows[index])
    values = asdict(previous)
    if sync_type is not None and sync_type != previous.sync_type:
        # A polarity bit is not a serration or sync-on-green declaration.
        if sync_type < 2:
            values["h_sync_positive"] = None
        else:
            values["sync_on_green"] = None
        if sync_type == 3:
            values["serrated"] = None
        else:
            values["v_sync_positive"] = None
    changes = {
        "pixel_clock_khz": pixel_clock_khz, "h_active": h_active, "h_blanking": h_blanking,
        "h_front_porch": h_front_porch, "h_sync_width": h_sync_width,
        "v_active": v_active, "v_blanking": v_blanking, "v_front_porch": v_front_porch,
        "v_sync_width": v_sync_width, "h_sync_positive": h_sync_positive, "v_sync_positive": v_sync_positive,
        "interlaced": interlaced, "h_image_size_mm": h_image_size_mm, "v_image_size_mm": v_image_size_mm,
        "h_border": h_border, "v_border": v_border, "stereo_mode": stereo_mode, "sync_type": sync_type,
        "serrated": serrated, "sync_on_green": sync_on_green,
    }
    values.update({key: value for key, value in changes.items() if value is not None})
    encoded = _validated(DetailedTiming(**values))
    if rows[index] == encoded:
        return edid
    rows[index] = encoded
    return _write_list(edid, block, rows, fixed=True)


def add_detailed_timing(
    edid: EdidData, *, pixel_clock_khz: int,
    h_active: int, h_blanking: int, h_front_porch: int, h_sync_width: int,
    v_active: int, v_blanking: int, v_front_porch: int, v_sync_width: int,
    h_sync_positive: bool | None, v_sync_positive: bool | None, interlaced: bool,
    h_image_size_mm: int | None = None, v_image_size_mm: int | None = None,
    h_border: int = 0, v_border: int = 0, sync_type: int = 3, stereo_mode: int = 0,
    serrated: bool | None = None, sync_on_green: bool | None = None,
    target: str = "base", extension_index: int | None = None, position: int | None = None,
) -> EdidData:
    """Insert before a zero-based timing position, defaulting to the end of the list."""
    block = _location(edid, target, extension_index)
    rows = _timings(edid, block)
    at = len(rows) if position is None else _position(position, len(rows), insert=True)
    if h_image_size_mm is None and v_image_size_mm is None:
        integer("h_active", h_active, 1, 4095)
        integer("v_active", v_active, 1, 4095)
        h_image_size_mm, v_image_size_mm = _image_size(edid, h_active, v_active * (2 if interlaced else 1))
    if h_image_size_mm is None or v_image_size_mm is None:
        raise ValueError("Supply both image dimensions or leave both unspecified")
    t = DetailedTiming(
        pixel_clock_khz, h_active, h_blanking, v_active, v_blanking, h_front_porch, h_sync_width,
        v_front_porch, v_sync_width, h_image_size_mm, v_image_size_mm, h_sync_positive, v_sync_positive,
        interlaced, h_border, v_border, sync_type, stereo_mode, serrated, sync_on_green,
    )
    rows.insert(at, _validated(t))
    result = _write_list(edid, block, rows)
    if target == "vtb":
        return result
    order = _order(edid)
    order[block].insert(at, None)
    return _remap(result, order)


def remove_detailed_timing(
    edid: EdidData, index: int, *, target: str = "base", extension_index: int | None = None,
) -> EdidData:
    """Delete one timing and update the preferred/native and CTA references."""
    if target == "displayid":
        from .displayid import remove_displayid_timing

        if extension_index is not None:
            if edid.extension(extension_index).tag != 0x70:
                raise ValueError("Select a DisplayID extension to remove its timing")
            return rebind(edid, remove_displayid_timing(edid.with_extension(extension_index), index))
        return remove_displayid_timing(edid, index)
    block = _location(edid, target, extension_index)
    rows = _timings(edid, block)
    del rows[_position(index, len(rows))]
    result = _write_list(edid, block, rows)
    if target == "vtb":
        return result
    order = _order(edid)
    del order[block][index]
    return _remap(result, order)


def move_detailed_timing(
    edid: EdidData, index: int, destination: int, *, target: str = "base",
    extension_index: int | None = None, copy: bool = False,
    destination_target: str | None = None, destination_extension_index: int | None = None,
) -> EdidData:
    """Move or duplicate a DTD. Destination is its final zero-based position."""
    boolean("copy", copy)
    source = _location(edid, target, extension_index)
    if destination_extension_index is None and destination_target in (None, target):
        dest = source
    else:
        dest_target = target if destination_target is None else destination_target
        if dest_target == "cta" and destination_extension_index is None:
            # A previous operation may have selected a different CTA than
            # the parser would choose after saving and reopening this file.
            matches = [e.index for e in edid.extensions if e.tag == 2]
            if len(matches) > 1:
                raise ValueError(
                    f"Choose destination_extension_index from the physical CTA blocks: {format_choices(matches)}"
                )
            if matches:
                destination_extension_index = matches[0]
        dest = _location(edid, dest_target, destination_extension_index)
    rows = _timings(edid, source)
    row = rows[_position(index, len(rows))]
    if source == dest and not copy and type(destination) is int and index == destination:
        return edid
    timing = _parse_detailed_timing(row)
    _validated(timing)
    if (source == 0) != (dest == 0):
        # Compare the same wire bytes under both conventions before changing either list.
        base_timing = _parse_detailed_timing(row, base=edid.base.raw)
        if (base_timing.h_total, base_timing.frame_v_total) != (timing.h_total, timing.frame_v_total):
            raise ValueError(
                "Cannot move or copy this bordered timing between the EDID 1.4 base and an extension. "
                "The totals and refresh rate would change."
            )
    positions = _order(edid)
    previous = None
    if not copy:
        del rows[index]
        if source in positions:
            previous = positions[source].pop(index)
    receiving = rows if source == dest else _timings(edid, dest)
    _position(destination, len(receiving), insert=True)
    receiving.insert(destination, row)
    if dest in positions:
        positions[dest].insert(destination, previous)
    result = _write_list(edid, source, rows) if source != dest and not copy else edid
    result = _write_list(result, dest, receiving)
    if source not in positions and dest not in positions:
        return result
    return _remap(result, positions)


def add_resolution_preset(
    edid: EdidData, width: int, height: int, refresh_hz: float | None = None,
    *, method: str = "cvt-rb2", target: str = "base", interlaced: bool = False,
    extension_index: int | None = None, position: int | None = None,
    video_optimized: bool = False, manual: Mapping[str, object] | None = None,
    polarity: tuple[bool, bool] | None = None,
    h_image_size_mm: int | None = None, v_image_size_mm: int | None = None,
) -> EdidData:
    """Generate a timing from full-frame dimensions and field refresh in Hz."""
    params = calculate_timing(
        width, height, refresh_hz, method=method, interlaced=interlaced, manual=manual,
        dtd=True, video_optimized=video_optimized, polarity=polarity,
    )
    return add_detailed_timing(
        edid, **params.as_dtd(), target=target, extension_index=extension_index, position=position,
        h_image_size_mm=h_image_size_mm, v_image_size_mm=v_image_size_mm,
    )
