"""Offline audio probes. Run python3 -I -B check.py SOURCE_DIR [CAPTURE ...]."""

import csv
import sys
from pathlib import Path

if len(sys.argv) < 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR [CAPTURE ...] without optimization")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard" / "modifier" / "_cta_audio.py").is_file():
    raise SystemExit("SOURCE_DIR must contain the edid_wizard application package")
sys.path.insert(0, str(ROOT))

from edid_wizard.diagnostics import _asoc_allocation, observations
from edid_wizard.format import format_speaker_allocation
from edid_wizard.modifier import cta as edit
from edid_wizard.modifier.blocks import set_cta_header
from edid_wizard.parser import parse_cta_block, parse_edid
from edid_wizard.parser._common import AUDIO_EXTENSION_NAMES, SPEAKER_IDS
from edid_wizard.validation import validate_candidate, validate_draft, validate_export

hx = bytes.fromhex
RATES = (32, 44.1, 48, 88.2, 96, 176.4, 192)
DEPTHS = (16, 20, 24)
HDMI = hx("65 03 0c 00 10 00")
STEREO = hx("83 01 00 00")
SOUND = hx("23 79 04 69")
ROOM = hx("e5 13 00 01 00 00")
LOCATED = hx("e8 13 61 01 00 00 10 10 08")
errors = []


def rows(name):
    with (HERE / (name + ".csv")).open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def rejected(reason, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError as exc:
        assert reason.lower() in str(exc).lower(), (reason, str(exc))
    else:
        errors.append(f"{fn.__name__} accepted {reason}")


def checksum(data):
    assert len(data) <= 127
    return data.ljust(127, b"\0") + bytes([-sum(data) & 255])


def cta(*records, flags=64):
    payload = b"".join(records)
    return checksum(bytes([2, 3, len(payload) + 4, flags]) + payload)


def nested(*records):
    payload = b"".join(records)
    block = bytes([0x81, 0, len(payload)]) + payload
    section = bytes([0x20, len(block), 2, 0]) + block
    return checksum(b"\x70" + section + bytes([-sum(section) & 255]))


def document(*extensions):
    # Synthetic EDID 1.4 independent of any local monitor.
    base = bytearray(127)
    base[:10] = hx("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = bytes([1, 33, 1, 4, 128])
    base[24] = 3
    base[35] = 32
    base[38:54] = b"\x01\x01" * 8
    base[54:72] = hx("02 3a 80 18 71 38 2d 40 58 2c 45 00 28 96 21 00 00 1e")
    base[72:90] = hx("00 00 00 fd 00 18 90 0f aa 41 00 0a") + b" " * 6
    base[90:126] = hx("00 00 00 10").ljust(18, b"\0") * 2
    base[126] = len(extensions)
    return checksum(base) + b"".join(extensions)


def sink(*records, flags=64):
    return parse_edid(document(cta(*records, flags=flags)))


def check_basic():
    empty = sink(flags=0)
    assert not empty.cta.basic_audio
    assert parse_cta_block(checksum(hx("02 02 04 40"))).basic_audio
    assert not parse_cta_block(checksum(hx("02 01 04 00"))).basic_audio
    basic = set_cta_header(empty, basic_audio=True)
    assert basic.raw == document(cta()) and not basic.cta.audio_data_block
    assert basic.cta.speaker_allocation is None
    validate_candidate(basic.raw, basic.raw)
    pcm = edit.add_audio_format(empty, 1, 2, [32, 44.1, 48], bit_depths=[16])
    assert pcm.raw == document(cta(hx("23 09 07 01")))
    # HDMI 1.3a §7.3 names all three rates. CTA-I Table 68 encodes depth
    # independently. Linux HDA's 16-bit baseline is an implementation choice.
    for rate, mask in ((32, 1), (44.1, 2), (48, 4)):
        one = edit.add_audio_format(basic, 1, 2, [rate], bit_depths=[16])
        assert one.raw == document(cta(bytes([35, 9, mask, 1])))
        validate_candidate(basic.raw, one.raw)
    validate_candidate(basic.raw, pcm.raw)
    for depth, mask in ((20, 2), (24, 4)):
        extra = edit.add_audio_format(basic, 1, 2, [32, 44.1, 48], bit_depths=[depth])
        assert extra.raw == document(cta(bytes([35, 9, 7, mask])))
        validate_export(basic.raw, extra.raw)
        rejected("Audio format 1", validate_candidate, basic.raw, extra.raw)
    faster = edit.add_audio_format(basic, 1, 2, [96], bit_depths=[16])
    rejected("Audio format 1", validate_candidate, basic.raw, faster.raw)
    assert edit.remove_audio_format(pcm, 0).raw == basic.raw
    rejected("remove audio", set_cta_header, pcm, basic_audio=False)
    for block in (hx("23 09 07 01"), STEREO, hx("e4 11 12 34 56"), hx("e2 12 01"), ROOM, hx("e3 14 20 00")):
        broken = document(cta(block, flags=0))
        rejected("Basic Audio", validate_export, empty.raw, broken)
    # An embedded collection has no byte 3 of its own.
    mixed = parse_edid(document(cta(flags=0), nested(hx("41 10")), cta(flags=0))).with_cta_collection(2, 0)
    updated = edit.add_audio_format(mixed, 2, 6, [48], max_bitrate_kbps=640)
    assert updated.raw == document(cta(), nested(hx("41 10 23 15 04 50")), cta())
    validate_export(mixed.raw, updated.raw)
    for wire in ("20", "21 09", "22 09 07", "24 09 07 01 10"):
        rejected("audio", validate_draft, document(cta(hx(wire))))
        rejected("audio", validate_draft, document(nested(hx(wire))))


def check_sads():
    table = rows("sad")
    assert len(table) == 28
    assert {int(r["code"]) for r in table} == set(range(1, 16))
    extensions = {int(r["ext"]) for r in table if r["ext"]}
    assert extensions == set(range(4, 16)) - {9} == set(AUDIO_EXTENSION_NAMES)
    source = sink(STEREO)
    for r in table:
        code = int(r["code"])
        ext = int(r["ext"]) if r["ext"] else None
        channels = int(r["channels"]) if r["channels"] else None
        rates = list(map(float, r["rates"].split()))
        depths = list(map(int, r["depths"].split()))
        opts = {}
        for field, key in (("ext", "format_code_extension"), ("profile", "profile"),
                           ("level", "level"), ("flags", "format_flags"), ("bitrate_kbps", "max_bitrate_kbps")):
            if r[field]:
                opts[key] = int(r[field])
        if depths:
            opts["bit_depths"] = depths
        edited = edit.add_audio_format(source, code, channels, rates, **opts)
        wire = hx(r["wire"])
        assert edited.raw == document(cta(STEREO, b"\x23" + wire)), r
        sad, = edited.cta.audio_data_block
        assert (sad.format_code, sad.format_code_extension, sad.max_channels) == (code, ext, channels), r
        assert (sad.sample_rates_khz, sad.bit_depths) == (rates, depths), r
        for key in ("profile", "level", "format_flags", "max_bitrate_kbps"):
            assert getattr(sad, key) == opts.get(key), r
        assert edit.set_audio_format(edited, 0).raw == edited.raw, r
        validate_export(source.raw, edited.raw)
        for bit, rate in enumerate(RATES):
            if int(r["rate_mask"], 16) & (1 << bit):
                changed = edit.set_audio_format(edited, 0, sample_rates_khz=[rate])
                assert changed.cta.audio_data_block[0].raw == bytes([wire[0], wire[1] & 128 | 1 << bit, wire[2]])
            else:
                rejected("sample rate", edit.set_audio_format, edited, 0, sample_rates_khz=[rate])
                invalid = document(cta(STEREO, bytes([35, wire[0], 1 << bit, wire[2]])))
                rejected("sample rate", validate_export, source.raw, invalid)
        if r["flag_mask"]:
            for bit in range(3 if ext else 8):
                if int(r["flag_mask"], 16) & (1 << bit):
                    changed = edit.set_audio_format(edited, 0, format_flags=1 << bit)
                    assert changed.cta.audio_data_block[0].raw[2] == ((ext or 0) << 3 | 1 << bit)
                else:
                    rejected("reserved flag", edit.set_audio_format, edited, 0, format_flags=1 << bit)
                    invalid = document(cta(STEREO, b"\x23" + wire[:2] + bytes([ext << 3 | 1 << bit])))
                    rejected("reserved flag", validate_export, source.raw, invalid)
    # Philips PHL01EA, audio-phl01ea offsets 164–175 in a synthetic four-descriptor block.
    philips = sink(hx("2c 57 07 01 78 06 60 5d 07 00 67 04 03"))
    ac4 = philips.cta.audio_data_block[1]
    assert (ac4.format_code, ac4.format_code_extension, ac4.max_channels) == (15, 12, None)
    assert ac4.sample_rates_khz == [44.1, 48] and ac4.format_flags == 0
    assert edit.set_audio_format(philips, 1).raw == philips.raw
    narrowed = edit.set_audio_format(philips, 1, sample_rates_khz=[48])
    assert narrowed.raw == document(cta(hx("2c 57 07 01 78 04 60 5d 07 00 67 04 03")))
    assert edit.set_audio_format(narrowed, 1, sample_rates_khz=[44.1, 48]).raw == philips.raw
    # Width and retention only. The byte is not a decoder feature list.
    from edid_wizard.parser._cta_audio import parse_audio_data_block

    for code in range(9, 14):
        for flags in range(256):
            wire = bytes([8 * code + 1, 4, flags])
            item, = parse_audio_data_block(wire)
            assert (item.format_code, item.format_flags, item.max_bitrate_kbps) == (code, flags, None)
            old = sink(STEREO, bytes([35]) + wire)
            changed = edit.set_audio_format(old, 0, sample_rates_khz=[44.1])
            assert changed.raw == document(cta(STEREO, bytes([35, 8 * code + 1, 2, flags])))
    # Amlogic edid_14_aud. The apparent 7F 07 3D DRA sequence spans two SADs.
    adjacent = sink(hx("26 0f 7f 07 3d 07 c0"), STEREO)
    assert [(d.format_code, d.format_code_extension) for d in adjacent.cta.audio_data_block] == [
        (1, None), (7, None),
    ]
    assert edit.remove_audio_format(adjacent, 1).raw == document(cta(hx("23 0f 7f 07"), STEREO))
    assert AUDIO_EXTENSION_NAMES[7] == "DRA"
    for extension in (7, 12, 14):
        for flags in range(8):
            channels = 8 if extension == 7 else None
            first = 0x7F if channels else 0x78
            data = bytes([35, first, 4, 8 * extension + flags])
            doc = sink(STEREO, data)
            item, = doc.cta.audio_data_block
            assert (item.format_code_extension, item.max_channels, item.format_flags) == (extension, channels, flags)
            assert edit.set_audio_format(doc, 0).raw == doc.raw
            changed = edit.set_audio_format(doc, 0, sample_rates_khz=[44.1])
            assert changed.raw == document(cta(STEREO, data[:2] + bytes([2, data[3]])))
    for n in range(1, 33):
        for bit, depth in enumerate(DEPTHS):
            encoded = edit.add_audio_format(source, 15, n, [48], format_code_extension=13, bit_depths=[depth])
            wire = encoded.cta.audio_data_block[0].raw
            assert wire == bytes([120 + (n - 1) % 8 + 128 * ((n - 1) // 8 % 2),
                                  4 + 128 * ((n - 1) // 16), 104 + 2 ** bit])
            assert encoded.cta.audio_data_block[0].max_channels == n
    for level in range(8):
        if level < 6:
            encoded = edit.add_audio_format(source, 15, None, [48], format_code_extension=11, level=level)
            assert encoded.cta.audio_data_block[0].raw == bytes([120 + level, 4, 88])
        else:
            rejected("level", edit.add_audio_format, source, 15, None, [48], format_code_extension=11, level=level)
    # Reduced TV and AVR examples. These pairs share a synthetic CTA header.
    # Different third bytes remain independent even under the same ELD name.
    for pair in ("26 5f 7e 07 5f 7e 01", "26 5f 7e 03 5f 7e 01"):
        original = sink(hx(pair))
        first, second = original.cta.audio_data_block
        assert [first.format_flags, second.format_flags] == [hx(pair)[3], 1]
        out = edit.set_audio_format(original, 0, sample_rates_khz=[48])
        assert out.raw == document(cta(hx(pair)[:2] + b"\x04" + hx(pair)[3:]))
    for ext in set(range(32)) - extensions:
        rejected("extension", edit.add_audio_format, source, 15, 2, [48], format_code_extension=ext)
        unknown = document(cta(STEREO, bytes([35, 121, 4, ext << 3])))
        rejected("unsupported CTA audio", validate_export, source.raw, unknown)
        validate_candidate(unknown, unknown)
        check_descriptor(parse_edid(unknown), 0, bytes([121, 4, ext << 3]))
    for raw, reason in (("01 04 01", "format 0"), ("89 07 01", "reserved"), ("09 87 01", "reserved"),
                        ("09 07 81", "reserved"), ("71 07 08", "reserved"), ("79 04 60", "reserved"),
                        ("79 04 70", "reserved"), ("ff 80 69", "sample rate"), ("ff 84 68", "bit depth")):
        rejected(reason, validate_export, source.raw, document(cta(STEREO, b"\x23" + hx(raw))))


def check_alternatives():
    source = sink(STEREO)
    for _ in range(10):
        source = edit.add_audio_format(source, 1, 8, [48], bit_depths=[16])
    extra = edit.add_audio_format(source, 1, 2, [192], bit_depths=[24])
    assert extra.raw == document(cta(STEREO, b"\x3e" + hx("0f 04 01") * 10, hx("23 09 40 04")))
    validate_export(source.raw, extra.raw)
    moved = edit.move_audio_format(extra, 10, 0)
    assert moved.cta.audio_data_block[0].raw == hx("09 40 04")
    validate_candidate(extra.raw, moved.raw)
    assert edit.remove_audio_format(extra, 10).raw == source.raw
    # Two distinct profiles cannot imply support for their Cartesian product.
    combined = edit.set_audio_format(extra, 10, channels=8)
    rejected("Audio format 1", validate_candidate, extra.raw, combined.raw)
    for ext, flags, wire in ((4, {"frame_length_960": True}, "79 04 22"),
                             (5, {"frame_length_1024": True}, "79 04 2c"),
                             (6, {"system_h": True}, "79 04 31"),
                             (8, {"explicit_mps": True}, "79 04 41"),
                             (10, {"explicit_mps": True}, "79 04 51"),
                             (11, {"low_complexity": True, "baseline": True}, "78 04 5b")):
        encoded = edit.add_audio_format(sink(), 15, None if ext == 11 else 2, [48],
                                        format_code_extension=ext, codec_flags=flags)
        sad, = encoded.cta.audio_data_block
        assert sad.raw == hx(wire) and all(sad.codec_flags[k] for k in flags)


def check_speakers():
    positions = rows("speakers")
    assert [int(r["bit"]) for r in positions] == list(range(24))
    for key, mask in (("sadb_i", 0x7FFBF), ("sadb_7", 0xFBF), ("sadb_decoder_j", 0x7F), ("spm", 0x7FFBF)):
        assert sum(int(r[key]) << int(r["bit"]) for r in positions) == mask
    assert [r["decoder_field"] for r in positions if r["sadb_decoder_j"] == "1"] == [
        "fl_fr", "lfe", "fc", "ls_rs", "bc", "flc_frc", "bl_br",
    ]
    # CTA-861.7 Table 80 has its own field order. Do not substitute the
    # decoder's newer names or apply the SADB deprecations to room speakers.
    assert [r["field"] for r in positions if r["sadb_7"] == "1"] == [
        "fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "flw_frw", "tpfl_tpfr", "tpc", "tpfc", "ls_rs",
    ]
    assert [int(r["bit"]) for r in positions if r["sadb_i"] != r["sadb_7"]] == list(range(12, 19))
    for bit in range(12, 19):
        mask = 1 << bit
        assert positions[bit]["spm"] == "1"
        old = sink(b"\x83" + mask.to_bytes(3, "little"))
        retained = edit.set_speaker_allocation(old, fl_fr=True)
        assert retained.raw == document(cta(b"\x83" + (mask | 1).to_bytes(3, "little")))
        assert any("deprecated speaker" in s for s in observations(retained))
    ids = sorted(int(i) for r in positions for i in r["ids"].split())
    assert ids == list(range(28))
    assert set(SPEAKER_IDS) == {*ids, 31}
    source = sink()
    rejected("Speaker Allocation", edit.add_audio_format, source, 1, 3, [48], bit_depths=[16])
    for row in positions:
        bit = int(row["bit"])
        mask = 1 << bit
        raw = mask.to_bytes(3, "little")
        wire = b"\x83" + raw
        doc = sink(wire)
        warnings = observations(doc)
        assert f"0x{mask:06X}" in format_speaker_allocation(doc)["Speakers"]
        assert any("deprecated speaker" in s for s in warnings) == (7 <= bit <= 19)
        assert any("Use Room Configuration" in s for s in warnings) == (7 <= bit <= 18)
        assert any("Reserved Speaker Allocation bit " in s for s in warnings) == (bit >= 20)
        assert any("bit 3 for LS/RS and bit 6 for BL/BR" in s for s in warnings) == (bit == 6)
        if row["field"]:
            assert getattr(doc.cta.speaker_allocation, row["field"])
            assert edit.set_speaker_allocation(source, **{row["field"]: True}).raw == doc.raw
        else:
            rejected("Reserved Speaker Allocation", validate_export, source.raw, doc.raw)
        if row["spm"] == "1":
            assert int(row["channels"]) == len(row["ids"].split())
            count = int(row["channels"])
            audio = bytes([35, 119 + count, 4, 105])
            result = edit.set_room_configuration(sink(audio), mask)
            assert result.raw == document(cta(audio, hx("e5 13 00") + raw))
            validate_export(source.raw, result.raw)
            assert not any("deprecated speaker" in note for note in observations(result)), bit
            if count > 1:
                smaller = edit.set_audio_format(result, 0, channels=1)
                rejected("requires 2 channels", validate_export, result.raw, smaller.raw)
        elif bit >= 19:
            rejected("Reserved Room Configuration", validate_export, source.raw,
                     document(cta(SOUND, hx("e5 13 00") + raw)))
    for name, wire in (("stereo", "01 00 00"), ("5.1", "07 08 00"), ("7.1", "0f 08 00"),
                       ("legacy-5.1", "0f 00 00"), ("legacy-7.1", "4f 00 00")):
        assert edit.set_speaker_allocation(source, layout=name).raw == document(cta(b"\x83" + hx(wire)))


def check_eld_stereo():
    # Number of ELD masks yielding each speaker count in the pinned
    # hdmi-codec table. Index zero counts requests with no matching allocation.
    for channels, expected in (
        (2, [63, 0, 65]), (4, [79, 0, 1, 32, 16]), (6, [79, 0, 1, 4, 16, 20, 8]),
        (8, [65, 0, 1, 6, 9, 11, 15, 15, 6]),
    ):
        counts = [0] * (channels + 1)
        for mask in range(128):
            choice = _asoc_allocation(mask, channels)
            counts[choice[1] if choice else 0] += 1
        assert counts == expected, (channels, counts)
    for channels in (3, 5, 7):
        assert _asoc_allocation(0, channels) == (0, 2)
        assert all(_asoc_allocation(mask, channels) is None for mask in range(1, 128))
    assert _asoc_allocation(7, 6) is None
    assert _asoc_allocation(15, 8) == (0x0B, 6)
    assert _asoc_allocation(15, 6) == (0x0B, 6)
    assert _asoc_allocation(79, 8) == (0x13, 8)
    assert _asoc_allocation(127, 8) == (0x13, 8)

    # Raspberry Pi #7603. Only the LPCM row and speaker allocation are from
    # the posted bridge path. Keep unknown upper positions untouched.
    report = sink(hx("23 09 1f 07 83 7e 03 57"))
    assert report.cta.speaker_allocation.raw_payload == hx("7e 03 57")
    assert any("reject even stereo PCM" in note for note in observations(report))
    assert edit.set_audio_format(report, 0, sample_rates_khz=[48]).raw == document(cta(
        hx("23 09 04 07 83 7e 03 57"),
    ))
    # 7.4-rc3 drm_eld.h, hdmi-codec.c. Even nonzero allocations omit FL/FR.
    # 00h and 80h both present a zero allocation to the PCM selector.
    for low in range(256):
        doc = sink(hx("23 09 07 01 83") + bytes([low, 0, 0]))
        warned = any("reject even stereo PCM" in note for note in observations(doc))
        assert warned == (low % 128 in range(2, 128, 2)), low
    # ELD loses upper positions in CTA-861.7 layouts and other extended masks.
    for bit in range(7, 19):
        for low, routing in ((7, "no six-channel PCM match"), (15, "eight-channel PCM to six positions")):
            wire = ((1 << bit) | low).to_bytes(3, "little")
            assert any(routing in note for note in observations(sink(b"\x83" + wire)))


def check_multiplicity():
    for record, reason in ((STEREO, "Duplicate CTA speaker allocation"),
                           (hx("e2 12 01"), "Duplicate CTA HDMI audio")):
        source = document(cta(record))
        rejected(reason, validate_export, source, document(cta(record), nested(record)))
    # A later duplicate cannot establish support for a wider effective first record.
    large = hx("83 0f 00 00")
    for first, last, reason in ((STEREO, large, "speaker allocation in the first block"),
                                (hx("e2 12 01"), hx("e2 12 03"), "HDMI audio streams")):
        original = document(cta(first), nested(last))
        validate_candidate(original, document(cta(first)))
        validate_export(original, document(cta(last)))
        rejected(reason, validate_candidate, original, document(cta(last)))
    # Linux visits physical CTA before DisplayID. Its helper returns the first SADB,
    # while ELD retains only the last speaker byte at offset zero.
    mixed = document(nested(large), cta(STEREO))
    rejected("speaker allocation in the first Linux block", validate_candidate, mixed, document(nested(large)))
    prior = document(nested(large, STEREO), cta(large))
    rejected("speaker allocation in Linux ELD", validate_candidate, prior, document(nested(large), cta(large)))
    duplicate_room = document(cta(SOUND, ROOM), nested(ROOM))
    rejected("single room", validate_draft, duplicate_room)
    # Repeated ADBs and split SLDBs are permitted.
    extra = document(cta(SOUND, LOCATED, hx("e3 14 20 00")), nested(hx("23 09 07 01 e3 14 21 01")))
    validate_export(sink().raw, extra)


def check_room():
    src = sink(SOUND)
    # Omitted triples must stay absent even when their initial values are known.
    short = edit.set_room_configuration(src, 1)
    assert short.raw == document(cta(SOUND, ROOM))
    room = short.cta.room_configuration
    assert room.maximum_dm is None and room.display_position is None
    # Editor behavior for an explicit scale triple. When spatial coordinates are unsupported,
    # CTA-I §7.5.15 requires the five-byte payload above.
    scales = edit.set_room_configuration(short, 1, maximum_dm=(16, 16, 8))
    assert scales.raw == document(cta(SOUND, hx("e8 13 00 01 00 00 10 10 08")))
    assert scales.cta.room_configuration.maximum_dm == (16, 16, 8)
    assert scales.cta.room_configuration.display_position is None
    validate_export(short.raw, scales.raw)
    rejected("coordinate maxima", edit.set_room_configuration, src, 1, speaker_count=2,
             has_locations=True, display_position=(0, 1, 0))
    for size in (4, 7, 9):
        payload = hx("80 01 00 00 10 10 08 00 40 00")[:size]
        truncated = bytes([0xE1 + size, 19]) + payload
        rejected("Room Configuration", validate_draft, document(cta(SOUND, truncated)))
    # The default XYZ scalars are 16/16/8 dm and initial display position 0/1/0.
    full = edit.set_room_configuration(src, 1, speaker_count=2, has_locations=True,
                                       maximum_dm=(16, 16, 8), display_position=(0, 1, 0))
    assert full.raw == document(cta(SOUND, hx("eb 13 e1 01 00 00 10 10 08 00 40 00")))
    room = full.cta.room_configuration
    assert room.speaker_mask == 1 and room.maximum_dm == (16, 16, 8) and room.display_position == (0, 1, 0)
    assert room.has_locations and room.speaker_count == 2
    pair = edit.set_speaker_locations(full, [(0, 0, True, None), (1, 1, True, None)])
    validate_export(src.raw, pair.raw)
    assert pair.cta.records[-1].payload == hx("14 20 00 21 01")
    rejected("SLD", validate_draft, full.raw)
    rejected("Clear Speaker Count", validate_export, src.raw, document(cta(SOUND, hx("e5 13 41 01 00 00"))))
    rejected("No LPCM 3D", validate_export, src.raw, document(cta(ROOM)))
    rejected("No LPCM 3D", validate_export, src.raw, document(cta(hx("e5 13 00 00 00 00"))))
    rejected("Speaker flag", validate_draft, document(cta(SOUND, hx("e5 13 21 01 00 00"))))
    for wire in ("e5 13 80 00 00 00", "e6 13 00 01 00 00 12", "ea 13 00 01 00 00 10 10 08 00 40"):
        rejected("Room Configuration", validate_draft, document(cta(SOUND, hx(wire))))
    ten = hx("e5 13 00 07 09 01")
    eight = hx("23 7f 04 69")
    enough = document(cta(STEREO, eight, ten), nested(hx("23 f9 04 69")))
    validate_export(src.raw, enough)
    rejected("requires 10 channels", validate_export, enough, document(cta(STEREO, eight, ten), nested(eight)))
    # CTA-861.7 Annex V, example 5. Use its 9.1.6 mask and nine active locations
    # with synthetic IDs. One SAD must cover all 16 channels indicated by the mask.
    room_mask = hx("e5 13 68 8f 89 01")
    locations = hx("f3 14 20 00 21 01 22 02 23 03 24 04 25 05 26 1a 27 1b 28 0c")
    exact = document(cta(STEREO, hx("23 ff 04 69"), room_mask), nested(locations))
    validate_export(src.raw, exact)
    for code in (0xF8, 0xFE):  # Nine and fifteen channels.
        short = document(cta(STEREO, bytes([35, code, 4, 105]), room_mask), nested(locations))
        for check in (validate_export, validate_candidate):
            rejected("requires 16 channels", check, exact, short)
    # The old RLC/RRC bit aliases the BL/BR pair.
    validate_export(src.raw, edit.set_room_configuration(src, 0x48).raw)


def check_locations():
    source = sink(SOUND, LOCATED)
    display_only = document(cta(SOUND, hx("eb 13 80 01 00 00 10 10 08 00 40 00")))
    rejected("display position requires speaker locations", validate_draft, display_only)
    for sid in range(32):
        raw = (0, sid, True, None)
        if sid >= 28:
            rejected("speaker ID", edit.set_speaker_locations, source, [raw])
            continue
        entry = edit.set_speaker_locations(source, [raw])
        assert entry.cta.records[-1].payload == bytes([20, 32, sid])
        assert entry.cta.speaker_locations[0].speaker_id == sid
    for n in range(-128, 128):
        xyz = n / 64, -1 / 64, 1
        entry = edit.set_speaker_locations(source, [(31, 31, True, xyz), (0, 1, True, None)])
        assert entry.cta.records[-1].payload == bytes([20, 127, 31, n & 255, 255, 64, 32, 1])
        speaker = entry.cta.speaker_locations[0]
        assert (speaker.channel, speaker.speaker_id, speaker.active, speaker.position) == (31, 31, True, xyz)
    for invalid in (-2.015625, 2, 0.1):
        rejected("coordinates", edit.set_speaker_locations, source, [(0, 1, True, (0, invalid, 1))])
    for invalid, why in (("e5 14 20 00 21 1c", "Reserved speaker ID"),
                         ("e5 14 20 00 21 1f", "requires coordinates"),
                         ("e5 14 20 00 21 00", "must be unique"),
                         ("e5 14 a0 00 21 01", "Reserved speaker location"),
                         ("e5 14 20 00 21 21", "Reserved speaker location")):
        target = document(cta(SOUND, LOCATED, hx(invalid)))
        validate_draft(target)
        rejected(why, validate_export, sink().raw, target)
        validate_candidate(target, target)
    for invalid, why in (("e5 14 20 00 20 01", "unique"), ("e3 14 20 00", "unique"),
                         ("e5 14 60 00 00 00", "Truncated"), ("e1 14", "Empty Speaker Location")):
        rejected(why, validate_draft, document(cta(SOUND, LOCATED, hx(invalid))))
    first = cta(SOUND, LOCATED, hx("e6 14 60 1f c0 40 00"))
    pair = document(first, nested(hx("e6 14 61 1f 40 40 00")))
    validate_export(sink().raw, pair)
    repeated = document(first, nested(hx("e6 14 61 1f c0 40 00")))
    rejected("cannot share coordinates", validate_export, pair, repeated)
    # 32 active speakers across six records in two CTA blocks. Different
    # coordinates identify the otherwise unnamed speakers independently.
    slices = []
    for start in range(0, 32, 6):
        body = b"".join(bytes([96 + n, 31, n, 0, 0]) for n in range(start, min(32, start + 6)))
        slices.append(bytes([225 + len(body), 20]) + body)
    large = document(cta(STEREO, hx("23 ff 84 69 e8 13 7f 00 00 00 10 10 08"), *slices[:3]),
                     cta(*slices[3:]))
    validate_export(sink().raw, large)
    assert parse_edid(large).cta.room_configuration.speaker_count == 32


def _check_hdmi_fields(source):
    # edid-decode 910ce5d9 cta_hdmi_speaker_map, PB1 bit 0 first. The editor rejects bit 6 on export.
    fields = (
        "FL FR", "LFE1", "FC", "BL BR", "BC", "FLC FRC", "", "FLW FRW",
        "TpFL TpFR", "TpC", "TpFC", "LS RS", "LFE2", "TpBC", "SiL SiR", "TpSiL TpSiR",
        "TpBL TpBR", "BtFC", "BtFL BtFR", "TpLS TpRS", "LSd RSd", "", "", "",
    )
    # EP 2629540 B1 Tables 50, 76 and 52. Table 76 gives explicit bits for 22.2.
    # Match identities from ITU-R BS.2159-4 Type B, SMPTE 2036-2 and IEC 62574 ed. 1.
    type_b = {"FL", "FR", "FC", "LFE1", "LS", "RS", "BL", "BR", "TpFL", "TpFR", "LFE2", "TpBC"}
    uhd = {
        "FL", "FR", "FC", "LFE1", "BL", "BR", "FLC", "FRC", "BC", "LFE2", "SiL", "SiR",
        "TpFL", "TpFR", "TpFC", "TpC", "TpBL", "TpBR", "TpSiL", "TpSiR", "TpBC", "BtFC", "BtFL", "BtFR",
    }
    full = uhd | {"FLW", "FRW", "LS", "RS", "LSd", "RSd", "TpLS", "TpRS"}
    for speakers, count, expected in ((type_b, 12, 0x00390F), (uhd, 24, 0x07F73F), (full, 32, 0x1FFFBF)):
        mask = sum(1 << bit for bit, group in enumerate(fields) if group and set(group.split()) <= speakers)
        assert mask == expected and len(speakers) == count
        assert {name for bit, group in enumerate(fields) if mask & (1 << bit) for name in group.split()} == speakers

    vector = hx("eb 12 00 01 01 0b 04 05 0f 39 00 10")

    def refuse(index, value, reason):
        raw = vector[:index] + bytes([value]) + vector[index + 1:]
        rejected(reason, validate_export, source.raw, document(cta(raw)))

    # A one-bit mask checks byte order during inspection only. For rejection, alter a full valid allocation.
    assert len(fields) == 24 and {i for i, group in enumerate(fields) if not group} == {6, 21, 22, 23}
    for bit, group in enumerate(fields):
        isolated = vector[:8] + (1 << bit).to_bytes(3, "little") + vector[11:]
        assert sink(isolated).cta.hdmi_audio.speaker_mask == 1 << bit
        if not group:
            index = 8 + bit // 8
            refuse(index, vector[index] | (1 << (bit % 8)), "speaker mask")
    refuse(8, 14, "speaker mask")  # The editor requires the front pair.
    for value in range(16):
        if value not in (1, 9):
            refuse(4, value, "format_code")
        if value not in (1, 2, 3):
            refuse(11, value << 4, "layout")
    for index, reserved, reason in ((2, 0xF8, "reserved"), (3, 0xF8, "reserved"), (4, 0xF0, "format_code"),
                                    (5, 0xE0, "reserved"), (6, 0x80, "reserved"), (7, 0xF8, "reserved"),
                                    (11, 0x0F, "layout")):
        for bit in range(8):
            if reserved & (1 << bit):
                refuse(index, vector[index] | (1 << bit), reason)

    # The editor encodes each maximum as channels minus one. Use the largest full allocation.
    for code, flags, rate, rate_mask in ((1, 1, 48, 4), (9, 0, 44.1, 2)):
        for bit, frequency in enumerate(RATES):
            wire = vector[:4] + bytes([code, 11, 1 << bit, flags]) + vector[8:]
            assert sink(wire).cta.hdmi_audio.descriptors[0].sample_rates_khz == [frequency]
        # One Bit Audio has an opaque format byte instead of the three LPCM depth bits.
        for bit in range(3 if code == 1 else 8):
            wire = vector[:4] + bytes([code, 11, rate_mask, 1 << bit]) + vector[8:]
            item = sink(wire).cta.hdmi_audio.descriptors[0]
            assert item.format_flags == 1 << bit
            assert item.bit_depths == ([DEPTHS[bit]] if code == 1 else [])
        for channels in range(1, 33):
            wire = vector[:4] + bytes([code, channels - 1, rate_mask, flags]) + hx("bf ff 1f 30")
            if channels < 9:
                rejected("channels", validate_export, source.raw, document(cta(wire)))
                continue
            entry = (code, channels, [rate], flags)
            edited = edit.set_hdmi_audio(source, 1, descriptors=[entry], speaker_mask=0x1FFFBF, layout=3)
            assert edited.raw == document(cta(wire))
            assert edited.cta.hdmi_audio.descriptors[0].max_channels == channels
            validate_export(source.raw, edited.raw)


def check_hdmi():
    # TCL5655, CTA offset 33, identical in linuxhw cff7fe4d44 and the current transcription.
    # Keep both rows readable despite the contradictory single-stream header.
    wire = hx("ef 12 04 02 01 0b 03 01 01 0b 03 01 0f 00 00 10")
    for carrier in (cta, nested):
        raw = document(carrier(wire))
        sample = parse_edid(raw)
        row, = sample.cta.records if carrier is cta else sample.displayid.nested_cta_records
        audio = row.decoded
        assert row.error and "non-mixed" in row.error and any("non-mixed" in w for w in observations(sample))
        assert audio.max_streams == 1 and audio.non_mixed and (audio.speaker_mask, audio.layout) == (15, 1)
        assert [(s.format_code, s.max_channels, s.sample_rates_khz, s.bit_depths) for s in audio.descriptors] == [
            (1, 12, [32, 44.1], [16]), (1, 12, [32, 44.1], [16]),
        ]
        assert sample.raw == raw
        rejected("non-mixed", validate_draft, raw)
        for check in (validate_export, validate_candidate):
            rejected("non-mixed", check, document(cta()), raw)

    source = sink()
    _check_hdmi_fields(source)
    table = rows("hdmi")
    assert len(table) == 10
    for r in table:
        opts = {"non_mixed": bool(int(r["non_mixed"]))}
        if r["code"]:
            desc = (int(r["code"]), int(r["channels"]), list(map(float, r["rates"].split())), int(r["flags"]))
            opts.update(descriptors=[desc], speaker_mask=int(r["speaker_mask"], 16), layout=int(r["layout"]))
        streams = int(r["streams"])
        written = edit.set_hdmi_audio(source, streams, **opts)
        assert written.raw == document(cta(hx(r["wire"]))), r
        audio = written.cta.hdmi_audio
        assert any("deprecated HDMI 3D audio" in w for w in observations(written)) == bool(r["code"])
        assert (audio.max_streams, audio.non_mixed) == (streams, opts["non_mixed"])
        if r["code"]:
            item, = audio.descriptors
            assert (item.format_code, item.max_channels, item.sample_rates_khz, item.format_flags) == desc
            assert audio.speaker_mask == opts["speaker_mask"] and audio.layout == opts["layout"]
            assert edit.set_hdmi_audio(written, streams, non_mixed=opts["non_mixed"]).raw == written.raw
        else:
            assert audio.descriptors == [] and audio.speaker_mask is None and audio.layout is None
        validate_export(source.raw, written.raw)
        validate_candidate(written.raw, written.raw)
    # The editor limits each legacy descriptor to the selected layout's channel count.
    # It permits smaller counts and does not require all speakers to be present.
    reason = "HDMI 3D speaker layout"
    for layout, limit, mask in ((1, 12, 0x390F), (2, 24, 0x07F73F), (3, 32, 0x1FFFBF)):
        allocation = mask.to_bytes(3, "little") + bytes([layout << 4])
        for code, flags, rate, rate_mask in ((1, 1, 48, 4), (9, 0, 44.1, 2)):
            exact = edit.set_hdmi_audio(source, 1, descriptors=[(code, limit, [rate], flags)],
                                        speaker_mask=mask, layout=layout)
            wire = hx("eb 12 00 01") + bytes([code, limit - 1, rate_mask, flags]) + allocation
            assert exact.raw == document(cta(wire))
            validate_export(source.raw, exact.raw)
            smaller = edit.set_hdmi_audio(source, 1, descriptors=[(code, 12, [rate], flags)],
                                          speaker_mask=mask, layout=layout)
            validate_candidate(exact.raw, smaller.raw)
            if limit == 32:
                continue
            # A valid first entry cannot hide the impossible second one.
            entries = [(code, limit, [rate], flags), (code, limit + 1, [rate], flags)]
            rejected(reason, edit.set_hdmi_audio, source, 1, descriptors=entries, speaker_mask=mask, layout=layout)
            over = hx("ef 12 00 02") + wire[4:8] + bytes([code, limit, rate_mask, flags]) + allocation
            inherited = sink(over)
            assert inherited.cta.hdmi_audio.descriptors[1].max_channels == limit + 1
            validate_draft(inherited.raw)
            for check in (validate_export, validate_candidate):
                rejected(reason, check, exact.raw, inherited.raw)
            unrelated = set_cta_header(inherited, underscan=True)
            assert unrelated.raw == document(cta(over, flags=0xC0))
            validate_export(inherited.raw, unrelated.raw)
            validate_candidate(inherited.raw, unrelated.raw)
            validate_export(inherited.raw, exact.raw)
    older = sink(hx("e3 12 01 00"))
    assert not any("deprecated HDMI 3D audio" in w for w in observations(older))
    assert edit.set_hdmi_audio(older, 4).raw == document(cta(hx("e3 12 03 00")))
    for count in range(1, 7):
        body = hx("01 0b 04 05") * count
        wire = bytes([231 + 4 * count, 18, 0, count]) + body + hx("0f 39 00 10")
        record = edit.set_hdmi_audio(source, 1, descriptors=[(1, 12, [48], 5)] * count,
                                     speaker_mask=0x390F, layout=1)
        assert record.raw == document(cta(wire))
        assert edit.set_hdmi_audio(record, 2, descriptors=[]).raw == older.raw
    for wire, reason in (("e2 12 04", "non-mixed"), ("e3 12 01 01", "count"),
                         ("e3 12 01 07", "count"), ("e1 12", "header")):
        rejected(reason, validate_draft, document(cta(hx(wire))))
    for audio, required, reason in ((hx("23 4d 02 00"), STEREO, "One Bit Audio requires"),
                                    (SOUND, ROOM, "LPCM 3D audio requires")):
        validate_export(source.raw, document(cta(audio)))
        rejected(reason, validate_export, document(cta(HDMI)), document(cta(HDMI, audio)))
        validate_export(document(cta(HDMI)), document(cta(HDMI, audio, required)))


def check_descriptor(doc, pos, raw):
    # Reserved SADs have no typed rewrite. An unrelated header edit must
    # preserve the descriptor exactly, including otherwise unassigned bits.
    code = raw[0] >> 3 & 15
    if not code or (code == 15 and raw[2] >> 3 not in AUDIO_EXTENSION_NAMES):
        rejected("extension" if code else "format_code", edit.set_audio_format, doc, pos)
        changed = set_cta_header(doc, underscan=not bool(doc.cta.raw[3] & 128))
        assert changed.cta.audio_data_block[pos].raw == raw
    else:
        assert edit.set_audio_format(doc, pos).raw == doc.raw


def check_capture(path):
    # Optional local confirmation. Keep the EDID, its identity and hashes out
    # of the evidence directory and out of the normal report.
    original = path.read_bytes()
    doc = parse_edid(original)
    assert doc.raw == original
    validate_export(original, original)
    validate_candidate(original, original)
    descriptors = 0
    for index in range(1, len(original) // 128):
        block = original[128 * index:128 * (index + 1)]
        if block[:2] != b"\x02\x03":
            continue
        parsed = parse_cta_block(block)
        assert parsed.basic_audio == bool(block[3] & 64)
        offset = 4
        sads = []
        while offset < block[2]:
            tag, length = divmod(block[offset], 32)
            payload = block[offset + 1:offset + 1 + length]
            assert offset + 1 + length <= block[2]
            if tag in (1, 4) or (tag == 7 and payload[0] in (17, 18, 19, 20)):
                assert parsed.basic_audio
            if tag == 1:
                assert length in range(3, 31, 3)
                sads.extend(payload[k:k + 3] for k in range(0, length, 3))
            if tag == 4:
                assert parsed.speaker_allocation.raw_payload == payload
            offset += length + 1
        assert sads == [s.raw for s in parsed.audio_data_block]
        for pos, raw in enumerate(sads):
            check_descriptor(doc.with_extension(index), pos, raw)
            assert parsed.audio_data_block[pos].sample_rates_khz == [
                rate for bit, rate in enumerate(RATES) if raw[1] & (1 << bit)
            ]
            descriptors += 1
    assert descriptors and path.read_bytes() == original


checks = (check_basic, check_sads, check_alternatives, check_speakers, check_eld_stereo,
          check_multiplicity, check_room, check_locations, check_hdmi)
for check in checks:
    try:
        check()
    except (AssertionError, ValueError) as exc:
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        errors.append(f"{check.__name__} line {frame.tb_lineno}: {type(exc).__name__} {exc}")
if errors:
    raise SystemExit("\n".join(errors))
for capture in sys.argv[2:]:
    check_capture(Path(capture))
print("Audio checks passed. Basic Audio, 28 SAD vectors, all 32 channel counts, "
      "24 speaker bits, 32 speaker IDs, 256 coordinate values and 10 HDMI audio vectors.")
if sys.argv[2:]:
    print(f"Verified {len(sys.argv) - 2} read-only capture round trips.")
