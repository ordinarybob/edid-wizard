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
    # Match the published Appendix A example 1 payload sum using our own serial number.
    sample = replace(blob, 12, b"\xf1")
    assert sum(sample[:127]) % 256 == 0x66 and sample[127] == 0x9A
    assert read.parse_base_block(sample).serial_number == 0xABCDEFF1
    try:
        read.parse_base_block(sample[:127] + b"\x0b")
    except ValueError as exc:
        assert "stored=0x0B" in str(exc) and "computed=0x9A" in str(exc), exc
    else:
        raise AssertionError("Accepted the sample checksum with a nonzero block sum")
    for revision in range(5):
        parsed = read.parse_base_block(base(revision))
        assert (parsed.edid_version, parsed.edid_revision) == (1, revision)
    rejects(validated_document, replace(blob, 18, b"\x02\0"))
    # Public X.Org EDID records from Debian #589373, #503447 and #630728, in revision order.
    captures = (
        ("SEC", 0x4845, 0xF9, bytes.fromhex(
            "00ffffffffffff004ca345480000000000120100802115780a0ae59757548b27"
            "225054000000010101010101010101010101010101018f1b0082502022301030"
            "13004bcf100000190000000f0000000000000000002387026401000000fe0053"
            "414d53554e470a2020202020000000fe004c544e3135344154313046303100f9"
        )),
        ("SAM", 0x1C73, 0x2B, bytes.fromhex(
            "00ffffffffffff004c2d731c00000000180701012d1c1552e80d99a057479826"
            "10484cfffe0045596159818001010101010101010101f91520f830581f202040"
            "13000bc81000001eea24006041002830306013000bc81000001e302a00985100"
            "2a40307013000bc81000001e000000fd0032a01e450b000a202020202020002b"
        )),
        ("LPL", 0xA105, 0x1D, bytes.fromhex(
            "00ffffffffffff00320c05a10000000000110102802517780a1c859a59528d28"
            "245054000000010101010101010101010101010101019525a04051840c304020"
            "13006fe610000019000000000000000000000000000000000000000000fe004c"
            "475068696c6970734c43440a000000fe004c503137315750342d544c5032001d"
        )),
    )
    for rev, (manufacturer, model, checksum, raw) in enumerate(captures):
        assert len(raw) == 128 and not sum(raw) % 256 and raw[126:] == bytes((0, checksum))
        doc = parse_edid(raw)
        assert (doc.base.edid_version, doc.base.edid_revision) == (1, rev)
        assert (doc.base.manufacturer_id, doc.base.model_code) == (manufacturer, model)
        assert serialize(doc) == raw
    # A synthetic v2 header in the historical SiS layout. A valid 256-byte sum does not make it a 1.x pair.
    v2 = bytearray(256)
    v2[:8] = bytes.fromhex("20 6b5a 1b49 02 cf07")
    v2[0x41] = 3
    v2[0x76:0x7A] = bytes.fromhex("0004 0003")
    v2[-1] = -sum(v2) % 256
    rejects(validated_document, bytes(v2))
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
    from edid_wizard.format import format_base_features

    for revision in (0, 1, 2):
        for code in (0x80, 0x81):
            doc = parse_edid(base(revision, inp=code))
            assert format_base_features(doc)["Video Input"] == f"digital (input byte 0x{code:02X})"
            assert doc.base.features.video_input.dfp_compatible is None
            rejects(edit.set_base_features, doc, dfp_compatible=True)
            rejects(edit.set_base_features, doc, gamma_unspecified=True)
            unspecified = replace(doc.raw, 23, bytes([255]))
            for source in (doc.raw, unspecified):
                changed = edit.set_base_features(parse_edid(source), manufacture_week=11)
                assert changed.raw == replace(source, 16, bytes([11]))
                validate_export(source, changed.raw)
                validate_candidate(source, changed.raw)
            for validate in (validate_export, validate_candidate):
                rejects(validate, doc.raw, unspecified)
                validate(unspecified, unspecified)
                validate(unspecified, doc.raw)
            validate_candidate(doc.raw, doc.raw)
            for mask in (1, 2, 64):
                other = base(revision, inp=code ^ mask)
                validate_export(doc.raw, other)
                try:
                    validate_candidate(doc.raw, other)
                except ValueError as exc:
                    assert "digital input byte before EDID 1.3" in str(exc), exc
                else:
                    raise AssertionError("Changed opaque digital input accepted for activation")
    sink = parse_edid(base())
    old = parse_edid(base(3))
    assert old.base.features.video_input.dfp_compatible
    assert format_base_features(old)["Video Input"] == "digital, DFP compatible"
    assert format_base_features(sink)["Video Input"].endswith("DVI")
    assert old.base.features.preferred_timing_present and not old.base.features.preferred_timing_native
    assert sink.base.features.preferred_timing_native
    # Reserved depth is not evidence for more than the existing
    # undefined-depth policy. Keep independent repairs possible.
    reserved = base(4, inp=0xF1)
    for validate in (validate_export, validate_candidate):
        for code in range(8):
            proposal = base(4, inp=0x81 | (code << 4))
            if 3 <= code < 7:
                rejects(validate, reserved, proposal)
            else:
                validate(reserved, proposal)
        validate(base(4, inp=0xF7), base(4, inp=0xF0))
        rejects(validate, base(4, inp=0xF7), base(4, inp=0xF8))
    digital, analog = (replace(base(4, inp=value), 24, bytes([10])) for value in (0x81, 0x70))
    validate_export(digital, analog)
    rejects(validate_candidate, digital, analog)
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
        if n != 255:
            assert edit.set_base_features(sink, gamma=f.gamma).raw == replace(sink.raw, 23, bytes([n]))
    # A2 §3.6.3 and Verification Guide Tables 3-13 and 3-14 include 00h although A2 Table 3.13 starts at 01h.
    assert edit.set_base_features(sink, gamma=1.0).raw == replace(sink.raw, 23, b"\0")
    empty = base(count=1) + CTA
    rejects(validate_export, empty, replace(empty, 23, b"\xff"))
    curve = set_display_transfer(parse_edid(empty), 0, [3, 13, 23, 33, 43, 53, 63, 1023]).raw
    validate_export(curve, replace(curve, 23, b"\xff"))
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
    # Release A1 §3.10 and A2 Table 3.20. Inspect all four physical slots.
    for rev in (3, 4):
        original = base(rev)
        assert original[54:90] == DTD + NAME and original[90:95] == b"\0\0\0\xfd\0"
        assert original[108:126] == DUMMY
        first, *rest = parse_edid(original).base.descriptors
        assert first == read._parse_detailed_timing(DTD)
        assert [item.raw for item in rest] == [original[pos : pos + 18] for pos in (72, 90, 108)]
        for test in (validate_export, validate_candidate):
            test(original, original)
            rejects(test, original, replace(original, 54, NAME + DTD))
            rejects(test, original, replace(original, 54, DUMMY))
            rejects(test, original, replace(original, 108, DTD))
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
    # E-DDC 1.3 Table 2-4 uses these segment/offset pairs for a base and four extensions.
    # Check assembly independently of how a driver performs the I²C or AUX transactions.
    addresses = ((0, 0), (0, 128), (1, 0), (1, 128), (2, 0))
    first_five = base(4, 4) + full[128:640]
    chunks = physical_blocks(first_five)
    for i, (segment, offset) in enumerate(addresses):
        start = 256 * segment + offset
        assert chunks[i] == first_five[start : start + 128]
    # E-DDC 1.3 §2.2.5 and Figure 2-1. Check through the second half of segment 7Fh.
    assert len(full) == 32 * 1024 and len(blocks) == 256
    for segment in range(128):
        page = full[256 * segment : 256 * (segment + 1)]
        assert blocks[2 * segment] == page[:128], segment
        assert blocks[2 * segment + 1] == page[128:], segment
        if segment:
            assert page[2] == 2 * segment
        assert page[130] == 2 * segment + 1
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
    tags = {int(row["tag_hex"], 16): row for row in rows("tags")}
    assert len(tags) == len(rows("tags"))
    historical = {tag: r["a1_historical"] for tag, r in tags.items() if r["a1_historical"] != "unlisted"}
    assert historical == {
        0x01: "LCD timing", 0x02: "Additional timing type 2", 0x20: "EDID 2.0 extension",
        0x30: "Color information type 0", 0x40: "DVI features", 0x50: "Touch screen",
        0xF0: "Block map", 0xFF: "Manufacturer",
    }
    assigned = {tag: (r["a2_partial"], EXTENSIONS.get(tag)) for tag, r in tags.items() if r["a2_partial"] != "unlisted"}
    assert assigned == {
        0x02: ("CEA-861", "CTA-861"), 0x10: ("Video timing block", "VTB-EXT"),
        0x40: ("Display information", "DI-EXT"), 0x50: ("Localized strings", "LS-EXT"),
        0x60: ("Digital packet video link", "DPVL-EXT"), 0xF0: ("Block map", "Block map"),
        0xFF: ("Manufacturer", "Manufacturer extension"),
    }
    for entry in tags.values():
        if entry["handling"] == "preserve":
            extension = block(bytes([int(entry["tag_hex"], 16), 1, 7]))
            doc = parse_edid(base(count=1) + extension)
            assert doc.extension(1).raw == extension and serialize(doc) == base(count=1) + extension
    # A future or unknown DPVL format remains opaque. Distinct bytes expose shifts or truncation.
    opaque = block(b"\x60\1" + bytes(range(1, 126)))
    doc = parse_edid(base(count=1) + opaque)
    assert doc.extension(1).decoded is None and serialize(edit.set_monitor_name(doc, "Panel B"))[128:] == opaque
    rejects(validate_export, base(), doc.raw)
    rejects(validate_candidate, base(), doc.raw)


def dpvl():
    # DPVL v1 Tables 5-1 to 5-14. Panel and buffer dimensions use different axis orders.
    data = bytes.fromhex(
        "60 10 10 02  9f05 ff09 4b32  2c01 32456a  03 ff0f ff07 7549 0c "
        "000000bf  13 02 03 ff04 ff09 08  0629 03"
    )
    assert len(data) == 0x26
    # Table 3-2 spans picoseconds through seconds. FFh indicates an open interval with polling recommended.
    delays = bytes([1, 33, 105, 178, 254]) + bytes(16) + b"\xff"
    extension = block(data + delays)
    original = base(count=1) + extension
    doc = parse_edid(original)
    entry = doc.extension(1)
    assert entry.error is None, entry.error
    info = entry.decoded
    assert info is not None and info.level == 2
    assert (info.version, info.protocol_version) == (0x10, 0x10)
    assert (info.native_width, info.native_height) == (2560, 1440)
    assert (info.min_refresh_hz, info.max_refresh_hz) == (50, 75)
    assert info.transmission_rate == 300 and info.porches == (3, 2, 4, 40, 48, 80)
    assert (info.buffer_width, info.buffer_height, info.control_mask) == (4096, 2048, 3)
    assert (info.color_formats, info.rgb_bits, info.mono_bits) == (4, (10, 8, 6), 12)
    assert info.packet_mask == 0xBF and info.scaling_flags == 0x13
    assert (info.max_expansion, info.max_shrinkage) == (3, 4)
    assert (info.max_input_width, info.max_output_width) == (1280, 2560)
    assert (info.transparency_bits, info.gamma_bits, info.misc_flags) == (8, (10, 8, 6), 3)
    assert bytes(info.delay_indices) == delays
    assert info.delays_ps == (46, 1000, 1_000_000, 1_100_000_000, 1_600_000_000_000) + (0,) * 16 + (None,)
    rejects(parse_dpvl_block, extension[:-1] + bytes([extension[-1] ^ 1]))
    renamed = edit.set_monitor_name(doc, "Panel B")
    assert serialize(renamed)[128:] == extension
    validate_export(original, renamed.raw)
    validate_candidate(original, renamed.raw)
    # Native and transmission information never adds an ordinary raster mode.
    claimed = inventory(doc)
    claimed.require_complete()
    assert claimed.modes == inventory(parse_edid(base())).modes
    # An otherwise valid change to the panel capability still lacks hardware evidence.
    changed = replace(original, 128 + 8, b"\x50")
    assert parse_edid(changed).extension(1).decoded.max_refresh_hz == 80
    rejects(validate_export, original, changed)
    rejects(validate_candidate, original, changed)

    # Level 0 and Level 1. Frequency zero means unavailable, including on a 1.3 base.
    for level in (0, 1):
        basic = bytearray(data[:0x17])
        basic[3] = level
        basic[8:10] = b"\0\0"
        row = parse_edid(base(3, count=1) + block(basic)).extension(1)
        assert row.error is None and row.decoded.level == level
        assert row.decoded.min_refresh_hz is None and row.decoded.max_refresh_hz is None
        assert row.decoded.packet_mask == 0
        rejects(parse_dpvl_block, replace(extension, 3, bytes([level])))

    for pos, invalid in (
        (1, "00"), (2, "00"), (3, "03"), (4, "0000"), (6, "0000"), (8, "ff"), (9, "ff"), (9, "4c"),
        (0x0C, "33"), (0x0D, "65"), (0x0E, "0a"), (0x0F, "20"),
        (0x10, "0000"), (0x12, "0000"), (0x15, "c9"), (0x16, "11"),
        (0x17, "01"), (0x18, "01"), (0x19, "01"), (0x1B, "04"), (0x22, "20"), (0x24, "80"),
        (0x23, "11"), (0x25, "04"), (0x3C, "01"), (0x7E, "01"),
    ):
        broken = replace(original, 128 + pos, bytes.fromhex(invalid))
        inspected = parse_edid(broken)
        row = inspected.extension(1)
        assert row.decoded is None and row.error, (pos, invalid)
        assert serialize(inspected) == broken
        rejects(validate_export, original, broken)
        rejects(validate_candidate, original, broken)


def vtb():
    from edid_wizard.diagnostics import observations

    # VTB table 2-7 supplies a fallback while F8 rejects the unsupported
    # preference. Check both printed DMT codes and valid alternatives.
    for prefix in ("c1 18", "0c 28"):
        for last, effective in ((0x68, 60), (0x28, 60), (0x62, 85)):
            triple = bytes.fromhex(prefix) + bytes([last])
            extension = block(bytes.fromhex("1001010100") + DTD + triple)
            doc = parse_edid(base(count=1, standard=BASE_ST) + extension)
            assert doc.extension(1).decoded.cvt_timings[0].preferred_rate == effective
            notes = [w for w in observations(doc) if "VTB fallback" in w]
            assert len(notes) == int(last == 0x68)
            if notes:
                assert triple.hex(" ").upper() in notes[0] and "85 Hz" in notes[0] and "60 Hz" in notes[0]
                row = doc.extension(1).decoded.cvt_timings[0]
                assert row.unsupported_preference == 85
                keep = (row.v_active, row.aspect_ratio, 85, [60], False)
                other = (768, "16:9", 60, [60], False)
                updated = edit.set_cvt_timings(doc, [other, keep], target="vtb")
                assert vtb_sections(updated.extension(1).raw)[1] == (bytes.fromhex("7f1428"), triple)
                assert edit.set_cvt_timings(updated, [keep], target="vtb").raw == doc.raw
                rejects(edit.set_cvt_timings, doc, [keep, keep], target="vtb")
                changed = (row.v_active + 2, row.aspect_ratio, 85, [60], False)
                rejects(edit.set_cvt_timings, doc, [changed], target="vtb")
                rejects(edit.set_cvt_timings, doc, [keep])
                repaired = edit.set_cvt_timings(doc, [(row.v_active, row.aspect_ratio, 60, [60], False)], target="vtb")
                assert repaired.extension(1).raw[23:26] == triple[:2] + b"\x28"
                rejects(edit.set_cvt_timings, repaired, [keep], target="vtb")
            assert doc.extension(1).raw[23:26] == triple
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
    # Table 3.7. Country 203 puts a one at bit 15 in the same octet as the language.
    for wire, country, language in (
        ("00000000", 0, ""), ("00658000", 203, ""), ("000015c7", 0, "ENG"), ("006595c7", 203, "ENG"),
    ):
        table = b"\x0b\0" + bytes.fromhex(wire) + b"\0\0\x02S1"
        row = parse_localized_block(block(header + table)).tables[0]
        assert (row.country, row.language) == (country, language)
        assert (row.manufacturer, row.model, row.serial) == ("", "", "S1")
    for wire in ("40000000", "80000000", "000015c0", "000015db"):
        rejects(parse_localized_block, block(header + neutral[:2] + bytes.fromhex(wire) + neutral[6:]))
    for counts in ("00 04 02 53 31", "00 00 03 53 31", "00 00 01 53 31"):
        rejects(parse_localized_block, block(header + neutral[:6] + bytes.fromhex(counts)))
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
    analog = block(b"\x40\1")
    info = parse_displayinfo_block(analog)
    assert not info.parse_warnings and (info.min_clock_mhz, info.max_clock_mhz, info.crossover_mhz) == (None,) * 3
    assert parse_displayinfo_block(replace(analog, 9, b"\1")).parse_warnings
    single = block(bytes.fromhex("400102 00000000 00 24 fe feff ffff"))
    for rev in (3, 4):
        info = parse_displayinfo_block(single, base=read.parse_base_block(base(rev)))
        assert not info.parse_warnings
        assert (info.min_clock_mhz, info.max_clock_mhz, info.crossover_mhz) == (254, 65534, None)
    for field, legacy in (("01 0100 ffff", False), ("19 7000 0000", True), ("01 a500 ffff", False)):
        info = parse_displayinfo_block(replace(single, 9, bytes.fromhex(field)))
        assert not info.parse_warnings and info.crossover_mhz is None
        assert digital_zero_crossover(info.raw) == legacy
    assert not digital_zero_crossover(analog)
    assert parse_displayinfo_block(replace(single, 2, bytes.fromhex("05 00000000 00 24 01 a500 a500"))).parse_warnings
    source = base(count=1) + replace(single, 9, b"\1")
    zero = source[:128] + replace(single, 12, bytes(2))
    validate_export(zero, zero)
    validate_export(zero, source)
    rejects(validate_export, source, zero)
    for offset, field in ((9, b"\0"), (10, b"\xff\xff"), (12, b"\1\0"), (8, b"\x48")):
        assert parse_displayinfo_block(replace(single, offset, field)).parse_warnings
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
    assert (device.interface_type, device.interface_value) == (9, 4)
    assert (device.interface_version, device.interface_release, device.content_protection) == (1, 2, 1)
    assert (device.min_clock_mhz, device.max_clock_mhz, device.audio_delay_ms) == (25, 600, 6)
    assert (device.native_width_code + 1, device.native_height_code + 1) == (1920, 1080)
    assert (device.interface_bit_depth, device.display_bit_depth, device.aspect_ratio) == (10, 8, 1.78)
    assert (device.white_to_black, device.response_time_ms) == (True, 11)
    assert (device.overscan_horizontal_percent, device.overscan_vertical_percent) == (3, 2)
    rejects(parse_display_device, data[:-1])
    rejects(parse_display_device, data + b"\0")
    doc = parse_edid(base(count=1) + block(b"\2\3\x24\0\xff\2" + data))
    for low, high, width, height, wire in (
        (0, 0, 0, 0, "0000 0000 0000"), (0, 0, 2560, 1600, "0000 000a 4006"),
        (63, 63, 1, 256, "fc3f 0100 0001"), (63, 1023, 0x1234, 0x4567, "ffff 3412 6745"),
    ):
        new = set_display_device(
            doc, min_clock_mhz=low, max_clock_mhz=high, native_width_code=width, native_height_code=height,
        )
        assert new.raw == replace(doc.raw, 137, bytes.fromhex(wire))
        parsed = parse_display_device(new.raw[134:164])
        assert (parsed.min_clock_mhz, parsed.max_clock_mhz) == (low, high)
        assert (parsed.native_width_code, parsed.native_height_code) == (width, height)
    for code in range(256):
        body = bytearray(data)
        body[16] = body[19] = body[28] = body[29] = code
        parsed = parse_display_device(bytes(body))
        expected = None if code == 0 else 2 * (code - 128 if code >= 128 else -code)
        assert parsed.audio_delay_ms == expected
        assert (parsed.interface_bit_depth, parsed.display_bit_depth) == (code // 16 + 1, code % 16 + 1)
        assert (parsed.white_to_black, parsed.response_time_ms) == (code >= 128, code % 128)
        assert (parsed.overscan_horizontal_percent, parsed.overscan_vertical_percent) == divmod(code, 16)
    new = set_display_device(
        doc, interface_bit_depth=1, display_bit_depth=16, white_to_black=False, response_time_ms=127,
        overscan_horizontal_percent=15, overscan_vertical_percent=0,
    )
    assert new.raw == replace(replace(doc.raw, 153, b"\x0f"), 162, b"\x7f\xf0")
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
    # Appendix B places count 2 in 17h. The next byte belongs to primary 4.
    for n in (1, 2):
        new = set_display_device(doc, additional_primaries=pairs[:n])
        assert new.raw[155] == n and new.raw[156] == 0
        assert parse_display_device(new.raw[134:164]).additional_primaries == pairs[:n]
    # DTCDB 1.0 Table 1-1. The first level uses six bits. Subsequent steps may be zero or as large as 255.
    for channel in range(4):
        for n in (7, 15, 31):
            wire = bytes([channel * 64 + 63]) + bytes(n - 5) + bytes([255, 255, 255, 65])
            points = [63] * (n - 4) + [318, 573, 828, 893, 1023]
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
    # F1 (reserved) does not establish the E1 (16 bpc) capability.
    # The accepted 6 and 8 bpc repairs are exercised separately above.
    if probe["id"] == "depth":
        assert (invalid, valid) == (bytes([0xF1]), bytes([0xE1]))
        for test in (validate_export, validate_candidate):
            rejects(test, bad, good)
        return
    # Replacing an inverted lower limit would expand the hardware claim.
    if probe["id"] in ("range-v-inverted", "range-h-inverted"):
        return
    try:
        validate_export(bad, good)
    except ValueError as exc:
        yield f"{probe['id']} corrected export rejected with {exc}"


def delivery():
    # A2 errata §1.1 distinguishes an explicit timing from a new timing inferred from the range.
    # Preserve an existing 60 Hz preferred DTD above the listed 55 Hz ceiling on a name edit.
    restricted = replace(base(support=0), 96, b"\x37")
    named = edit.set_monitor_name(parse_edid(restricted), "Panel B")
    assert named.raw[54:72] == DTD and named.raw[96] == 55
    validate_candidate(restricted, named.raw)
    # The editor separately guards against creating a new conflict by lowering a range limit.
    rejects(validate_candidate, base(support=0), restricted)
    # Table 3.27. At about 48 kHz, the 40 kHz breakpoint selects M (bytes 14–15).
    # With the default M=600 the signal is unchanged. M=300 changes the blanking.
    doc = parse_edid(base())
    default = _gtf(1024, 768, 60, None, drm=False)
    for wire, differs in (
        ("00 14 50 5802 80 28", False), ("00 14 50 2c01 80 28", True), ("00 28 50 2c01 80 28", False),
    ):
        data = bytes.fromhex(wire)
        new = edit.set_display_range_limits(doc, timing_support=2, formula_data=data)
        assert new.raw[100:108] == b"\2" + data and new.base.features.continuous_frequency
        curve = new.base.display_range_limits.formula_data
        assert curve == data
        for drm in (False, True):
            assert (_gtf(1024, 768, 60, curve, drm=drm).h_total != default.h_total) == differs
    # Preserve all six little-endian F9 coefficients across a separate descriptor edit.
    words = bytes.fromhex("3412 ab89 01ff ef02 0000 efcd")
    doc = parse_edid(base(last=descriptor(0xF9, b"\3" + words)))
    edited = edit.set_monitor_name(doc, "Panel B")
    codes = tuple(int.from_bytes(edited.raw[i : i + 2], "little") for i in range(114, 126, 2))
    assert codes == (0x1234, 0x89AB, 0xFF01, 0x02EF, 0, 0xCDEF)
    assert edited.base.descriptors[3].dcm_coefficients == ((4660, -30293), (-255, 751), (0, -12817))
    # DCM v1 pp.11–12. Round the example first. The editor accepts coefficients in hundredth steps.
    coefficients = (5.359428, 11.41368, 18.5743, 33.4178, -0.2095, 10.2213)
    names = ("red_a3", "red_a2", "green_a3", "green_a2", "blue_a3", "blue_a2")
    values = {k: round(v * 100) / 100 for k, v in zip(names, coefficients, strict=True)}
    wire = bytes.fromhex("00 00 00 f9 00 03 18 02 75 04 41 07 0e 0d eb ff fe 03")
    # DCM §1 targets E-EDID A1. A2 later includes the same v3 assignment in Table 3.34.
    for revision in (3, 4):
        sample = edit.set_display_color_management(parse_edid(base(revision)), 3, **values)
        assert sample.raw == base(revision, last=wire)
        assert sample.base.descriptors[3].dcm_coefficients == ((536, 1141), (1857, 3342), (-21, 1022))
        limits = edit.set_display_color_management(sample, 3, **dict(values, red_a3=-327.68, red_a2=327.67))
        assert limits.raw[114:118] == bytes.fromhex("00 80 ff 7f")
        assert limits.base.descriptors[3].dcm_coefficients[0] == (-32768, 32767)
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
    for run in (identity, features, timings, descriptors, vtb, localized, displayinfo, cta_vesa, dddb, maps, dpvl,
                delivery):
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

    from edid_wizard._implicit import _gtf
    from edid_wizard._invariants import validate_complete_edid
    from edid_wizard.layout import EXTENSIONS, physical_blocks, vtb_sections
    from edid_wizard.modifier import base as edit
    from edid_wizard.modifier import serialize
    from edid_wizard.modifier._cta_vesa import set_display_device, set_display_transfer
    from edid_wizard.modifier.blocks import set_block_map
    from edid_wizard.modifier.localized import set_localized_strings
    from edid_wizard.parser import base as read
    from edid_wizard.parser import parse_dpvl_block, parse_edid
    from edid_wizard.parser._cta_vesa import parse_display_device, parse_display_transfer
    from edid_wizard.parser.displayinfo import digital_zero_crossover, parse_displayinfo_block
    from edid_wizard.parser.localized import parse_localized_block, validate_localized
    from edid_wizard.signals import inventory
    from edid_wizard.validation import validate_candidate, validate_export, validated_document

    sys.exit(main())
