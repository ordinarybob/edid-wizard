"""CTA audio lists. The contents of each three-byte descriptor depend on the codec."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import replace

from ..layout import collections, cta_collection, cta_records, displayid_records
from ..parser._common import (
    AUDIO_CODEC_FLAGS,
    AUDIO_EXTENSION_NAMES,
    AUDIO_FORMAT_NAMES,
    BIT_DEPTHS,
    SAMPLE_RATES_KHZ,
    SPEAKER_IDS,
    SPEAKER_LAYOUT_LABELS,
    SPEAKER_LAYOUTS,
)
from ..parser._cta_audio import (
    Hdmi3dFormat,
    audio_extension_issue,
    hdmi_audio_issue,
    parse_audio_data_block,
    parse_hdmi_audio,
    parse_room_configuration,
    parse_speaker_locations,
    speaker_location_descriptors,
    speaker_location_issues,
)
from ..parser.models import EdidData, ShortAudioDescriptor
from ._common import format_choices
from ._cta_records import (
    find_record,
    insert_item,
    item_at,
    list_items,
    move_item,
    replace_item,
    write_record,
)
from ._descriptors import boolean, integer

_SINGLE_SPEAKERS = frozenset({"lfe", "fc", "bc", "tpc", "tpfc", "lfe2", "tpbc", "btfc"})


def _sad_codec_name(sad: ShortAudioDescriptor) -> str:
    if sad.format_code == 15:
        ext = sad.format_code_extension
        return AUDIO_EXTENSION_NAMES.get(ext, f"extension {ext}") if ext is not None else "Extension"
    return AUDIO_FORMAT_NAMES.get(sad.format_code, f"format {sad.format_code}")


def _sad_label(sad: ShortAudioDescriptor, slot: int) -> str:
    return f"CTA audio slot {slot} ({_sad_codec_name(sad)})"


def _extension_choices() -> str:
    return format_choices(f"{code} ({name})" for code, name in AUDIO_EXTENSION_NAMES.items())


def _layout_channel_count(layout: str) -> int:
    return sum(1 if name in _SINGLE_SPEAKERS else 2 for name in SPEAKER_LAYOUTS[layout])


def _layouts_for_channels(channels: int) -> tuple[str, ...]:
    return tuple(name for name in SPEAKER_LAYOUTS if _layout_channel_count(name) == channels)


def _speaker_allocation_records(edid: EdidData) -> list[tuple[int, int | None, int, bytes]]:
    found: list[tuple[int, int | None, int, bytes]] = []
    for ext in edid.extensions:
        if ext.tag == 2:
            for rec_idx, r in enumerate(cta_records(ext.raw)):
                if r.tag == 4:
                    found.append((ext.index, None, rec_idx, r.payload))
        elif ext.tag == 0x70:
            for col_idx, child in enumerate(displayid_records(ext.raw)):
                if child.tag != 0x81:
                    continue
                for rec_idx, r in enumerate(cta_collection(child.payload, 0, len(child.payload))):
                    if r.tag == 4:
                        found.append((ext.index, col_idx, rec_idx, r.payload))
    return found


def _format_speaker_id(speaker_id: int) -> str:
    name = SPEAKER_IDS.get(speaker_id)
    return f"speaker ID {speaker_id} ({name})" if name else f"speaker ID {speaker_id} (reserved)"


def _reserved_byte_detail(original: bytes, visible: bytes) -> str:
    parts = []
    for offset, (raw_byte, clean_byte) in enumerate(zip(original, visible, strict=True)):
        mask = raw_byte ^ clean_byte
        if mask:
            parts.append(f"byte offset {offset}, mask 0x{mask:02X}, value 0x{raw_byte:02X}")
    return "; ".join(parts) if parts else "reserved bits differ"


def _has_speaker_positions(payload: bytes) -> bool:
    if len(payload) != 3:
        raise ValueError("Speaker Allocation requires three bytes")
    return bool(int.from_bytes(payload, "little") & 0x7FFFF)


def validate_audio_links(edid: EdidData, *, draft: bool = False) -> None:
    """Check audio dependencies across an entire document after the full edit plan."""
    multichannel = False
    speakers = False
    rooms = []
    locations = []
    for group in collections(edid):
        for r in group:
            p = r.payload
            if r.tag == 1:
                if not p:
                    raise ValueError("Empty Audio Data Block")
                for slot, sad in enumerate(parse_audio_data_block(p), 1):
                    code, ext = sad.format_code, sad.format_code_extension
                    if code == 0 or (code == 15 and ext not in AUDIO_EXTENSION_NAMES):
                        continue  # Unknown layouts are compared byte-for-byte at delivery.
                    pcm = code == 1 or ext == 13
                    # Use decoded masks. LPCM 3D also stores channel bits in the rate byte.
                    if not draft and not sad.sample_rates_khz:
                        raise ValueError(f"{_sad_label(sad, slot)} needs at least one sample rate")
                    if not draft and pcm and not sad.bit_depths:
                        raise ValueError(f"{_sad_label(sad, slot)} needs at least one bit depth (16, 20, or 24)")
                    if pcm and sad.max_channels is not None and sad.max_channels > 2:
                        multichannel = True
            elif r.tag == 4:
                speakers |= _has_speaker_positions(p)
            elif r.tag == 7 and p[0] == 18:
                for stream in parse_hdmi_audio(p[1:]).descriptors:
                    if not stream.sample_rates_khz:
                        raise ValueError("An HDMI audio descriptor needs at least one sample rate")
                    if stream.format_code == 1 and not stream.bit_depths:
                        raise ValueError("An HDMI LPCM descriptor needs at least one bit depth")
            elif r.tag == 7 and p[0] == 19:
                rooms.append(parse_room_configuration(p[1:]))
            elif r.tag == 7 and p[0] == 20:
                if len(p) < 3:
                    raise ValueError("Empty Speaker Location Data Block")
                locations.extend(parse_speaker_locations(p[1:]))
    if multichannel and not speakers:
        raise ValueError("Multichannel LPCM requires a Speaker Allocation Data Block")
    if len(rooms) > 1 or (locations and not rooms):
        raise ValueError("A single room configuration is required for the speaker locations")
    if rooms:
        room = rooms[0]
        if room.has_locations != bool(locations):
            raise ValueError(
                "Speaker locations must agree with has_locations (SLD, Speaker Location Data flag) "
                "in Room Configuration"
            )
        if room.display_position is not None and not room.has_locations:
            raise ValueError("A room display position requires speaker locations")
        if locations:
            active = [s.channel for s in locations if s.active]
            if len(set(active)) != len(active) or len(active) != room.speaker_count:
                raise ValueError("Active speaker channels must be unique and match the room speaker count")
            if any(s.position for s in locations) and not room.maximum_dm:
                raise ValueError("Speaker coordinates require three room maxima")


def _rates(sample_rates_khz: list[float]) -> int:
    if not isinstance(sample_rates_khz, (list, tuple)) or not sample_rates_khz:
        raise ValueError("Supply at least one audio sample rate in kHz")
    mask = 0
    for rate in sample_rates_khz:
        if type(rate) not in (float, int) or rate not in SAMPLE_RATES_KHZ:
            supported = format_choices(f"{r:g}" for r in SAMPLE_RATES_KHZ)
            raise ValueError(f"Unsupported sample rate {rate} kHz; choose from {supported} kHz")
        mask |= 1 << SAMPLE_RATES_KHZ.index(rate)
    return mask


def _sad(
    code: int, channels: int | None, rates: list[float], *,
    max_bitrate_kbps: int | None, bit_depths: list[int] | None, profile: int | None,
    format_code_extension: int | None, format_flags: int | None, level: int | None,
    codec_flags: dict[str, bool] | None, previous: ShortAudioDescriptor | None = None,
) -> bytes:
    """CTA-861-I Tables 68–79. Never interpret a codec-dependent byte as a bitrate."""
    if type(code) is not int or not 1 <= code <= 15:
        raise ValueError(f"format_code must be 1-15, got {code}")
    ext = format_code_extension
    if code == 15:
        if type(ext) is not int or ext not in AUDIO_EXTENSION_NAMES:
            raise ValueError(
                f"format_code_extension must be a defined CTA extension: {_extension_choices()} (got {ext})"
            )
    elif ext is not None:
        codec = AUDIO_FORMAT_NAMES.get(code, f"format {code}")
        raise ValueError(f"format_code_extension applies only to format 15 (Extension), not {codec} (code {code})")
    if codec_flags is not None:
        if profile is not None or format_flags is not None:
            raise ValueError("Use codec_flags (codec flags) separately from profile and format-specific flags")
        options = AUDIO_CODEC_FLAGS.get(ext or 0)
        if not options or not isinstance(codec_flags, dict) or not codec_flags:
            raise ValueError("This format needs a valid selection of codec flags")
        format_flags = (previous.format_flags or 0) if previous is not None else 0
        for key, enabled in codec_flags.items():
            if key not in options:
                raise ValueError(f"Invalid codec flag {key!r}. Choose from {format_choices(options)}")
            mask = options[key]
            format_flags = format_flags | mask if boolean(key, enabled) else format_flags & ~mask
    first = code << 3
    mask = _rates(rates)
    if ext in (11, 12, 14):
        if channels is not None:
            ext_name = AUDIO_EXTENSION_NAMES[ext]
            raise ValueError(
                f"{ext_name} (extension {ext}) has no channel count; leave channels unset/blank (null in JSON)"
            )
        if ext == 11:
            lvl = 0 if level is None else level
            preserved = previous is not None and previous.level == lvl and type(lvl) is int and 0 <= lvl <= 7
            if not preserved:
                integer("level", lvl, 0, 5)
            first |= lvl
    else:
        limit = 32 if ext == 13 else 8
        if type(channels) is not int or not 1 <= channels <= limit:
            raise ValueError(f"channels must be 1-{limit}, got {channels}")
        count = channels - 1
        first |= count & 7
        if ext == 13:
            first |= (count & 8) << 4
            mask |= (count & 16) << 3
    if level is not None and ext != 11:
        raise ValueError("Level applies only to MPEG-H 3D Audio (extension 11, valid levels 0–5)")
    pcm = code == 1 or ext == 13
    if bit_depths is not None and not pcm:
        raise ValueError("Bit depths (bit_depths) apply only to LPCM and LPCM 3D Audio")
    if max_bitrate_kbps is not None and not 2 <= code <= 8:
        raise ValueError(
            "Maximum bitrate (max_bitrate_kbps) applies only to AC-3, MPEG-1, MP3, MPEG2, AAC LC, DTS, and ATRAC "
            "(formats 2–8); use codec-specific flags for other codecs"
        )
    if profile is not None and (code not in (14, 15) or pcm):
        raise ValueError("Use profile only for WMA Pro (format 14) and non-LPCM audio coding extensions")
    if format_flags is not None and (code not in (9, 10, 11, 12, 13, 15) or pcm):
        raise ValueError(
            "Codec-specific flags (format_flags) apply only to One Bit Audio, Enhanced AC-3, DTS-HD, "
            "MAT (TrueHD), DST, and non-LPCM audio coding extensions"
        )
    if format_flags is not None and profile is not None:
        raise ValueError("Use either profile or codec-specific flags for this coding extension, not both")
    if profile is not None and (type(profile) is not int or not 0 <= profile <= 7):
        raise ValueError(f"profile must be 0-7, got {profile}")
    info = (ext or 0) << 3
    if pcm:
        if bit_depths is not None:
            if not isinstance(bit_depths, (list, tuple)):
                raise ValueError("Expected a list of LPCM bit depths")
            for depth in bit_depths:
                if type(depth) is not int or depth not in BIT_DEPTHS:
                    raise ValueError(f"Invalid LPCM bit depth {depth}, use 16, 20 or 24")
                info |= 1 << BIT_DEPTHS.index(depth)
    elif 2 <= code <= 8:
        if max_bitrate_kbps is not None:
            if type(max_bitrate_kbps) is not int or not 0 <= max_bitrate_kbps <= 2040 or max_bitrate_kbps % 8:
                raise ValueError("max_bitrate_kbps must be a multiple of 8 between 0 and 2040")
            info = max_bitrate_kbps // 8
    elif code == 14:
        info = profile or 0
    else:
        flags = format_flags if format_flags is not None else profile
        if flags is not None:
            info |= integer("format_flags", flags, 0, 7 if ext else 255)

    # LPCM 3D uses both high bits for channels. AC-4 and Auro-Cx have no channel field.
    if previous is not None and ext != 13:
        first |= previous.raw[0] & (0x87 if ext in (12, 14) else 0x80)
        mask |= previous.raw[1] & 0x80
        if code in (1, 14):
            info |= previous.raw[2] & 0xF8
    data = bytes([first, mask, info])
    # Only an exact replay can retain an unsupported coding-extension value.
    if previous is not None and data == previous.raw:
        return data
    if ext is not None and (issue := audio_extension_issue(ext, first, mask, info)):
        raise ValueError(issue)
    return data


def _with_speaker_layout(
    edid: EdidData, code: int, ext: int | None, channels: int | None, layout: str | None,
) -> EdidData:
    """Append after the audio edit so the new block cannot change its destination or record index."""
    if (code != 1 and ext != 13) or channels is None or channels <= 2:
        if layout is not None:
            raise ValueError("speaker_layout requires multichannel LPCM or LPCM 3D")
        return edid

    alloc_records = _speaker_allocation_records(edid)
    if layout is None:
        if not any(_has_speaker_positions(p) for _, _, _, p in alloc_records):
            raise ValueError(
                "Add a Speaker Allocation Data Block or select a matching speaker_layout for multichannel LPCM "
                "(presets cover 4, 5, 6, 7, and 8 channels; for 3 or 9–32 channels add or edit Speaker Allocation "
                "separately)"
            )
        return edid
    matching = _layouts_for_channels(channels)
    if not isinstance(layout, str) or layout not in matching:
        if matching:
            options = format_choices(f"{name} ({SPEAKER_LAYOUT_LABELS.get(name, name)})" for name in matching)
            raise ValueError(f"speaker_layout {layout!r} does not match {channels} channels; choose from {options}")
        raise ValueError(
            f"No speaker_layout preset matches {channels} channels (presets cover 4, 5, 6, 7, and 8 channels). "
            "Omit speaker_layout and add or edit a Speaker Allocation Data Block separately "
            "(for 9–32 channels also configure Room Configuration / Speaker Locations)."
        )

    from .cta import set_speaker_allocation

    if not alloc_records:
        return set_speaker_allocation(edid, layout=layout)
    if len(alloc_records) == 1 and alloc_records[0][3] == b"\x00\x00\x00":
        ext_idx, col_idx, rec_idx, _ = alloc_records[0]
        if ext_idx == edid.cta_index and col_idx == edid.cta_collection_index:
            return set_speaker_allocation(edid, record_index=rec_idx, layout=layout)
        old_cta, old_did, old_col = edid.cta_index, edid.displayid_index, edid.cta_collection_index
        target = edid.with_extension(ext_idx) if col_idx is None else edid.with_cta_collection(ext_idx, col_idx)
        updated = set_speaker_allocation(target, record_index=rec_idx, layout=layout)
        result = replace(
            updated, cta=None, cta_index=None, displayid=None, displayid_index=None, cta_collection_index=None,
        )
        if old_cta is not None:
            result = result.with_extension(old_cta)
        if old_col is not None and old_did is not None:
            result = result.with_cta_collection(old_did, old_col)
        elif old_did is not None:
            result = result.with_extension(old_did)
        return result
    raise ValueError("A Speaker Allocation Data Block already exists. Edit it separately.")


def add_audio_format(
    edid: EdidData, format_code: int, channels: int | None, sample_rates_khz: list[float], *,
    max_bitrate_kbps: int | None = None, bit_depths: list[int] | None = None,
    profile: int | None = None, format_code_extension: int | None = None,
    format_flags: int | None = None, level: int | None = None, codec_flags: dict[str, bool] | None = None,
    position: int | None = None, record_index: int | None = None, create: bool = False,
    speaker_layout: str | None = None,
) -> EdidData:
    """Insert a format, optionally adding a missing LPCM speaker layout in the same collection."""
    data = _sad(
        format_code, channels, sample_rates_khz, max_bitrate_kbps=max_bitrate_kbps,
        bit_depths=bit_depths, profile=profile, format_code_extension=format_code_extension,
        format_flags=format_flags, level=level, codec_flags=codec_flags,
    )
    result, _ = insert_item(edid, 1, data, record_index, position, create=create)
    return _with_speaker_layout(result, format_code, format_code_extension, channels, speaker_layout)


def set_audio_format(
    edid: EdidData, index: int, *, format_code: int | None = None, channels: int | None = None,
    sample_rates_khz: list[float] | None = None, max_bitrate_kbps: int | None = None,
    bit_depths: list[int] | None = None, profile: int | None = None,
    format_code_extension: int | None = None, format_flags: int | None = None, level: int | None = None,
    codec_flags: dict[str, bool] | None = None, record_index: int | None = None,
    speaker_layout: str | None = None,
) -> EdidData:
    """Patch a format, preserving same-codec flags and optionally adding a missing LPCM speaker layout."""
    row, slot, raw = item_at(list_items(edid, 1, record_index), index)
    old: ShortAudioDescriptor = parse_audio_data_block(raw)[0]
    code = old.format_code if format_code is None else format_code
    ext = format_code_extension
    if code == 15 and ext is None:
        ext = old.format_code_extension
    if channels is None and ext not in (11, 12, 14):
        channels = old.max_channels
    same_format = code == old.format_code and ext == old.format_code_extension
    if same_format:
        if max_bitrate_kbps is None:
            max_bitrate_kbps = old.max_bitrate_kbps
        if bit_depths is None and (code == 1 or ext == 13):
            bit_depths = old.bit_depths
        if profile is None and format_flags is None and codec_flags is None:
            profile, format_flags = old.profile, old.format_flags
        if level is None:
            level = old.level
    data = _sad(
        code, channels, old.sample_rates_khz if sample_rates_khz is None else sample_rates_khz,
        max_bitrate_kbps=max_bitrate_kbps, bit_depths=bit_depths, profile=profile,
        format_code_extension=ext, format_flags=format_flags, level=level,
        codec_flags=codec_flags, previous=old if same_format else None,
    )
    result = replace_item(edid, 1, row, slot, data)
    return _with_speaker_layout(result, code, ext, channels, speaker_layout)


def remove_audio_format(edid: EdidData, index: int, *, record_index: int | None = None) -> EdidData:
    """Delete one SAD. Its record disappears only when no descriptors remain."""
    items = list_items(edid, 1, record_index)
    if not items:
        raise ValueError("No Audio Data Block found in CTA")
    row, slot, _ = item_at(items, index)
    return replace_item(edid, 1, row, slot, b"")


def move_audio_format(
    edid: EdidData, index: int, new_index: int, *, record_index: int | None = None,
) -> EdidData:
    """Move an audio declaration, preserving all three encoded bytes."""
    return move_item(edid, 1, index, new_index, record_index)


def _coordinate(values: tuple[float, float, float]) -> bytes:
    if not isinstance(values, (list, tuple)) or len(values) != 3:
        raise ValueError("Provide a coordinate triple")
    result = bytearray()
    for v in values:
        if type(v) not in (float, int) or not -2 <= v < 2 or not math.isfinite(v) or v * 64 != int(v * 64):
            raise ValueError("Coordinates must be multiples of 1/64 in the interval [-2, 2)")
        result.append(int(v * 64) & 255)
    return bytes(result)


def set_room_configuration(
    edid: EdidData, speaker_mask: int, *, speaker_count: int | None = None, has_locations: bool = False,
    maximum_dm: tuple[int, int, int] | None = None, display_position: tuple[float, float, float] | None = None,
    record_index: int | None = None,
    locations: list[tuple[int, int, bool, tuple[float, float, float] | None]] | None = None,
    clear_locations: bool = False,
) -> EdidData:
    """Define room speaker positions, axis maxima in decimeters, and optionally speaker locations atomically."""
    match = find_record(edid, 7, b"\x13", record_index)
    clear = boolean("clear_locations", clear_locations)
    requested_locations = boolean("has_locations", has_locations)
    if clear and locations is not None:
        raise ValueError("Choose either locations or clear_locations, not both")
    if clear and requested_locations:
        raise ValueError("Cannot enable has_locations while setting clear_locations=True")
    if locations is not None:
        if not isinstance(locations, (list, tuple)):
            raise ValueError("Expected a list of speaker locations")
        if locations:
            active_count = 0
            for entry in locations:
                if not isinstance(entry, (list, tuple)) or len(entry) != 4:
                    raise ValueError("A speaker location requires channel, speaker ID, active flag, and coordinates")
                if boolean("active", entry[2]):
                    active_count += 1
            if speaker_count is None:
                speaker_count = active_count
            elif integer("speaker_count", speaker_count, 1, 32) != active_count:
                raise ValueError(
                    f"Room speaker count ({speaker_count}) must match the {active_count} active speaker location(s)"
                )
            requested_locations = True
        else:
            if requested_locations:
                raise ValueError("Cannot enable has_locations with an empty locations list")
            clear = True
    flags = 32 if requested_locations else 0
    if speaker_count is not None:
        flags |= 64 | (integer("speaker_count", speaker_count, 1, 32) - 1)
    elif requested_locations:
        raise ValueError("Speaker locations require a speaker count (1–32)")
    extra = b""
    if maximum_dm is not None:
        if not isinstance(maximum_dm, (tuple, list)) or len(maximum_dm) != 3:
            raise ValueError("Provide three coordinate maxima in decimeters")
        extra = bytes(integer("maximum_dm", v, 1, 255) for v in maximum_dm)
    if display_position is not None:
        if not extra or not requested_locations:
            raise ValueError("A display position requires coordinate maxima and speaker locations")
        flags |= 128
        extra += _coordinate(display_position)
    mask = integer("speaker_mask", speaker_mask, 0, 0xFFFFFF)
    prior = int.from_bytes(match[1].payload[2:5], "little") if match else 0
    if added := mask & ~prior & 0xF80000:
        raise ValueError(
            f"Cannot add reserved Room Configuration speaker mask bits (0x{added:06X}); "
            "valid positions use bits 0–18 (mask 0x07FFFF)"
        )
    data = bytes([19, flags]) + mask.to_bytes(3, "little") + extra
    result = write_record(edid, match[0] if match else None, 7, data)
    if clear:
        result = set_speaker_locations(result, [])
    elif locations is not None:
        result = set_speaker_locations(result, list(locations))
    return result


def _restore_speaker_locations(previous: bytes, rows: list[bytes]) -> bytes:
    """Keep each surviving descriptor's original bits, including after a move."""
    try:
        original = list(speaker_location_descriptors(previous))
    except ValueError:
        # A truncated list can still be replaced with a valid one.
        previous, original = b"", []
    groups: dict[bytes, list[int]] = defaultdict(list)
    for index, raw in enumerate(original):
        key = bytes([raw[0] & 0x7F, raw[1] & 0x1F]) + raw[2:]
        groups[key].append(index)
    for key, sources in groups.items():
        targets = [i for i, row in enumerate(rows) if row == key]
        # Inactive rows with coordinates can repeat. If only some survive,
        # positional edits can distinguish them but a deletion can be ambiguous.
        if (
            0 < len(targets) < len(sources)
            and len({original[i] for i in sources}) > 1
            and (len(rows) != len(original) or any(i not in sources for i in targets))
        ):
            chan = key[0] & 0x1F
            sid_label = _format_speaker_id(key[1] & 0x1F)
            details = []
            for raw_row in (original[i] for i in sources):
                clean_row = bytes([raw_row[0] & 0x7F, raw_row[1] & 0x1F]) + raw_row[2:]
                details.append(_reserved_byte_detail(raw_row, clean_row))
            raise ValueError(
                f"Matching speaker rows for channel {chan}, {sid_label} have different reserved bits "
                f"({'; '.join(dict.fromkeys(details))}). Repair the record with edit_record in CLI plans "
                "or Edit raw bytes (Expert → Extensions → CTA) to choose which row to keep."
            )
        # Keep stationary rows first. A new twin must not claim their reserved bits.
        moved = (original[i] for i in sources if i not in targets)
        for index in targets:
            rows[index] = original[index] if index in sources else next(moved, rows[index])
    payload = b"".join(rows)
    issues = Counter(speaker_location_issues(payload, parse_speaker_locations(payload), set()))
    if issues:
        issues -= Counter(speaker_location_issues(previous, parse_speaker_locations(previous), set()))
        if issues:
            raise ValueError(next(iter(issues)))
    return payload


def set_speaker_locations(
    edid: EdidData, locations: list[tuple[int, int, bool, tuple[float, float, float] | None]], *,
    record_index: int | None = None,
) -> EdidData:
    """Set one ordered list of (channel, speaker ID, active, optional XYZ coordinates)."""
    match = find_record(edid, 7, b"\x14", record_index)
    if not isinstance(locations, (list, tuple)):
        raise ValueError("Expected a list of speaker locations")
    rows = []
    active = set()
    for entry in locations:
        if not isinstance(entry, (list, tuple)) or len(entry) != 4:
            raise ValueError("A speaker location requires channel, ID, active and coordinates")
        channel, speaker, enabled, position = entry
        integer("channel", channel, 0, 31)
        integer("speaker_id", speaker, 0, 31)
        if boolean("active", enabled):
            if channel in active:
                raise ValueError("More than one active speaker for a channel")
            active.add(channel)
        row = bytes([channel | int(enabled) << 5 | int(position is not None) << 6, speaker])
        if position is not None:
            row += _coordinate(position)
        rows.append(row)
    payload = _restore_speaker_locations(match[1].payload[1:] if match else b"", rows)
    return write_record(edid, match[0] if match else None, 7, b"\x14" + payload if rows else None)


def _hdmi_audio_fields(payload: bytes) -> bytearray:
    """Return the bits the HDMI form can round-trip, excluding the extended tag."""
    visible = bytearray(payload)
    visible[:2] = bytes(byte & 7 for byte in payload[:2])
    if len(visible) <= 2 or len(visible) != 6 + 4 * visible[1]:
        return visible
    for start in range(2, len(visible) - 4, 4):
        visible[start] &= 0x0F
        visible[start + 1] &= 0x1F
        visible[start + 2] &= 0x7F
        if visible[start] == 1:
            visible[start + 3] &= 7  # The One Bit Audio field keeps all eight bits.
    visible[-1] &= 0xF0
    return visible


def set_hdmi_audio(
    edid: EdidData, max_streams: int, *, non_mixed: bool = False,
    descriptors: list[tuple[Hdmi3dFormat, int, list[float], int]] | None = None,
    speaker_mask: int | None = None, layout: int | None = None, record_index: int | None = None,
    clear_reserved_bits: bool = False,
) -> EdidData:
    """Set stream capacity. Omit descriptors to keep legacy rows or pass [] to clear them."""
    clear_reserved = boolean("clear_reserved_bits", clear_reserved_bits)
    match = find_record(edid, 7, b"\x12", record_index)
    flags = integer("max_streams", max_streams, 1, 4) - 1
    if boolean("non_mixed", non_mixed):
        if max_streams < 2:
            raise ValueError("Non-mixed HDMI audio requires more than one stream")
        flags |= 4
    if descriptors is not None and not isinstance(descriptors, (list, tuple)):
        raise ValueError("Expected HDMI audio descriptors")
    # New stream-only blocks omit the count byte. Retain it on
    # older records, including those with a zero count, for lossless edits.
    previous = match[1].payload[2:] if match else b""
    entries = descriptors or []
    data = bytearray([18, flags])
    if entries:
        data.append(integer("descriptor count", len(entries), 0, 6))
    for row in entries:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise ValueError("HDMI audio entries require format, channels, rates and codec flags")
        code, channels, rates, info = row
        data.extend([
            integer("format_code", code, 1, 15), integer("channels", channels, 9, 32) - 1,
            _rates(rates), integer("format_flags", info, 1 if code == 1 else 0, 7 if code == 1 else 255),
        ])
    if entries:
        data.extend(integer("speaker_mask", speaker_mask, 1, 0x1FFFFF).to_bytes(3, "little"))
        data.append(integer("layout", layout, 1, 3) << 4)
    elif speaker_mask is not None or layout is not None:
        raise ValueError("A 3D speaker mask and layout require HDMI audio descriptors")
    elif previous:
        data.extend(previous if descriptors is None else b"\x00")
    if clear_reserved and descriptors is None and len(data) > 2:
        data[1:] = _hdmi_audio_fields(bytes(data[1:]))
    payload = bytes(data[1:])
    if match:
        original = match[1].payload[1:]
        visible = _hdmi_audio_fields(original)
        # The browser resubmits every visible row, even for a stream-only edit.
        if not clear_reserved and (payload == visible or (descriptors is None and payload[:1] == visible[:1])):
            return edid
        if original != visible and not clear_reserved:
            field = "header" if original[:2] != visible[:2] else "descriptor or layout"
            detail = _reserved_byte_detail(original, bytes(visible))
            raise ValueError(
                f"Reserved HDMI audio {field} bits ({detail}). Pass clear_reserved_bits=True to clear them, "
                "or repair the entire record with edit_record in CLI plans or Edit raw bytes "
                "(Expert → Extensions → CTA)."
            )
    if issue := hdmi_audio_issue(payload, parse_hdmi_audio(payload)):
        raise ValueError(issue)
    return write_record(edid, match[0] if match else None, 7, bytes(data))
