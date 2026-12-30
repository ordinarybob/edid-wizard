"""Relink positional CTA references after a physical block or record edit.

Tags, payloads and extension contents can repeat. A surviving position is
tracked by its previous location. Insertions and copies have no prior position.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field

from ..layout import Record, cta_collection, cta_records, displayid_records
from ..parser import OUI_HDMI, EdidData, Extension
from ..parser.cta import _parse_3d_from_hdmi_vsdb
from ..signals import video_code
from ._common import format_choices, format_vic
from ._cta_video import _remap_references, _type8_code, _vtdb_targets, check_video_links

# List resets know the original block. Explicit edits can also identify
# the original top-level record and an optional nested CTA row.
_Location = int | tuple[int, int, int]
_Slot = tuple[_Location, int | bytes]


def _rows(ext: Extension) -> Iterator[tuple[int, int, Record]]:
    if ext.error:
        return
    if ext.tag == 2:
        for i, record in enumerate(cta_records(ext.raw)):
            yield i, 0, record
    elif ext.tag == 0x70:
        for i, record in enumerate(displayid_records(ext.raw)):
            if record.tag == 0x81:
                for j, child in enumerate(cta_collection(record.payload, 0, len(record.payload))):
                    yield i, j, child


@dataclass
class _Slots:
    video: list[_Slot] = field(default_factory=list)
    timings: list[_Slot] = field(default_factory=list)
    codes: set[int] = field(default_factory=set)
    first_type8: bytes | None = None
    first_format: bytes | None = None
    first_owners: dict[int, _Location] = field(default_factory=dict)
    first_links: set[int] = field(default_factory=set)

    # Compare declarations before remapping. Raw incoming collections own
    # their new links, even if they reuse exactly the same bitmap bytes.
    maps: Counter[bytes | None] = field(default_factory=Counter)
    stereo: Counter[bytes | None] = field(default_factory=Counter)

    def add(self, key: _Location, row: Record, *, supplied: bool = False) -> None:
        p = row.payload
        if row.tag == 3 and p.startswith(OUI_HDMI) and len(p) >= 8 and p[7] & 0x20:
            self.stereo[None if supplied else p] += 1
        elif row.tag == 2:
            # Within one top-level record, match a video code by occurrence.
            # A native-bit edit or reordering nested rows must not drop the
            # 4:2:0 or 3D capability associated with the same picture.
            for value in p:
                code = video_code(value)
                self.video.append((key, code))
                self.codes.add(code)
        elif row.tag == 6 and self.first_format is None:
            self.first_format = p
            self.first_owners[161] = key
        elif row.tag == 7:
            if p[0] in (8, 13):
                for ref in p[1:2] if p[0] == 8 else p[1:]:
                    if ref == 254:
                        self.first_links.add(254)
                    elif 161 <= ref <= 175:
                        self.first_links.add(161)
            elif p[0] == 15:
                self.maps[None if supplied else p] += 1
            elif p[0] == 14:
                self.codes.update(video_code(v) for v in p[1:])
            elif p[0] in (0x22, 0x2A):
                self.timings.extend((key, target) for target in _vtdb_targets(row))
            elif p[0] == 0x23 and self.first_type8 is None:
                self.first_type8 = p
                self.first_owners[254] = key


def _locations(
    document: EdidData, origins: Sequence[int | None] | None = None,
    edited: int | None = None, record_order: Sequence[int | None] | None = None,
    collection_index: int | None = None, *, restored: bool = False,
    supplied: tuple[int, int] | None = None, blocks: frozenset[int] | None = None,
) -> _Slots:
    result = _Slots()
    for n, ext in enumerate(e for e in document.extensions if e.tag != 0xF0):
        previous = origins[n] if origins is not None else ext.index
        for i, j, row in _rows(ext):
            if restored:
                # A saved list has no history of individual row edits.
                # Each reset pass owns only the selected block or its siblings.
                result.add(ext.index, row, supplied=blocks is not None and ext.index not in blocks)
                continue
            parent: int | None = i
            # Only a child-level edit has explicit origins for nested rows.
            # Whole-collection replacements can regroup their descriptors.
            child: int | None = j if collection_index is not None else 0
            if ext.index == edited and record_order is not None:
                if collection_index is None:
                    parent = record_order[i]
                elif i == collection_index:
                    child = record_order[j]
            # Negative keys are local to the result. They cannot claim an old slot.
            key = (previous if previous is not None else -ext.index,
                   parent if parent is not None else -i - 1, child if child is not None else -j - 1)
            result.add(key, row, supplied=supplied == (ext.index, i))
    return result


@dataclass
class ResetOrigin:
    """Only the nominated block and the base have known positions after a move."""

    saved: int
    current: int
    video: set[int] = field(default_factory=set)
    timings: set[int] = field(default_factory=set)
    detailed: set[int] = field(default_factory=set)

    @classmethod
    def capture(cls, source: EdidData, saved: int, current: int, *, whole: bool) -> ResetOrigin:
        ext = source.extension(saved)
        result = cls(saved, current)
        if whole and ext.tag == 2:
            result.detailed.update(range(ext.raw[3] & 15))
        for _, _, row in _rows(ext):
            p = row.payload
            if row.tag == 7 and p[0] == 15:
                if len(p) == 1:
                    result.video.update(range(len(_locations(source, restored=True).video)))
                else:
                    mask = int.from_bytes(p[1:], "little")
                    result.video.update(i for i in range(mask.bit_length()) if mask & (1 << i))
            elif row.tag == 7 and p[0] in (8, 13):
                for ref in p[1:2] if p[0] == 8 else p[1:]:
                    if 129 <= ref <= 144:
                        result.detailed.add(ref - 129)
                    elif 145 <= ref <= 160:
                        result.timings.add(ref - 145)
            elif row.tag == 3 and p.startswith(OUI_HDMI):
                issues: list[str] = []
                for mode in _parse_3d_from_hdmi_vsdb(p, issues):
                    if mode.vic_index == -1:
                        result.video.update(range(16))
                    else:
                        result.video.add(mode.vic_index)
                if issues:
                    raise ValueError(
                        f"Cannot reset ambiguous HDMI 3D references in extension {saved}: {format_choices(issues)}"
                    )
        return result


def restored_positions(
    old: Sequence[_Slot], new: Sequence[_Slot], *, same_blocks: bool = False,
    origin: ResetOrigin | None = None, references: set[int] | None = None,
) -> list[int | None]:
    """Match each occurrence locally before considering any cross-block moves."""
    if origin is not None:
        # A sibling occupying the old physical slot must not steal its duplicate.
        # Negative keys cannot match any saved physical block.
        new = [(origin.saved if key == origin.current else 0 if key == 0 else -1, value) for key, value in new]
    available: dict[_Slot, deque[int]] = defaultdict(deque)
    for index, slot in enumerate(new):
        available[slot].append(index)
    positions = [available[slot].popleft() if available[slot] else None for slot in old]
    if same_blocks or None not in positions:
        return positions

    # A reference restored from a saved document can follow a mode that
    # moved to another block, without stealing a sibling's identical mode.
    claimed = set(positions)
    remaining: dict[int | bytes, deque[int]] = defaultdict(deque)
    for index, (_, target) in enumerate(new):
        if index not in claimed:
            remaining[target].append(index)
    if references:
        missing = Counter(target for i, (_, target) in enumerate(old) if positions[i] is None)
        for i in references:
            if i < len(old) and positions[i] is None:
                target = old[i][1]
                if remaining[target] and (missing[target] > 1 or len(remaining[target]) > 1):
                    target_text = format_vic(target) if isinstance(target, int) else f"{len(target)}-byte timing"
                    raise ValueError(
                        f"Ambiguous duplicate reference for {target_text} (position {i + 1}) after a move. "
                        "Reset all extensions instead."
                    )
    for index, (_, target) in enumerate(old):
        if positions[index] is None and remaining[target]:
            positions[index] = remaining[target].popleft()
    return positions


def relink(
    before: EdidData, after: EdidData, *, origins: Sequence[int | None] | None = None,
    edited: int | None = None, record_order: Sequence[int | None] | None = None,
    collection_index: int | None = None, blocks: frozenset[int] | None = None, restored: bool = False,
    supplied: tuple[int, int] | None = None, origin: ResetOrigin | None = None,
) -> EdidData:
    """Keep maps, 3D attributes and preference references on their old sources."""
    old = _locations(before, collection_index=collection_index, restored=restored)
    new = _locations(
        after, origins, edited, record_order, collection_index, restored=restored, supplied=supplied, blocks=blocks,
    )
    # Type VIII and video format references can only designate the first
    # record. A move, swap or insertion must retain its original owner even
    # for byte-identical copies. Explicit removal can still retire links.
    if origins is not None and old.first_links and len(origins) >= sum(e.tag != 0xF0 for e in before.extensions):
        for key in old.first_links:
            label = (
                "Type VIII DMT timing reference (254)" if key == 254
                else "Video Format descriptor reference (161)" if key == 161
                else f"reference {key}"
            )
            if key not in old.first_owners or key not in new.first_owners:
                owner = old.first_owners.get(key)
                where = (
                    f" (previously in extension {owner[0]}, record {owner[1]})"
                    if isinstance(owner, tuple) and owner[0] > 0 else ""
                )
                raise ValueError(
                    f"Resolve missing video preferences and native timing references for {label}{where} "
                    "before reordering"
                )
            if old.first_owners[key] != new.first_owners[key]:
                prev = old.first_owners[key]
                curr = new.first_owners[key]
                detail = (
                    f" ({label}: extension {prev[0]} record {prev[1]} would move to "
                    f"extension {curr[0]} record {curr[1]})"
                    if isinstance(prev, tuple) and isinstance(curr, tuple) and prev[0] > 0 and curr[0] > 0
                    else f" ({label})"
                )
                raise ValueError(
                    f"Reordering would redirect a video preference or native timing{detail}. Edit that link first."
                )
    same_blocks = not restored or edited is not None
    video = timings = None
    if old.video != new.video or old.codes != new.codes or (origin and origin.video):
        video = restored_positions(
            old.video, new.video, same_blocks=same_blocks, origin=origin, references=origin.video if origin else None,
        )
    first_dmt = _type8_code(old.first_type8)
    drop_type8 = first_dmt is not None and first_dmt != _type8_code(new.first_type8)
    if old.timings != new.timings or drop_type8 or (origin and origin.timings):
        timings = restored_positions(
            old.timings, new.timings, same_blocks=same_blocks, origin=origin,
            references=origin.timings if origin else None,
        )
    first_format = None
    drop_vfd = False
    if old.first_format is not None and old.first_format != new.first_format:
        from ..video_formats import decode_video_formats

        first_format = new.first_format
        original = decode_video_formats(old.first_format).descriptors[0]
        current = decode_video_formats(first_format).descriptors[0] if first_format else None
        drop_vfd = current is None or original.rid != current.rid
    # Rewrite siblings together. Removing an empty collection in a separate
    # pass would shift the physical index of the incoming collection.
    result = _remap_references(
        after, video=video, removed_vics=sorted(old.codes - new.codes), timings=timings, drop_type8=drop_type8,
        first_format=first_format, prior_format=old.first_format, drop_vfd=drop_vfd,
        blocks=blocks, supplied=supplied,
    )
    if video is not None:
        maps = bool(old.maps) and old.maps == new.maps
        stereo = bool(old.stereo) and old.stereo == new.stereo
        if maps or stereo:
            removed = {vic for (_, vic), slot in zip(old.video, video, strict=True)
                       if slot is None and isinstance(vic, int)}
            check_video_links(before, result, removed=removed, maps=maps, stereo=stereo)
    return result
