"""CTA-861-I Tables 68–80, 104 and 106. All payloads exclude the extended tag."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Literal, get_args

from ._common import AUDIO_CODEC_FLAGS, AUDIO_EXTENSION_NAMES, BIT_DEPTHS, SAMPLE_RATES_KHZ, SPEAKER_IDS, SPEAKERS
from .models import (
    HdmiAudio,
    HdmiAudioDescriptor,
    RoomConfiguration,
    ShortAudioDescriptor,
    SpeakerAllocation,
    SpeakerLocation,
)

Hdmi3dFormat = Literal[1, 9]


def audio_extension_issue(ext: int, control: int, rates: int, info: int) -> str | None:
    """CTA-861-I Tables 72–79. Apply the same limits to typed and raw changes."""
    name = AUDIO_EXTENSION_NAMES.get(ext, f"extension code {ext}")
    bad_rates = (rates & 0x60) if ext in (4, 5, 6, 8, 10, 15) else (rates & 0x29) if ext == 12 else 0
    if bad_rates:
        rate_list = ", ".join(f"{rate:g} kHz" for rate in _rates(bad_rates))
        return f"Unsupported sample rate ({rate_list}) for audio coding extension {name} (code {ext})"
    bad_flags = (
        (info & 1) if ext in (4, 5)
        else (info & 4) if ext == 11
        else (info & 7) if ext == 15
        else 0
    )
    if bad_flags:
        bits = ", ".join(str(bit) for bit in range(3) if bad_flags & (1 << bit))
        return f"Reserved flag bit(s) {bits} (mask 0x{bad_flags:X}) in audio coding extension {name} (code {ext})"
    if ext == 11 and (control & 7) > 5:
        return f"Reserved MPEG-H 3D audio level {control & 7} (valid: 0–5)"
    return None


def _rates(value: int) -> list[float]:
    return [rate for bit, rate in enumerate(SAMPLE_RATES_KHZ) if value & (1 << bit)]


def _depths(value: int) -> list[int]:
    return [size for bit, size in enumerate(BIT_DEPTHS) if value & (1 << bit)]


def parse_audio_data_block(payload: bytes) -> list[ShortAudioDescriptor]:
    """Audio coding extensions 11–14 redefine one or more channel bits."""
    if len(payload) % 3:
        raise ValueError("Audio Data Block requires complete three-byte audio descriptors")
    descriptors = []
    for offset in range(0, len(payload), 3):
        raw = payload[offset:offset + 3]
        control, rates, info = raw
        code = control >> 3 & 15
        ext = info >> 3 if code == 15 else None
        # CRU 1.5.3 reads both high bits for Other and unnamed extensions.
        # These fields have no assigned codec meaning. Never inherit them on repair.
        opaque = code == 0 or (code == 15 and ext not in AUDIO_EXTENSION_NAMES)
        count = (control & 7) + 1
        if ext == 13 or opaque:
            count += (control & 128) >> 4
            count += (rates & 128) >> 3
        channels = None if opaque or ext in (11, 12, 14) else count
        flags = info if 9 <= code <= 13 else None
        if code == 15 and ext != 13:
            flags = info & 7
        descriptors.append(ShortAudioDescriptor(
            format_code=code, max_channels=channels, sample_rates_khz=_rates(rates), raw=raw,
            max_bitrate_kbps=info * 8 if 2 <= code <= 8 else None,
            bit_depths=_depths(info) if code == 1 or ext == 13 else [],
            profile=info & 7 if code == 14 else None, format_code_extension=ext,
            format_flags=flags, level=control & 7 if ext == 11 else None,
            cru_channels=count if opaque else None,
            codec_flags={key: bool(info & bit) for key, bit in AUDIO_CODEC_FLAGS.get(ext or 0, {}).items()},
        ))
    return descriptors


def parse_speaker_allocation(payload: bytes) -> SpeakerAllocation:
    if not payload:
        raise ValueError("Speaker Allocation payload too short")
    mask = int.from_bytes(payload, "little")
    return SpeakerAllocation(payload, **{name: bool(mask & (1 << bit)) for bit, name in enumerate(SPEAKERS)})


def _coords(data: bytes) -> tuple[float, float, float]:
    x, y, z = (int.from_bytes(bytes([value]), "little", signed=True) / 64 for value in data)
    return x, y, z


def parse_room_configuration(payload: bytes) -> RoomConfiguration:
    if len(payload) not in (4, 7, 10):
        raise ValueError("Room Configuration requires four bytes and complete coordinate triples")
    flags = payload[0]
    if bool(flags & 128) != (len(payload) == 10):
        raise ValueError("Room Configuration display coordinates do not match the display flag")
    if not flags & 64 and flags & 63:
        raise ValueError("Speaker locations or a speaker count require the Speaker flag")
    return RoomConfiguration(
        int.from_bytes(payload[1:4], "little"), (flags & 31) + 1 if flags & 64 else None, bool(flags & 32),
        (payload[4], payload[5], payload[6]) if len(payload) >= 7 else None,
        _coords(payload[7:]) if flags & 128 else None,
    )


def speaker_location_descriptors(payload: bytes) -> Iterator[bytes]:
    """Split the location list at its two- or five-byte descriptor boundaries."""
    pos = 0
    while pos < len(payload):
        stop = pos + (5 if payload[pos] & 64 else 2)
        if stop > len(payload):
            raise ValueError("Truncated Speaker Location descriptor")
        yield payload[pos:stop]
        pos = stop


def parse_speaker_locations(payload: bytes) -> list[SpeakerLocation]:
    return [
        SpeakerLocation(raw[0] & 31, raw[1] & 31, bool(raw[0] & 32), _coords(raw[2:]) if raw[0] & 64 else None)
        for raw in speaker_location_descriptors(payload)
    ]


def speaker_location_issues(
    payload: bytes, locations: list[SpeakerLocation],
    assigned: set[tuple[int, tuple[float, float, float] | None]],
) -> Iterator[str]:
    """CTA-861.7 §7.5.16. Check the entire room, which may span several SLDBs."""
    for raw, speaker in zip(speaker_location_descriptors(payload), locations, strict=True):
        sid, xyz = speaker.speaker_id, speaker.position
        chan = speaker.channel
        sid_name = SPEAKER_IDS.get(sid)
        sid_label = f"speaker ID {sid} ({sid_name})" if sid_name else f"speaker ID {sid}"
        if raw[0] & 0x80 or raw[1] & 0xE0:
            yield f"Reserved speaker location bits in channel {chan}, {sid_label}"
        if sid not in SPEAKER_IDS:
            where = f"channel {chan} at {xyz}" if xyz is not None else f"channel {chan}"
            yield f"Reserved speaker ID {sid} in {where}"
        elif sid == 31 and xyz is None:
            yield f"Speaker ID 31 ({sid_name}) requires coordinates in channel {chan}"
        if xyz is not None and not speaker.active:
            continue
        key = sid, xyz
        if key in assigned:
            if xyz is None:
                yield f"{sid_label.capitalize()} must be unique among locations without coordinates"
            else:
                yield f"Active speakers with {sid_label} cannot share coordinates {xyz}"
        assigned.add(key)


def parse_hdmi_audio(payload: bytes) -> HdmiAudio:
    """Decode bounded HDMI rows. Check non-mixed stream semantics on the containing record."""
    if not payload:
        raise ValueError("HDMI Audio header too short")
    streams = (payload[0] & 3) + 1
    mixed = bool(payload[0] & 4)
    if len(payload) == 1:
        return HdmiAudio(streams, mixed, [], None, None)
    count = payload[1] & 7
    end = 2 + 4 * count
    if count > 6 or len(payload) != end + (4 if count else 0):
        raise ValueError("HDMI Audio descriptor count does not match the payload length")
    descriptors = []
    for offset in range(2, end, 4):
        code, channels, rates, flags = payload[offset:offset + 4]
        descriptors.append(HdmiAudioDescriptor(
            code & 15, (channels & 31) + 1, _rates(rates), flags, _depths(flags) if code & 15 == 1 else [],
        ))
    return HdmiAudio(
        streams, mixed, descriptors, int.from_bytes(payload[end:end + 3], "little") if count else None,
        payload[-1] >> 4 if count else None,
    )


def hdmi_audio_issue(payload: bytes, audio: HdmiAudio) -> str | None:
    """Check HDMI audio, including bits masked during inspection."""
    if payload[0] & 0xF8 or len(payload) > 1 and payload[1] & 0xF8:
        detail = f"byte 0=0x{payload[0]:02X}, byte 1=0x{payload[1]:02X}" if len(payload) > 1 else f"0x{payload[0]:02X}"
        return f"Reserved HDMI audio header bits must be zero ({detail})"
    for index, stream in enumerate(audio.descriptors):
        start = 2 + 4 * index
        code, channels, rates, flags = payload[start:start + 4]
        slot = index + 1
        if code not in get_args(Hdmi3dFormat):
            return (
                f"HDMI 3D audio descriptor #{slot} requires format_code 1 (LPCM) or 9 (One Bit Audio), "
                f"got {code}"
            )
        if channels & 0xE0 or rates & 0x80 or code == 1 and flags & 0xF8:
            return (
                f"Reserved HDMI 3D audio descriptor bits must be zero in descriptor #{slot} "
                f"(format code {code}, raw {payload[start:start + 4].hex(' ')})"
            )
        if stream.max_channels < 9:
            return f"HDMI 3D audio descriptor #{slot} requires 9–32 channels (got {stream.max_channels})"
    if audio.speaker_mask is not None:
        if audio.layout not in (1, 2, 3) or payload[-1] & 0x0F:
            return f"Invalid HDMI 3D speaker layout {audio.layout} (valid: 1–3 with reserved low nibble 0)"
        # The legacy HDMI block has one ACAT for all descriptors. Use the
        # channel count of each recognized speaker layout as an editor
        # consistency check, independent of CTA LPCM 3D and room layout.
        limit = {1: 12, 2: 24, 3: 32}[audio.layout]
        for index, descriptor in enumerate(audio.descriptors):
            if descriptor.max_channels > limit:
                return (
                    f"HDMI 3D speaker layout {audio.layout} supports up to {limit} channels, "
                    f"but descriptor #{index + 1} requests {descriptor.max_channels}"
                )
        if audio.speaker_mask & 0xE00040 or not audio.speaker_mask & 1:
            return (
                f"HDMI 3D speaker mask 0x{audio.speaker_mask:06X} requires front left/right "
                "(bit 0) and no reserved bits (bits 6, 21–23)"
            )
    return None
