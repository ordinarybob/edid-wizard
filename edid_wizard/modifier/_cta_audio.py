"""CTA audio lists. The contents of each three-byte descriptor depend on the codec."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from ..layout import collections
from ..parser._common import AUDIO_CODEC_FLAGS, AUDIO_EXTENSION_NAMES, BIT_DEPTHS, SAMPLE_RATES_KHZ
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
                for sad in parse_audio_data_block(p):
                    code, ext = sad.format_code, sad.format_code_extension
                    if code == 0 or (code == 15 and ext not in AUDIO_EXTENSION_NAMES):
                        continue  # Unknown layouts are compared byte-for-byte at delivery.
                    pcm = code == 1 or ext == 13
                    # Use decoded masks. LPCM 3D also stores channel bits in the rate byte.
                    if not draft and not sad.sample_rates_khz:
                        raise ValueError(f"CTA audio descriptor {sad.raw.hex(' ')} needs at least one sample rate")
                    if not draft and pcm and not sad.bit_depths:
                        raise ValueError(f"CTA LPCM descriptor {sad.raw.hex(' ')} needs at least one bit depth")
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
            raise ValueError("Speaker locations must agree with the SLD flag in Room Configuration")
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
            raise ValueError(f"Unsupported sample rate {rate} kHz, use {SAMPLE_RATES_KHZ}")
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
            raise ValueError(f"format_code_extension must be a defined CTA extension: {list(AUDIO_EXTENSION_NAMES)}")
    elif ext is not None:
        raise ValueError("format_code_extension applies only to format 15")
    if codec_flags is not None:
        if profile is not None or format_flags is not None:
            raise ValueError("Use codec_flags separately from profile and format_flags")
        options = AUDIO_CODEC_FLAGS.get(ext or 0)
        if not options or not isinstance(codec_flags, dict) or not codec_flags:
            raise ValueError("This format needs a valid selection of codec_flags")
        format_flags = (previous.format_flags or 0) if previous is not None else 0
        for key, enabled in codec_flags.items():
            if key not in options:
                raise ValueError(f"Invalid codec flag {key!r}. Choose from {list(options)}")
            mask = options[key]
            format_flags = format_flags | mask if boolean(key, enabled) else format_flags & ~mask
    first = code << 3
    mask = _rates(rates)
    if ext in (11, 12, 14):
        if channels is not None:
            raise ValueError("This audio coding extension has no channel count, use null for channels")
        if ext == 11:
            first |= integer("level", 0 if level is None else level, 0, 7)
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
        raise ValueError("level applies only to MPEG-H 3D Audio")
    pcm = code == 1 or ext == 13
    if bit_depths is not None and not pcm:
        raise ValueError("bit_depths applies only to LPCM and LPCM 3D")
    if max_bitrate_kbps is not None and not 2 <= code <= 8:
        raise ValueError("max_bitrate_kbps applies only to formats 2-8, use format_flags for codec-specific data")
    if profile is not None and (code not in (14, 15) or pcm):
        raise ValueError("profile applies only to WMA Pro and non-LPCM extended formats")
    if format_flags is not None and (code not in (9, 10, 11, 12, 13, 15) or pcm):
        raise ValueError("format_flags requires a format-dependent third byte")
    if format_flags is not None and profile is not None:
        raise ValueError("Use either profile or format_flags for this coding extension")
    if profile is not None and (type(profile) is not int or not 0 <= profile <= 7):
        raise ValueError("profile must be 0-7")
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

    allocations = (r.payload for group in collections(edid) for r in group if r.tag == 4)
    if layout is None:
        if not any(_has_speaker_positions(p) for p in allocations):
            raise ValueError("Add a Speaker Allocation Data Block or select a matching layout for multichannel LPCM")
        return edid
    if next(allocations, None) is not None:
        raise ValueError("A Speaker Allocation Data Block already exists. Edit it separately.")
    presets = {6: ("5.1", "legacy-5.1"), 8: ("7.1", "legacy-7.1")}
    if not isinstance(layout, str) or layout not in presets.get(channels, ()):
        raise ValueError("speaker_layout must match six channels (5.1) or eight channels (7.1)")

    from .cta import set_speaker_allocation

    return set_speaker_allocation(edid, layout=layout)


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
) -> EdidData:
    """Define room speaker positions and optional axis maxima in decimeters."""
    match = find_record(edid, 7, b"\x13", record_index)
    flags = 32 if boolean("has_locations", has_locations) else 0
    if speaker_count is not None:
        flags |= 64 | (integer("speaker_count", speaker_count, 1, 32) - 1)
    elif has_locations:
        raise ValueError("Speaker locations require a speaker count")
    extra = b""
    if maximum_dm is not None:
        if not isinstance(maximum_dm, (tuple, list)) or len(maximum_dm) != 3:
            raise ValueError("Provide three coordinate maxima in decimeters")
        extra = bytes(integer("maximum_dm", v, 1, 255) for v in maximum_dm)
    if display_position is not None:
        if not extra or not has_locations:
            raise ValueError("A display position requires coordinate maxima and speaker locations")
        flags |= 128
        extra += _coordinate(display_position)
    mask = integer("speaker_mask", speaker_mask, 0, 0xFFFFFF)
    prior = int.from_bytes(match[1].payload[2:5], "little") if match else 0
    if mask & ~prior & 0xF80000:
        raise ValueError("Cannot add reserved Room Configuration speaker mask bits")
    data = bytes([19, flags]) + mask.to_bytes(3, "little") + extra
    return write_record(edid, match[0] if match else None, 7, data)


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
            raise ValueError("Matching speaker rows have different reserved bits. "
                             "Use Edit raw bytes to choose which row to keep.")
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
) -> EdidData:
    """Set stream capacity. Omit descriptors to keep legacy rows or pass [] to clear them."""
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
    payload = bytes(data[1:])
    if match:
        original = match[1].payload[1:]
        visible = _hdmi_audio_fields(original)
        # The browser resubmits every visible row, even for a stream-only edit.
        if payload == visible or (descriptors is None and payload[:1] == visible[:1]):
            return edid
        if original != visible:
            field = "header" if original[:2] != visible[:2] else "descriptor or layout"
            raise ValueError(
                f"Reserved HDMI audio {field} bits. Use Record… → Edit raw bytes to repair the entire record."
            )
    if issue := hdmi_audio_issue(payload, parse_hdmi_audio(payload)):
        raise ValueError(issue)
    return write_record(edid, match[0] if match else None, 7, bytes(data))
