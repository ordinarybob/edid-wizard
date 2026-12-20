"""Run the EDID wire probes against the supplied source checkout. No device access."""

from __future__ import annotations

import csv
import itertools
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def rejects(test, *args, **kwargs):
    try:
        test(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError(f"{test.__name__} accepted a reserved value")


def block(payload):
    if len(payload) > 127:
        raise ValueError("Block payload exceeds 127 bytes")
    return payload.ljust(127, b"\0") + bytes([-sum(payload) % 256])


def descriptor(tag, body=b"", flags=0):
    if len(body) > 13:
        raise ValueError("Descriptor body exceeds 13 bytes")
    return b"\0\0\0" + bytes([tag, flags]) + body.ljust(13, b"\0")


def reference():
    fields = bytearray()
    for field in rows("fields"):
        assert int(field["offset"]) == len(fields)
        value = bytes.fromhex(field["wire_hex"])
        assert len(value) == int(field["size"])
        fields.extend(value)
    assert len(fields) == 128 and sum(fields) % 256 == 0
    return bytes(fields)


REFERENCE = reference()
DTD = REFERENCE[54:72]
NAME = REFERENCE[72:90]
DUMMY = REFERENCE[108:126]
CTA = block(bytes.fromhex("02030400"))
BASE_ST = bytes.fromhex("3140 4540 6140 614f 714f 8140 8180 9500")


def base(revision=4, count=0, last=DUMMY, *, standard=b"\1\1" * 8, support=None, inp=0x81):
    # One test sink. Build all checksums without calling application code.
    if support is None:
        support = 1 if revision == 4 else 0
    features = 3 if (revision == 4 and support != 1) or support == 2 else 2
    limits = descriptor(0xFD, bytes([48, 95, 30, 130, 27, support]) + b"\n      ")
    payload = (
        REFERENCE[:19]
        + bytes([revision, inp])
        + REFERENCE[21:24]
        + bytes([features])
        + REFERENCE[25:38]
        + standard
        + DTD
        + NAME
        + limits
        + last
        + bytes([count])
    )
    assert len(payload) == 127
    return block(payload)


def replace(blob, offset, field):
    part, pos = divmod(offset, 128)
    start = part * 128
    payload = bytearray(blob[start : start + 127])
    if pos + len(field) > 127 or len(payload) != 127:
        raise ValueError("Probe crosses a checksum")
    payload[pos : pos + len(field)] = field
    return blob[:start] + block(payload) + blob[start + 128 :]


def case(kind, revision=4):
    if kind == "analog":
        return base(revision, inp=7)
    if kind == "gtf":
        return base(revision, support=0)
    if kind == "gtf2":
        return replace(base(revision, support=2), 101, bytes.fromhex("00285058028028"))
    if kind == "cvt":
        return replace(base(revision, support=4), 101, bytes.fromhex("1101404038003c"))
    tail = {
        "base": DUMMY,
        "text": descriptor(0xFE, b"Probe\n       "),
        "serial": descriptor(0xFF, b"SN3\n         "),
        "fa": descriptor(0xFA, bytes.fromhex("8180") + b"\1\1" * 5 + b"\n"),
        "fb": descriptor(0xFB, bytes.fromhex("0102505478 0000000000 0a2020")),
        "f9": descriptor(0xF9, bytes.fromhex("03010002000300040005000600")),
        "f8": descriptor(0xF8, bytes.fromhex("017f1828")),
        "f7": descriptor(0xF7, bytes.fromhex("0a80")),
        "vendor": descriptor(0x0F, b"payload"),
    }[kind]
    return base(revision, last=tail)


def identity():
    blob = base()
    assert blob == REFERENCE
    sink = parse_edid(blob)
    b = sink.base
    assert serialize(sink) == blob
    assert (b.manufacturer_id, b.model_code, b.serial_number) == ("ZZZ", 0x491B, 0xABCDEF90)
    assert (b.features.manufacture_week, b.features.manufacture_year) == (2, 2023)
    assert edit.set_manufacturer_id(sink, "ABC").raw == replace(blob, 8, b"\x04\x43")
    for pos in range(8):
        rejects(read.parse_base_block, replace(blob, pos, bytes([255 ^ blob[pos]])))
    for truncated in (blob[:-1], blob + b"\0", blob[:127] + bytes([blob[127] ^ 1])):
        rejects(read.parse_base_block, truncated)
    for revision in range(5):
        parsed = read.parse_base_block(base(revision))
        assert (parsed.edid_version, parsed.edid_revision) == (1, revision)
    rejects(validated_document, replace(blob, 18, b"\x02\0"))
    rejects(validated_document, replace(blob, 18, b"\1\5"))
    for rev, limit in ((3, 53), (4, 54)):
        doc = parse_edid(base(rev))
        assert edit.set_base_features(doc, manufacture_week=limit).raw[16] == limit
        rejects(edit.set_base_features, doc, manufacture_week=limit + 1)
    for year in (2006, 2245):
        item = edit.set_base_features(sink, model_year=year)
        assert item.raw == replace(blob, 16, bytes([255, year - 1990]))
        assert item.base.features.model_year == year and item.base.features.manufacture_week is None
    for year in (2005, 2246):
        rejects(edit.set_base_features, sink, model_year=year)


def features():
    sink = parse_edid(base())
    old = parse_edid(base(3))
    assert old.base.features.video_input.dfp_compatible
    assert old.base.features.preferred_timing_present and not old.base.features.preferred_timing_native
    assert sink.base.features.preferred_timing_native
    for depth, bits in enumerate((0, 6, 8, 10, 12, 14, 16)):
        for code, name in enumerate((None, "DVI", "HDMI-a", "HDMI-b", "MDDI", "DisplayPort")):
            d = edit.set_base_features(sink, digital_bit_depth=depth, digital_interface=code)
            assert d.raw == replace(sink.raw, 20, bytes([128 + 16 * depth + code]))
            v = d.base.features.video_input
            assert (v.bit_depth, v.interface) == (bits, name)
    for raw, aspect in ((b"\x4f\0", 1.78), (b"\0\x4f", 100 / 178), (b"\1\0", 1)):
        d = edit.set_base_features(sink, aspect_ratio=aspect)
        f = d.base.features
        assert d.raw[21:23] == raw and f.aspect_ratio == aspect
        assert not f.screen_width_cm and not f.screen_height_cm
    for n in range(256):
        f = read.parse_base_block(replace(sink.raw, 23, bytes([n]))).features
        assert f.gamma == (None if n == 255 else (100 + n) / 100)
    c = read.parse_base_block(replace(sink.raw, 25, bytes.fromhex("1be4 00112233445566ff"))).chromaticity
    values = (c.red_x, c.red_y, c.green_x, c.green_y, c.blue_x, c.blue_y, c.white_x, c.white_y)
    assert tuple(x * 1024 for x in values) == (0, 69, 138, 207, 275, 342, 409, 1020)


def timings():
    for record in rows("established"):
        offset = int(record["offset"])
        mask = 1 << int(record["bit"])
        if record["record"] == "base":
            doc = parse_edid(replace(base(), 37, b"\x55"))
            updated = edit.set_established_timings(doc, [record["mode"]])
            assert updated.raw == replace(doc.raw, offset, bytes([doc.raw[offset] | mask]))
            assert updated.base.established_timings == [record["mode"]]
        else:
            code = int(record["dmt_id"])
            doc = parse_edid(base())
            updated = edit.set_established_timings_iii(doc, [code])
            body = bytearray(13)
            body[0], body[offset - 5] = 10, mask
            assert updated.raw == base(last=descriptor(0xF7, body))
            assert updated.base.established_timings_iii == [code]
    for rev in (0, 1, 2, 3, 4):
        aspects = ("1:1" if rev < 3 else "16:10", "4:3", "5:4", "16:9")
        assert read.parse_standard_timing(b"\1\1", rev) is None
        rejects(edit._standard_pair, (256, aspects[0], 61), rev)
        for width, ratio, hz in itertools.product((256, 1280, 2288), range(4), (60, 123)):
            pair = bytes([width // 8 - 31, 64 * ratio + hz - 60])
            t = read.parse_standard_timing(pair, rev)
            expected = (width, aspects[ratio], hz)
            assert (t.h_active, t.aspect_ratio, t.refresh_rate) == expected
            assert edit._standard_pair(expected, rev) == pair
    d = read.parse_base_block(base()).detailed_timings[0]
    assert (d.pixel_clock_khz, d.h_active, d.h_blanking, d.v_active, d.v_blanking) == (148500, 1920, 280, 1080, 45)
    assert (d.h_front_porch, d.h_sync_width, d.v_front_porch, d.v_sync_width) == (88, 44, 4, 5)
    assert (d.h_image_size_mm, d.v_image_size_mm) == (520, 290)
    for f in range(256):
        d = read._parse_detailed_timing(DTD[:17] + bytes([f]))
        mode = f // 8 % 4
        assert d.interlaced == (f >= 128) and d.sync_type == mode
        assert d.stereo_mode == 2 * (f // 32 % 4) + f % 2
        assert d.h_sync_positive == (bool(f & 2) if mode >= 2 else None)
        assert d.v_sync_positive == (bool(f & 4) if mode == 3 else None)
        assert d.serrated == (bool(f & 4) if mode != 3 else None)
        assert d.sync_on_green == (not f & 2 if mode < 2 else None)


def descriptors():
    doc = parse_edid(base())
    for tag, write in ((0xFC, edit.set_monitor_name), (0xFE, edit.set_display_text), (0xFF, edit.set_monitor_serial)):
        for value in (b"Ab9", b"ABCDEFGHIJKLM"):
            d = write(doc, value.decode(), create=True)
            expected = value if len(value) == 13 else (value + b"\n").ljust(13, b" ")
            start = 72 if tag == 0xFC else 108
            assert d.raw == replace(doc.raw, start, descriptor(tag, expected))
        rejects(write, doc, "01234567890123", create=True)
    for kind in ("fb", "f9", "vendor"):
        original = case(kind)
        changed = edit.set_monitor_name(parse_edid(original), "Test")
        assert changed.raw[108:126] == original[108:126]
    for bits in range(256):
        row = descriptor(0xFD, bytes.fromhex("010201020a010a202020202020"), bits)
        if bits in (0, 2, 3, 8, 10, 11, 12, 14, 15):
            r = read.parse_range_limits(row, 4)
            observed = (r.min_v_rate_hz, r.max_v_rate_hz, r.min_h_rate_khz, r.max_h_rate_khz)
            shifts = tuple(255 * (bits // 2**n % 2) for n in range(4))
            assert observed == tuple(a + b for a, b in zip((1, 2, 1, 2), shifts, strict=True))
        else:
            rejects(read.parse_range_limits, row, 4)
        if bits:
            rejects(read.parse_range_limits, row, 3)
    changed = edit.set_display_range_limits(
        doc,
        max_v_rate_hz=256,
        max_h_rate_khz=510,
        max_pixel_clock_mhz=165.25,
        timing_support=4,
        formula_data=bytes.fromhex("1101404038003c"),
    )
    assert changed.raw[90:108].hex() == "000000fd0a30011eff1104114d404038003c"
    assert changed.base.display_range_limits.max_pixel_clock_mhz == 165.25
    edge = edit.set_display_range_limits(changed, max_pixel_clock_mhz=160.25)
    assert edge.raw[99:103].hex() == "1104119d"
    validate_export(changed.raw, edge.raw)
    assert changed.base.features.continuous_frequency
    for height, aspect, code in ((768, "16:10", "7f1828"), (768, "15:9", "7f1c28"), (1080, "16:9", "1b2428")):
        t = read.parse_cvt_timing(bytes.fromhex(code))
        assert (t.v_active, t.aspect_ratio, t.preferred_rate, t.rates) == (height, aspect, 60, [60])
        assert edit._cvt_code((height, aspect, 60, [60], False), False).hex() == code
    assert read.parse_cvt_timing(b"\0\0\0") is None
    rejects(edit._cvt_code, (514, "16:9", 60, [60], False), False)
    rejects(read.parse_cvt_timing, bytes.fromhex("7f1824"))


def mapped(revision, count, slots):
    data = [CTA] * count
    for i in sorted(slots, reverse=True):
        data[i - 1] = block(b"\xf0" + bytes(row[0] for row in data[i : i + 126]))
    return base(revision, count) + b"".join(data)


def maps():
    for record in rows("maps"):
        rev, count = int(record["revision"]), int(record["count"])
        slots = [int(x) for x in record["maps"].split()]
        payload = mapped(rev, count, slots)
        for test in (validate_export, validate_candidate):
            try:
                if record["new_layout"] == "accept":
                    test(base(rev), payload)
                else:
                    rejects(test, base(rev), payload)
            except (ValueError, AssertionError) as exc:
                yield f"{record['id']} {test.__name__} {exc}"
    raw = mapped(4, 129, (1, 128))
    for i in (129, 254, 128 * 128 + 1, 128 * 128 + 2):
        rejects(validate_complete_edid, replace(raw, i, b"\x10"))
    rejects(validate_complete_edid, replace(raw, 126, b"\x80"))
    assert set_block_map(parse_edid(mapped(4, 127, ())), True).raw == raw
    assert set_block_map(parse_edid(raw), False).raw == mapped(4, 127, ())
    bad = mapped(3, 2, ())
    validate_export(bad, mapped(3, 3, (1,)))
    # A hardware dump with a pre-existing omission stays inspectable.
    assert serialize(parse_edid(bad)) == bad
    full = base(4, 255) + b"".join(block(bytes([255, 1, n])) for n in range(1, 256))
    blocks = physical_blocks(full)
    # DisplayPort 2.0 §2.12.5.1 and E-DDC 1.2 §§2.2.5–6. Check the assembled bytes only.
    assert len(full) == 32 * 1024 and len(blocks) == 256
    for segment in range(128):
        page = full[256 * segment : 256 * (segment + 1)]
        assert blocks[2 * segment] == page[:128], segment
        assert blocks[2 * segment + 1] == page[128:], segment
    rejects(validate_complete_edid, full + CTA)
    # Linux DRM 06bb2e5c. Segment zero repeated in slot 2. The count and all
    # three checksums remain valid, but an extension cannot be a base EDID.
    first = base(count=2)
    repeated = first + CTA + first
    assert all(sum(b) % 256 == 0 for b in physical_blocks(repeated))
    inspected = parse_edid(repeated)
    assert serialize(inspected) == repeated
    assert any("Another base EDID" in w and "Extension 2 " in w for w in inspected.parse_warnings)
    rejects(validate_complete_edid, repeated)
    rejects(validate_export, base(), repeated)
    rejects(validate_candidate, base(), repeated)
    for entry in rows("tags"):
        if entry["handling"] == "preserve":
            extension = block(bytes([int(entry["tag_hex"], 16), 1, 7]))
            doc = parse_edid(base(count=1) + extension)
            assert doc.extension(1).raw == extension and serialize(doc) == base(count=1) + extension


def vtb():
    for a, b, c in ((6, 0, 7), (0, 40, 1), (0, 0, 61), (1, 1, 1)):
        payload = bytes([16, 1, a, b, c]) + DTD * a + bytes.fromhex("7f1828") * b + b"\x81\x80" * c
        decoded = read.parse_vtb_block(block(payload))
        got = (decoded.detailed_timings, decoded.cvt_timings, decoded.standard_timings)
        assert tuple(map(len, got)) == (a, b, c)
        assert b"".join(itertools.chain.from_iterable(vtb_sections(block(payload)))) == payload[5:]
    for invalid in (
        "1001070000",
        "1001002900",
        "100100003e",
        "1001060008",
        "100100000001",
        "1001010000",
        "1001000100",
        "10010000010101",
        "1002000000",
    ):
        rejects(read.parse_vtb_block, block(bytes.fromhex(invalid)))
    assert read.parse_cvt_timing(bytes.fromhex("7f1824"), vtb=True).preferred_rate == 75
    assert read.parse_cvt_timing(bytes.fromhex("001428"), vtb=True).v_active == 514
    rejects(read.parse_cvt_timing, bytes.fromhex("7f1c28"), vtb=True)
    extension = block(bytes.fromhex("1001000001 8180"))
    validated_document(base(count=1, standard=BASE_ST) + extension)
    rejects(validated_document, base(count=1) + extension)
    rejects(validated_document, base(2, 1, standard=BASE_ST) + extension)
    pairs = block(bytes.fromhex("1001000002 8100 7140"))
    for revision in (3, 4):
        doc = validated_document(base(revision, count=1, standard=BASE_ST) + pairs)
        modes = [m.signal for m in inventory(doc).modes if m.source == "VTB standard"]
        assert [(s.pixel_clock_khz, s.h_total, s.v_total) for s in modes] == [(83500, 1680, 831), (81624, 1520, 895)]


def localized():
    header = b"\x50\1\0\x41\2"
    neutral = bytes.fromhex("0b0000000000 02c3a9 00 00")
    # CAN 124 in the upper 15 bits, ENG in the lower 15 bits.
    code = ((124 << 15) | (5 << 10) | (14 << 5) | 7).to_bytes(4, "big")
    utf16 = b"\x0f\1" + code + bytes.fromhex("04fffe4100 020042 00")
    utf32 = b"\x15\2" + code + bytes.fromhex("080000feff00000041 0400000042 00")
    utf32le = b"\x15\2" + code + bytes.fromhex("08fffe000041000000 0400000042 00")
    for payload, kind in ((utf16, "UTF-16BE"), (utf32, "UTF-32BE"), (utf32le, "UTF-32BE")):
        row = block(header + neutral + payload)
        result = parse_localized_block(row)
        first, second = result.tables
        assert result.unicode_version == "4.1.2" and first.manufacturer == "\N{LATIN SMALL LETTER E WITH ACUTE}"
        assert (second.language, second.country, second.encoding, second.offset) == ("ENG", 124, kind, 16)
        assert (second.manufacturer, second.model, second.serial) == ("A", "B", "")
        doc = parse_edid(base(count=1) + row)
        validate_localized(doc)
        new = set_localized_strings(doc, 1, 1, model="C")
        assert new.raw[128:144] == row[:16]
        assert new.extension(1).decoded.tables[1].model == "C"
    rejects(validated_document, base(count=1) + block(header + utf16 + neutral))
    rejects(validated_document, base(count=2) + block(header + utf16) + block(header + utf32))
    for payload in (
        b"\x7b",
        b"\x08",
        neutral + b"\0\1",
        b"\x0b\3" + neutral[2:],
        neutral[:6] + b"\x03" + neutral[7:],
        neutral[:7] + b"\xff" + neutral[8:],
    ):
        rejects(parse_localized_block, block(header + payload))


def displayinfo():
    payload = bytearray(127)
    payload[:14] = bytes.fromhex("400103 41000000 d048 19 2c01 a500")
    payload[21:26] = bytes.fromhex("60 7017 5e1a")
    payload[81] = 0x82
    for i in range(3):
        payload[82 + 15 * i : 84 + 15 * i] = bytes([i + 1, i + 30])
    result = parse_displayinfo_block(block(payload))
    assert not result.parse_warnings, result.parse_warnings
    assert (result.min_clock_mhz, result.max_clock_mhz, result.crossover_mhz) == (25, 300, 165)
    assert result.vertical_conversion_hz == 60 and result.horizontal_conversion_khz == 67.5
    depths = payload.copy()
    depths[2], depths[8] = 4, 0x49  # High-color DVI with independent channel depths.
    depths[0x1F:0x26] = bytes.fromhex("80 0a 0c 00 01 08 10")
    info = parse_displayinfo_block(block(depths))
    assert not info.parse_warnings
    assert info.dithering and info.bgr_depths == (10, 12, None) and info.component_depths == (1, 8, 16)
    for offset in range(0x20, 0x26):
        assert parse_displayinfo_block(replace(block(depths), offset, b"\x11")).parse_warnings
    assert parse_displayinfo_block(replace(block(depths), 0x1F, b"\x81")).parse_warnings
    assert [(c.channel, c.samples) for c in result.curves] == [
        ("Blue", (1, 30, 255)),
        ("Green", (2, 31, 255)),
        ("Red", (3, 32, 255)),
    ]
    for offset, data in ((9, b"\xff"), (10, b"\x18\0"), (12, b"\xff\xff"), (55, b"\1"), (81, b"\x90")):
        assert parse_displayinfo_block(replace(block(payload), offset, data)).parse_warnings
    rejects(parse_displayinfo_block, block(payload)[:-1])
    rejects(parse_displayinfo_block, replace(block(payload), 1, b"\2"))
    raw = block(b"\x40\1".ljust(81, b"\0") + b"\x6d" + bytes(range(45)))
    assert parse_displayinfo_block(raw).curves[0].samples == (*range(45), 255)
    assert parse_displayinfo_block(raw, base=read.parse_base_block(base(2))).parse_warnings


DDDB = bytes.fromhex("94 12 01 66 58 7f07 3704 4e 00 01 1b 1b 00 80 83 00 3c 97 0000 000000000000 8b 32")


def dddb():
    raw = base(count=1) + block(b"\x02\x03\x24\0\xff\x02" + DDDB)
    for probe in rows("dddb"):
        yield from compare(probe, raw, 128 + 4)


def cta_vesa():
    # DDDB offsets begin at the CTA tag, but parse_display_device starts at 02h.
    data = DDDB
    device = parse_display_device(data)
    assert (device.min_clock_mhz, device.max_clock_mhz, device.audio_delay_ms) == (25, 600, 6)
    assert (device.native_width_code + 1, device.native_height_code + 1) == (1920, 1080)
    assert (device.interface_bit_depth, device.display_bit_depth, device.aspect_ratio) == (10, 8, 1.78)
    assert (device.white_to_black, device.response_time_ms) == (True, 11)
    assert (device.overscan_horizontal_percent, device.overscan_vertical_percent) == (3, 2)
    rejects(parse_display_device, data[:-1])
    rejects(parse_display_device, data + b"\0")
    doc = parse_edid(base(count=1) + block(b"\2\3\x24\0\xff\2" + data))
    for delay, wire in ((-254, 127), (-2, 1), (0, 128), (254, 255)):
        new = set_display_device(doc, audio_delay_ms=delay)
        assert new.raw == replace(doc.raw, 128 + 4 + 18, bytes([wire]))
    assert set_display_device(doc, audio_delay_unspecified=True).raw[150] == 0
    rejects(set_display_device, doc, interface_value=3)
    rejects(set_display_device, doc, max_clock_mhz=24)
    pairs = [(1 / 1024, 2 / 1024), (3 / 1024, 0), (6 / 1024, 7 / 1024)]
    new = set_display_device(doc, additional_primaries=pairs)
    assert new.raw[154:162].hex() == "6cb3000000000101"
    assert parse_display_device(new.raw[134:164]).additional_primaries == pairs
    for channel in range(4):
        for n in (7, 15, 31):
            wire = bytes([channel * 64 + 3]) + b"\x0a" * (n - 1)
            points = [3 + i * 10 for i in range(n)] + [1023]
            obj = parse_display_transfer(wire)
            assert (obj.channel, obj.points) == (channel, points)
            updated = set_display_transfer(parse_edid(base(count=1) + CTA), channel, points)
            assert updated.raw[132 : 133 + n] == bytes([0xA0 + n]) + wire
    for n in (0, 6, 8, 14, 16, 30, 32):
        rejects(parse_display_transfer, bytes(n))
    rejects(parse_display_transfer, b"\xff" * 7)


def compare(probe, doc, start=0):
    pos = start + int(probe["offset"])
    valid, invalid = (bytes.fromhex(probe[key]) for key in ("valid_hex", "invalid_hex"))
    assert valid != invalid and len(valid) == len(invalid)
    good = replace(doc, pos, valid)
    bad = replace(good, pos, invalid)
    assert serialize(parse_edid(bad)) == bad
    for test in (validate_export, validate_candidate):
        try:
            test(good, good)
            rejects(test, good, bad)
        except (ValueError, AssertionError) as exc:
            yield f"{probe['id']} {probe['rule']} {test.__name__} {exc}"
    # Replacing an inverted lower limit would expand the hardware claim.
    if probe["id"] in ("range-v-inverted", "range-h-inverted"):
        return
    try:
        validate_export(bad, good)
    except ValueError as exc:
        yield f"{probe['id']} corrected export rejected with {exc}"


def delivery():
    for probe in rows("delivery"):
        yield from compare(probe, case(probe["fixture"], int(probe["revision"])))


def main():
    sources = {r["id"] for r in rows("sources")}
    rules = {r["id"] for r in rows("rules")}
    assert len(sources) == len(rows("sources")) and len(rules) == len(rows("rules"))
    assert all(r["source"] in sources for r in rows("rules"))
    assert all(f["rule"] in rules for f in rows("fields"))
    for table in ("established", "delivery", "dddb"):
        ids = [r.get("id", (r.get("record"), r.get("offset"), r.get("bit"))) for r in rows(table)]
        assert len(ids) == len(set(ids)) and ids
        assert all(r["rule"] in rules for r in rows(table))
    failures = []
    for run in (identity, features, timings, descriptors, vtb, localized, displayinfo, cta_vesa, dddb, maps, delivery):
        try:
            failures.extend(run() or ())
        except (AssertionError, ValueError) as exc:
            frame = exc.__traceback__
            while frame.tb_next:
                frame = frame.tb_next
            failures.append(f"{run.__name__} line {frame.tb_lineno} {exc!r}")
    pairs = len(rows("delivery")) + len(rows("dddb"))
    print(
        f"EDID probes for {len(rows('established'))} timing flags, {len(rows('maps'))} layouts, "
        f"{pairs} paired mutations and independent field checks. {len(failures)} failure(s)."
    )
    for issue in failures:
        print(issue)
    return int(bool(failures))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("Run python3 -I -B check.py SOURCE_DIR without optimization")
    root = Path(sys.argv[1]).resolve()
    if not (root / "edid_wizard" / "parser" / "base.py").is_file():
        raise SystemExit(f"Missing edid_wizard/parser/base.py under {root}")
    sys.path.insert(0, str(root))

    from edid_wizard._invariants import validate_complete_edid
    from edid_wizard.layout import physical_blocks, vtb_sections
    from edid_wizard.modifier import base as edit
    from edid_wizard.modifier import serialize
    from edid_wizard.modifier._cta_vesa import set_display_device, set_display_transfer
    from edid_wizard.modifier.blocks import set_block_map
    from edid_wizard.modifier.localized import set_localized_strings
    from edid_wizard.parser import base as read
    from edid_wizard.parser import parse_edid
    from edid_wizard.parser._cta_vesa import parse_display_device, parse_display_transfer
    from edid_wizard.parser.displayinfo import parse_displayinfo_block
    from edid_wizard.parser.localized import parse_localized_block, validate_localized
    from edid_wizard.signals import inventory
    from edid_wizard.validation import validate_candidate, validate_export, validated_document

    sys.exit(main())
