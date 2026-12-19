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

from edid_wizard.diagnostics import observations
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
    for ext in set(range(32)) - extensions:
        rejected("extension", edit.add_audio_format, source, 15, 2, [48], format_code_extension=ext)
        unknown = document(cta(STEREO, bytes([35, 121, 4, ext << 3])))
        rejected("unsupported CTA audio", validate_export, source.raw, unknown)
        validate_candidate(unknown, unknown)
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
        assert any("deprecated speaker" in s for s in warnings) == (row["sadb_decoder_j"] == "0")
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
            if count > 1:
                smaller = edit.set_audio_format(result, 0, channels=1)
                rejected("requires 2 channels", validate_export, result.raw, smaller.raw)
        elif bit >= 19:
            rejected("Reserved Room Configuration", validate_export, source.raw,
                     document(cta(SOUND, hx("e5 13 00") + raw)))
    for name, wire in (("stereo", "01 00 00"), ("5.1", "07 08 00"), ("7.1", "0f 08 00"),
                       ("legacy-5.1", "0f 00 00"), ("legacy-7.1", "4f 00 00")):
        assert edit.set_speaker_allocation(source, layout=name).raw == document(cta(b"\x83" + hx(wire)))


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


def check_hdmi():
    source = sink()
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
    vector = hx("eb 12 00 01 01 0b 04 05 0f 39 00 10")
    for index, value, reason in ((2, 8, "reserved"), (3, 9, "reserved"), (4, 2, "format_code"),
                                 (5, 7, "channels"), (5, 32, "reserved"), (6, 132, "reserved"),
                                 (7, 13, "reserved"), (8, 14, "speaker mask"), (8, 65, "speaker mask"),
                                 (10, 32, "speaker mask"), (11, 0, "layout"), (11, 17, "layout"), (11, 64, "layout")):
        raw = vector[:index] + bytes([value]) + vector[index + 1:]
        rejected(reason, validate_export, source.raw, document(cta(raw)))
    for audio, required, reason in ((hx("23 4d 02 00"), STEREO, "One Bit Audio requires"),
                                    (SOUND, ROOM, "LPCM 3D audio requires")):
        validate_export(source.raw, document(cta(audio)))
        rejected(reason, validate_export, document(cta(HDMI)), document(cta(HDMI, audio)))
        validate_export(document(cta(HDMI)), document(cta(HDMI, audio, required)))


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
            assert edit.set_audio_format(doc.with_extension(index), pos).raw == original
            assert parsed.audio_data_block[pos].sample_rates_khz == [
                rate for bit, rate in enumerate(RATES) if raw[1] & (1 << bit)
            ]
            descriptors += 1
    assert descriptors and path.read_bytes() == original


checks = (check_basic, check_sads, check_alternatives, check_speakers, check_multiplicity,
          check_room, check_locations, check_hdmi)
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
