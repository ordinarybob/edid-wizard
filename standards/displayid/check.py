"""Check independent DisplayID vectors offline. No device or network access."""
from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Run python3 -I -B check.py SOURCE_DIR with assertions enabled")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard/parser/displayid.py").is_file():
    raise SystemExit("SOURCE_DIR must contain edid_wizard/parser/displayid.py")
sys.path.insert(0, str(ROOT))
from edid_wizard import modifier as edit
from edid_wizard.diagnostics import observations
from edid_wizard.format import format_displayid
from edid_wizard.layout import Record
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import parse_displayid_block, validate_displayid_record
from edid_wizard.validation import validated_document


def checksum(data):
    return bytes([(-sum(data)) & 255])


def edid(*extensions, revision=4):
    b = bytearray(127)
    b[:10] = bytes.fromhex("00ffffffffffff000443")
    b[16:25] = bytes((1, 34, 1, revision, 0x80, 53, 30, 120, 2))
    b[35] = 0x20
    b[38:54] = b"\x01\x01" * 8
    b[54:72] = bytes.fromhex("023a801871382d40582c4500fd1e1100001e")
    b[72:126] = bytes.fromhex("00000010").ljust(18, b"\0") * 3
    b[126] = len(extensions)
    assert all(len(x) == 128 for x in extensions)
    return bytes(b) + checksum(b) + b"".join(extensions)


def record(tag, data, flags=0):
    return bytes((tag, flags, len(data))) + data


def did(*records, version=0x20, use=2, count=0, area=121):
    body = b"".join(records)
    assert len(body) <= area <= 121
    section = bytes((version, area, use, count)) + body.ljust(area, b"\0")
    raw = (b"\x70" + section + checksum(section)).ljust(127, b"\0")
    return raw + checksum(raw)


def reject(function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError(f"{function.__name__} accepted a malformed case")


def headers():
    # ChromiumOS runtime_probe 63a1817 test inputs use a four-byte header.
    # Each outer checksum balances. The inner checksum after the five-byte
    # extension header rules out treating the apparent timing as usable.
    for wire, outer, residue in (
        ("7020170022001400d40a853f0bc700000000000707770000000000", 0x2A, 0x66),
        ("70201700030014b8880080ff099f00000000003f06630000000000", 0x33, 0x5D),
        ("70201d0020000300000022001400d40a853f0bc700000000000707770000000000", 0x01, 0x8F),
        ("70202b00220028000000000000000000000000000000000000000000d40a853f0bc700000000000707770000000000", 0x02, 0x8E),
    ):
        data = bytes.fromhex(wire).ljust(127, bytes(1)) + bytes([outer])
        assert sum(data) % 256 == 0 and sum(data[1:6 + data[2]]) % 256 == residue
        reject(parse_displayid_block, data)
        reject(validated_document, edid(data))
    first = did(version=0x12, use=0)
    second = did()
    more = did(use=0)
    original = parse_edid(edid())
    assert edit.add_extension(original, "displayid-1").raw == edid(first)
    assert edit.add_extension(original, "displayid-2").raw == edid(second)
    assert edit.add_extension(parse_edid(edid(second)), "displayid-2").raw == edid(second, more)
    assert validated_document(edid(first, second, more)).raw == edid(first, second, more)
    reject(validated_document, edid(second, first))
    reject(validated_document, edid(second, did(use=3)))
    reject(validated_document, edid(did(count=2), more))
    # Original 2.0 §2 permits a compact section and a first-section count in standalone data.
    # Import the same shape for compatibility. E9 pp.23–24 and 2.1 §2.1 fix both fields for EDID.
    legacy = edid(did(count=1, area=0), did(use=0, area=0))
    imported = validated_document(legacy)
    assert imported.raw == legacy
    notes = observations(imported)
    assert any("Compact DisplayID" in note for note in notes)
    assert any("Legacy DisplayID count" in note for note in notes)
    assert second[:5] == bytes.fromhex("70 20 79 02 00") and more[:5] == bytes.fromhex("70 20 79 00 00")
    assert second[-2:] == bytes.fromhex("65 90") and more[-2:] == bytes.fromhex("67 90")
    for version in (0x10, 0x11, 0x12, 0x13, 0x20, 0x21):
        raw = did(version=version, use=0, area=0)
        assert parse_displayid_block(raw).raw == raw
    for version in (0x12, 0x13, 0x20, 0x21):
        raw = edid(did(version=version, use=3))
        doc = parse_edid(raw)
        assert doc.raw == raw and doc.displayid.raw[1] == version
        warned = any("Nonstandard DisplayID header" in text for text in observations(doc))
        assert warned == (version in (0x13, 0x21))
    unknown = parse_displayid_block(did(version=0x22))
    assert unknown.parse_warnings
    assert second[-1] == 0x90
    for offset in (126, 127):
        raw = bytearray(second)
        raw[offset] ^= 1
        if offset == 126:
            raw[127] = checksum(raw[:127])[0]
        reject(parse_displayid_block, bytes(raw))
    raw = bytearray(second)
    raw[2] = 122
    raw[127] = checksum(raw[:127])[0]
    reject(parse_displayid_block, bytes(raw))


def legacy_compatibility():
    from edid_wizard.signals import displayid_slots, inventory

    # 1.3 Appendix B examples 3 and 4 retain a 10h structure and identical power sequencing data.
    power = bytes.fromhex("88 20 20 40 20 20")
    for area, inner in ((9, 0x86), (121, 0x16)):
        wire = did(record(0x0D, power), version=0x10, area=area, use=6)
        assert wire[5 + area] == inner and wire[-1] == 0x90
        assert wire[14:5 + area] == bytes(area - 9) and wire[6 + area:127] == bytes(121 - area)
        item, = parse_displayid_block(wire).data_blocks
        assert (item.offset, item.tag, item.payload) == (5, 0x0D, power)

    # A preferred base DTD and an independent, unmarked 1.x Type I descriptor.
    timing = bytes.fromhex("013a00 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    preferred_timing = timing[:3] + b"\x84" + timing[4:]
    unmarked = record(3, timing)
    marked = record(3, preferred_timing)
    # 1.3 E1 pp.3–4 corrects Type I and II lengths/counts. Only the descriptor splitter sees
    # standalone-sized payloads. A 121-byte EDID data area includes the three-byte record header.
    compact = bytes.fromhex("013a00 8c ef 44 a4 3704 2c 34")
    for tag, slot, maximum, embedded in ((3, timing, 12, 5), (4, compact, 22, 10)):
        assert tuple(displayid_slots(tag, 0, slot * maximum)) == (slot,) * maximum
        assert len(slot) * maximum <= 248 < len(slot) * (maximum + 1)
        assert len(slot) * embedded <= 118 < len(slot) * (embedded + 1)
        block = parse_displayid_block(did(record(tag, slot * embedded), version=0x12, use=3))
        assert block.data_blocks[0].payload == slot * embedded
        if tag == 4:
            # Table 4-19 prints 0Ch for descriptor two, overlapping the first.
            # The 11-byte layout in Table 4-20 implies 0Eh relative to the record.
            assert [t.offset for t in block.enumerated_timings] == [8 + 11 * n for n in range(embedded)]
        reject(validate_displayid_record, Record(5, tag, slot[:18 if tag == 3 else 10], 0), content=True)
    # Synthetic 1.3 framing controls using GRL Figs. 5, 10 and 12–14.
    # Vary the preference independently of the compact and padded section sizes.
    identity = bytes.fromhex("00 00 0c 414243 3412 01000000 12 19 00")
    for area in (0x26, 0x79):
        for preferred, descriptor in ((False, timing), (True, preferred_timing)):
            records = identity + bytes.fromhex("03 00 14") + descriptor
            section = bytes((0x12, area, 3, 0)) + records.ljust(area, b"\0")
            body = (b"\x70" + section + checksum(section)).ljust(127, b"\0")
            legacy = parse_displayid_block(body + checksum(body))
            assert [(r.tag, r.offset) for r in legacy.data_blocks] == [(0, 5), (3, 20)]
            assert legacy.product_identity.manufacturer == "ABC"
            detail, = legacy.timings
            assert detail.offset == 23 and detail.pixel_clock_khz == 148500
            assert detail.preferred is preferred
            damaged = bytearray(body)
            damaged[5 + area] ^= 1
            reject(parse_displayid_block, bytes(damaged) + checksum(damaged))
    # Tables 4-30 and 4-31 fix each width. A compatibility read retains the original bit positions.
    for tag, family, width in ((7, "dmt", 10), (8, "cta", 8)):
        supplier = parse_edid(edid(did(record(tag, b"\x09"), version=0x12)))
        assert supplier.displayid.code_lists[0].codes == [1, 4]
        assert any(f"bitmap requires {width} bytes" in m for m in supplier.displayid.parse_warnings)
        assert edit.set_displayid_codes(supplier, [1, 4], family=family, bitmap=True).raw == supplier.raw
        repaired = edit.set_displayid_codes(supplier, [4], family=family, bitmap=True)
        assert repaired.raw == edid(did(record(tag, b"\x08" + bytes(width - 1)), version=0x12))
    # Table 4-83 points to the three ASCII characters in §4.1.1.
    for vendor in (b"", b"A", b"AB", b"\xffBC", b"ABC", b"ABC\x00"):
        parsed = parse_displayid_block(did(record(0x7F, vendor), version=0x12))
        assert parsed.data_blocks[0].payload == vendor
        assert any("three-letter vendor ID" in m for m in parsed.parse_warnings) == (not vendor.startswith(b"ABC"))
    for use in range(7):
        first = did(unmarked, version=0x12, use=use)
        for last in (unmarked, marked):
            raw = edid(first, did(last, version=0x12, use=0))
            doc = parse_edid(raw)
            names = [format_displayid(doc.with_extension(i))["DID Product Type Name"] for i in (1, 2)]
            assert (names[0] == "Extension section") == (use == 0)
            assert names[1] == "Extension section"
            notes = [w for w in observations(doc) if "DisplayID 1.x" in w]
            assert sum("product type 0" in w for w in notes) == (use == 0)
            assert sum("preferred timing" in w for w in notes) == (last == unmarked)
            assert all("edid-decode" in w for w in notes)
            assert doc.raw == raw == validated_document(raw).raw
    codes = parse_edid(edid(did(record(6, b"\x52", 1), version=0x12, use=3)))
    assert not any("preferred timing" in w for w in observations(codes))

    # Compare a 1.1 header with the later 1.3 Tables 4-18 and 4-20 and edid-decode 1.32.0.
    for tag, template in ((3, timing), (4, bytes.fromhex("013a00 00 ef44a4 3704 2c34"))):
        for stereo in range(4):
            for preferred in (False, True):
                data = bytearray(template)
                data[3] |= (preferred << 7) | (stereo << 5)
                doc = parse_edid(edid(did(record(tag, bytes(data)), version=0x11, use=3)))
                detail, = [*doc.displayid.timings, *doc.displayid.enumerated_timings]
                assert doc.displayid.data_blocks[0].payload == bytes(data)
                assert detail.preferred is preferred and detail.stereo == stereo
                modes = inventory(doc)
                mode, = [m for m in modes.modes if m.block == 1]
                assert mode.displayid_stereo == stereo
                assert any("reserved stereo code" in w for w in doc.parse_warnings) == (stereo == 3)
                assert (mode in modes.supported()) == (stereo != 3)
                if stereo == 3:
                    fn = edit.set_displayid_timing if tag == 3 else edit.set_displayid_compact_timing
                    args = (doc, 0) if tag == 3 else (doc, 2, 0)
                    reject(fn, *args, preferred=not preferred)
                    repaired = fn(*args, stereo=0)
                    data[3] &= ~0x60
                    assert repaired.raw == edid(did(record(tag, bytes(data)), version=0x11, use=3))


def order():
    d = edit.add_extension(parse_edid(edid()), "displayid-2")
    d = edit.add_extension(d, "displayid-1")
    d = edit.add_extension(d, "cta")
    assert [e.tag for e in d.extensions] == [2, 0x70, 0x70]
    assert [e.raw[1] for e in d.extensions] == [3, 0x12, 0x20] and d.cta_index == 1
    # E9 p.85 and 2.1 §2.1. The fourth extension continues only the 2.0 chain.
    continued = edit.add_extension(d, "displayid-2")
    assert [e.raw[:5] for e in continued.extensions[1:]] == [
        bytes.fromhex("70 12 79 00 00"), bytes.fromhex("70 20 79 02 00"), bytes.fromhex("70 20 79 00 00"),
    ]
    assert all(e.raw[-1] == 0x90 for e in continued.extensions[1:])
    reject(edit.move_extension, d, 1, 3)
    reject(edit.move_extension, d, 2, 3)
    with_map = edit.set_block_map(d, True)
    assert with_map.extension(1).raw[:4] == bytes.fromhex("f0027070")
    changed = edit.set_displayid_product_type(with_map.with_extension(4), 5)
    assert changed.extension(3).raw == d.extension(2).raw
    assert changed.extension(4).raw == did(use=5)


def identity():
    from edid_wizard.validation import validate_candidate, validate_export

    core = bytes.fromhex("123456341278563412")
    data = core + bytes((52, 26, 4)) + b"Test"
    upper = parse_edid(edid(did(record(0x20, data))))
    identity = upper.displayid.product_identity
    assert (identity.manufacturer, identity.product_code, identity.serial_number) == ("12-34-56", 4660, 305419896)
    assert (identity.week, identity.model_year, identity.model_string) == (52, 2026, "Test")
    assert edit.set_displayid_product_identity(upper, model_string="Test").raw == upper.raw
    for values in ({"week": 53}, {"week": 54}, {"model_year": 2014}, {"model_string": "\u00e9"}):
        reject(edit.set_displayid_product_identity, upper, **values)
    for raw in (bytes((53, 25, 0)), bytes((1, 14, 0)), bytes((1, 24, 2, 195, 169))):
        section = did(record(0x20, core + raw))
        assert parse_displayid_block(section).parse_warnings
        reject(validated_document, edid(section))
    model = edit.set_displayid_product_identity(upper, week=255, model_year=2015)
    assert model.displayid.product_identity.is_model_year

    # Section 4.1 applies across sections. The original and candidates
    # share the same base timing, vendor payload and display use case.
    product = record(0x20, data)
    vendor = record(0x7E, core[:3])
    valid = edid(did(product), did(vendor, use=0))
    missing = edid(did(), did(vendor, use=0))
    late = edid(did(), did(product, vendor, use=0))
    repeated = edid(did(product), did(product, vendor, use=0))
    for check in (validate_export, validate_candidate):
        check(late, valid)
        check(repeated, valid)
        for changed in (missing, late, repeated):
            reject(check, valid, changed)


def rows(name):
    with (HERE / name).open("r", encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def timings():
    # The input octets and expected dimensions and clocks are literals, not
    # derived through any parser or timing generator under test.
    from edid_wizard.signals import displayid_signals
    cases = rows("timings.csv")
    assert {x["case"].split()[1] for x in cases if x["case"].startswith("Type ")} == {
        "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"
    }
    # Type IV uses the two upper bits to select its code family and revision 1 below.
    assert {int(x["header_hex"], 16) for x in cases if x["tag_hex"] == "06"} == {0x01, 0x41, 0x81}
    for case in cases:
        tag = int(case["tag_hex"], 16)
        version = int(case["structure_hex"], 16)
        flags = int(case["header_hex"], 16)
        raw = bytes.fromhex(case["descriptor_hex"])
        original = did(record(tag, raw, flags), version=version, use=2 if version == 0x20 else 0)
        info = parse_displayid_block(original)
        assert not info.parse_warnings, (case["case"], info.parse_warnings)
        mode, = [*info.timings, *info.enumerated_timings]
        assert mode.offset == 8 + (1 if tag == 8 else 0)
        expected = tuple(int(case[field]) for field in ("width", "height", "h_total", "v_total", "pixel_clock_khz"))
        assert (mode.h_active, mode.v_active, mode.pixel_clock_khz) == expected[:2] + expected[-1:], case["case"]
        (_, signal, code), = displayid_signals(tag, flags, raw)
        actual = (signal.width, signal.height, signal.h_total, signal.v_total, signal.pixel_clock_khz)
        assert actual == expected and not signal.interlaced, (case["case"], actual, expected)
        assert code == (int(case["code"]) if case["code"] else None)
        if tag == 0x22:
            assert mode.preferred == ((flags & 7) < 2) and mode.ycbcr420 == ((flags & 7) == 2)
            assert mode.dsc_passthrough == bool(flags & 8)
        elif tag == 0x23:
            assert mode.ycbcr420 == bool(flags & 32)
        elif tag in (0x24, 0x2A) and raw[0] & 7 == 2:
            assert mode.alternate_rate == bool(raw[0] & 16)
            if tag == 0x2A:
                assert mode.min_vblank_us == (300 if len(raw) == 8 and raw[7] & 1 else 460)
        elif tag == 0x2A and raw[0] & 7 == 3:
            assert mode.h_blank == expected[2] - expected[0]
            assert mode.min_vblank_us == {6: 460, 7: 705, 8: 300}[len(raw)]
            assert mode.early_vsync == bool(raw[0] & 8)
            if len(raw) == 8:
                # This vector interprets byte 6 bits 1:0 as the high refresh bits.
                assert mode.nominal_hz == signal.nominal_hz == 320
            notes = observations(parse_edid(edid(original)))
            affected = [w for w in notes if "eight-byte Type X" in w]
            if len(raw) == 8:
                assert len(affected) == 1 and "320 Hz" in affected[0] and "144 pixels" in affected[0]
            else:
                assert not affected
        if tag not in (7, 8):
            shorter = did(record(tag, raw[:-1], flags), version=version)
            assert parse_displayid_block(shorter).parse_warnings, case["case"]
            reject(validated_document, edid(shorter))
    # At 100 Hz and 954 active lines the blanking estimate is exactly 46.
    # The Type V implementation uses the separate CVT 1.2 floor-plus-one rule.
    from edid_wizard.signals import inventory
    for tag, wire, clocks in (
        (0x11, "10007f07b90363", (200200, 200000)),
        (0x24, "127f07b90363", (200000, 199800)),
        (0x2A, "127f07b90363", (200000, 199800)),
        (0x2A, "125505ff023a0001", (66800, 66734)),
    ):
        raw = bytes.fromhex(wire)
        row = record(tag, raw, 0x20 if len(raw) == 8 else 0)
        result = inventory(parse_edid(edid(did(row, version=0x12 if tag == 0x11 else 0x20))))
        result.require_complete()
        mode, = [m for m in result.modes if m.block == 1]
        assert tuple(s.pixel_clock_khz for s in mode.signals()) == clocks
    print(len(cases), "independent timing descriptors and bitmaps")


def blanking():
    from edid_wizard.signals import rb3_blanking
    # A direct linear increment above delta 5 would exceed the 200-pixel cap.
    for wide, base in enumerate((80, 160)):
        for delta in range(8):
            pixels = base + 8 * delta
            if wide and delta > 5:
                pixels = 152 if delta == 6 else 144
            for alternate in (0, 1):
                minimum, step = (300, 20) if alternate else (460, 35)
                for extra in range(8):
                    raw = bytes([3 | wide << 4, 127, 7, 55, 4, 59, extra << 5 | delta << 2, alternate])
                    assert rb3_blanking(raw) == (pixels, minimum + extra * step)


def nesting():
    first = record(0x81, bytes.fromhex("4110"))
    second = record(0x81, bytes.fromhex("4104"))
    opaque = record(0x66, b"\xbe\xef")
    section = did(first, opaque, second)
    info = parse_displayid_block(section)
    assert [e.offset for e in info.nested_cta_records] == [8, 18]
    assert [m.code for m in info.enumerated_timings] == [16, 4]
    changed = edit.edit_record(parse_edid(edid(section)), 1, "replace", position=0, collection_index=2,
                               wire=bytes.fromhex("411f"))
    assert changed.raw == edid(did(first, opaque, record(0x81, bytes.fromhex("411f"))))
    corrupt = did(record(0x81, bytes.fromhex("4210")), second)
    # The enclosing lengths and both checksums are valid. The nested CTA
    # record cannot consume a byte of the following DisplayID data block.
    assert parse_displayid_block(corrupt).parse_warnings
    reject(validated_document, edid(corrupt))
    assert not parse_displayid_block(did(record(0x81, b""))).parse_warnings


def revisions():
    from edid_wizard.parser.displayid import displayid_timing_issue
    from edid_wizard.signals import inventory

    descriptor = bytes.fromhex("134402847f07170157802b0037042c0003800400")
    for tag, flags in ((0x22, 3), (0x22, 8), (0x22, 0x80), (0x23, 2), (0x23, 0x20),
                       (0x23, 0xC1), (0x24, 1), (0x2A, 1), (0x2A, 0x80)):
        assert displayid_timing_issue(tag, flags)
    for flags in (0, 1, 2, 9, 10):
        assert displayid_timing_issue(0x22, flags) is None
        timing, = parse_displayid_block(did(record(0x22, descriptor, flags))).timings
        assert timing.preferred == ((flags & 7) < 2)
        assert timing.ycbcr420 == ((flags & 7) == 2) and timing.dsc_passthrough == bool(flags & 8)
    assert displayid_timing_issue(0x22, 2, cta=True) is None
    assert displayid_timing_issue(0x22, 10, cta=True)
    for flags in range(256):
        assert (displayid_timing_issue(0x2A, flags, cta=True) is None) == (flags in (0, 0x10))
    # CTA-861.7 §7.5.17.3 keeps only M=0 and M=1. DisplayID 2.1a also carries M=2.
    for extra in range(3):
        timing = bytes.fromhex("02 7f07 3704 3b 00 01")[:6 + extra]
        flags = extra << 4
        native = did(record(0x2A, timing, flags))
        row = bytes((0xE2 + len(timing), 0x2A, flags)) + timing
        body = (bytes((2, 3, 4 + len(row), 0)) + row).ljust(127, b"\0")
        cta, nested = body + checksum(body), did(record(0x81, row))
        for carrier, usable in ((native, True), (cta, extra < 2), (nested, extra < 2)):
            modes = inventory(parse_edid(edid(carrier)))
            item, = [m for m in modes.modes if m.block == 1]
            assert (item in modes.supported()) == usable
    # The reader must step past unknown bytes without changing adjacent slots.
    future = record(0x22, descriptor + b"\x35", 0x12)
    info = parse_displayid_block(did(future, record(0x22, descriptor)))
    assert [t.offset for t in info.timings] == [8, 32]
    assert info.timings[0].extra == b"\x35" and info.parse_warnings
    adaptive = bytes.fromhex("00 00 30 8f 00 00")
    assert not parse_displayid_block(did(record(0x2B, adaptive))).parse_warnings
    future_range = parse_displayid_block(did(record(0x2B, (adaptive + b"\x42") * 2, 0x10)))
    assert [row.offset for row in future_range.adaptive_sync] == [8, 15] and future_range.parse_warnings
    inspect_only = parse_displayid_block(did(record(0x22, descriptor, 3)))
    assert not inspect_only.timings and inspect_only.parse_warnings
    assert inspect_only.data_blocks[0].payload == descriptor
    malformed = did(record(0x2A, bytes(9), 0x30))
    reject(validated_document, edid(malformed))


def adaptive():
    from edid_wizard.signals import inventory
    from edid_wizard.validation import displayid_rb3_rates, validate_candidate, validate_export

    # Independent 1920 × 1080 RB3 encodings. The clock is 274657 kHz
    # with totals of 2000 × 1144 at a nominal 120 Hz.
    formula = record(0x2A, bytes.fromhex("03 7f07 3704 77"))
    detail = record(0x22, bytes.fromhex("e03004 04 7f07 4f00 0780 1f00 3704 3f00 3100 0700"), 2)
    for timing in (formula, detail):
        assert displayid_rb3_rates(inventory(parse_edid(edid(did(timing))))) == {120}
    bounds = record(0x2B, bytes.fromhex("10 00 00 00 00 00 11 00 ff ff 03 00"))
    ranges = parse_displayid_block(did(bounds)).adaptive_sync
    assert [(r.min_hz, r.max_hz) for r in ranges] == [(0, 1), (255, 1024)]
    data = bytes.fromhex("10 00 30 77 00 00")
    single = record(0x2B, data)
    created = edit.set_displayid_adaptive_sync(parse_edid(edid(did(formula))), 0, create=True, min_hz=48, max_hz=120)
    assert created.raw == edid(did(formula, single))
    # Table 4-51, note b. Preserve both unknown tails and the next record while editing a known field.
    for extra in range(1, 8):
        flags = extra << 4
        first = data + b"\xa5" * extra
        last = bytes.fromhex("11 00 32 77 00 00") + b"\x5a" * extra
        raw = edid(did(record(0x2B, first + last, flags), formula))
        doc = parse_edid(raw)
        a, b = doc.displayid.adaptive_sync
        assert (a.offset, b.offset) == (8, 14 + extra)
        assert (a.extra, b.extra) == (first[6:], last[6:])
        assert any("descriptor extension reserved" in note for note in doc.displayid.parse_warnings)
        changed = edit.set_displayid_adaptive_sync(doc, 1, min_hz=49)
        revised = first + last[:2] + b"\x31" + last[3:]
        assert changed.raw == edid(did(record(0x2B, revised, flags), formula))
        reject(validated_document, edid(did(record(0x2B, first + last[:-1], flags), formula)))
        altered = edid(did(record(0x2B, first + last[:-1] + b"\x33", flags), formula))
        for verify in (validate_export, validate_candidate):
            verify(raw, raw)
            try:
                verify(raw, altered)
            except ValueError as exc:
                assert "Adaptive-Sync trailing bytes" in str(exc), exc
            else:
                raise AssertionError(f"Accepted altered Adaptive-Sync tail of {extra} bytes")
        try:
            edit.set_displayid_adaptive_sync(doc, 1, create=True, min_hz=45, max_hz=120)
        except ValueError as exc:
            assert "Cannot create an extended Adaptive-Sync descriptor" in str(exc), exc
        else:
            raise AssertionError(f"Created a reserved {6 + extra}-byte Adaptive-Sync descriptor")
    for invalid in (
        record(0x22, bytes.fromhex("e03004 64 7f07 4f00 0780 1f00 3704 3f00 3100 0700"), 2),
        record(0x24, bytes.fromhex("62 7f07 3704 77")),
        record(0x2A, bytes.fromhex("63 7f07 3704 77")),
    ):
        raw = edid(did(invalid))
        assert not displayid_rb3_rates(inventory(parse_edid(raw)))
        for verify in (validate_export, validate_candidate):
            verify(raw, raw)
            reject(verify, edid(did()), raw)
            reject(verify, raw, edid(did(invalid, single)))
    compatible = edid(did(formula, single))
    multiple = edid(did(formula, record(0x2B, data + bytes.fromhex("11 00 32 77 00 00"))))
    missing = edid(did(single))
    lowered = edid(did(formula, record(0x2B, bytes.fromhex("10 00 30 63 00 00"))))
    duplicate = edid(did(formula, single), did(single, use=0))
    dirty = edid(did(formula, record(0x2B, bytes.fromhex("d0 00 30 77 fc 00"))))
    assert parse_edid(dirty).displayid.adaptive_sync == parse_edid(compatible).displayid.adaptive_sync
    for verify in (validate_export, validate_candidate):
        verify(compatible, compatible)
        verify(multiple, compatible)
        verify(missing, missing)
        verify(dirty, compatible)
        for changed in (missing, lowered, duplicate, dirty):
            reject(verify, compatible, changed)


def stereo_methods():
    # Literal method sub-blocks include the byte count and the method code.
    valid = (
        "02 00 00", "02 00 01", "02 01 00", "02 01 01",
        "09 02 81 42 24 18 18 24 42 81",
        "02 03 00", "02 03 03", "02 03 05",
        "03 04 03 00", "03 04 ff ff", "02 05 00", "01 ff",
    )
    for flags in (0, 0x40, 0x80, 0xC0):
        codes = bytes.fromhex("41 10 81 01") if flags & 0x40 else b""
        for method in valid:
            data = bytes.fromhex(method) + codes
            validate_displayid_record(Record(5, 0x27, data, flags), content=True)
            section = did(record(0x27, data, flags))
            assert parse_displayid_block(section).data_blocks[0].payload == data
    for method in (
        "02 00 02", "02 01 80", "08 02 81 42 24 18 18 24 42",
        "02 03 06", "02 03 07", "02 03 08", "03 04 02 ff",
        "02 05 01", "02 05 80", "01 06", "02 ff 00",
    ):
        data = bytes.fromhex(method)
        reject(validate_displayid_record, Record(5, 0x27, data, 0), content=True)
        assert parse_displayid_block(did(record(0x27, data))).data_blocks[0].payload == data


def stereo_delivery():
    from edid_wizard.validation import validate_candidate, validate_export

    # Tables 3-1 and 4-31. A method in another 2.x section is sufficient.
    method = record(0x27, bytes.fromhex("02 00 00"))
    native = (
        (0x22, 2, "e03004 04 7f07 4f00 0780 1f00 3704 3f00 3100 0700"),
        (0x24, 0, "02 7f07 3704 77"),
        (0x2A, 0, "03 7f07 3704 77"),
    )
    for tag, revision, detail in native:
        base = bytearray.fromhex(detail)
        original = edid(did(record(tag, bytes(base), revision), method))
        for code in (1, 2):
            data = base.copy()
            data[3 if tag == 0x22 else 0] |= code << 5
            timing = record(tag, bytes(data), revision)
            full = edid(did(timing, method))
            bare = edid(did(timing))
            split = edid(did(timing, count=1), did(method, use=0))
            assert any("without a stereo" in issue for issue in observations(parse_edid(bare)))
            validate_export(original, full)
            validate_candidate(full, split)
            reject(validate_export, full, bare)
            reject(validate_candidate, original, full)

    # A Type VIII timing can fall under selector 10b even though it
    # contains no stereo bits of its own. DMT 52h also appears in the base.
    coded = record(0x23, bytes.fromhex("52"))
    for selector in (0, 0x40, 0x80, 0xC0):
        table = bytes.fromhex("41 10") if selector & 0x40 else b""
        rule = record(0x27, bytes.fromhex("02 00 00") + table, selector)
        before, after = edid(did(rule)), edid(did(rule, coded))
        if selector == 0x80:
            reject(validate_candidate, before, after)
        else:
            validate_candidate(before, after)

    # A listed 1080p60 signal uses the same timing in DMT 52h and CTA 16.
    explicit = record(0x22, bytes.fromhex("134402 24 7f07 1701 5780 2b00 3704 2c00 0380 0400"), 2)
    for selector in (0x40, 0xC0):
        for codes in ("41 10", "01 52", "81 01 41 10"):
            listed = record(0x27, bytes.fromhex("02 00 00 " + codes), selector)
            good = edid(did(explicit, listed))
            validate_export(edid(), good)
            validate_candidate(good, good)
            other = record(0x27, bytes.fromhex("02 00 00 41 04"), selector)
            reject(validate_export, good, edid(did(explicit, other)))


def tile_caps():
    from edid_wizard.editor import review_document

    # Dell UP3218K, did-dell-xrandr. Only the two 12h payloads are captured.
    # Synthetic 1.2 sections isolate the shared topology ID and the two TILE positions.
    for column, wire in (
        (0, "82 10 00 00 ff0e df10 00 00000000 44454c 4741 4c333030"),  # DP-4
        (1, "82 10 10 00 ff0e df10 00 00000000 44454c 4741 4c333030"),  # DP-2
    ):
        data = bytes.fromhex(wire)
        section = parse_displayid_block(did(record(0x12, data), version=0x12, use=0))
        assert section.data_blocks[0].payload == data
        tile = section.tiled_topology
        assert (tile.manufacturer, tile.product_code, tile.serial_number) == ("DEL", 0x4147, 0x3030334C)
        assert tile.single_enclosure and (tile.columns, tile.rows, tile.column, tile.row) == (2, 1, column, 0)
        assert (tile.tile_width, tile.tile_height) == (3840, 4320)

    # LG 5B74. Preserve the two record placements, flags and tile dimensions.
    # Replace the shared ContainerID and serial in these synthetic sections.
    shared = bytes.fromhex("01234567 89ab 4def 8234 56789abcdef0")
    cid = record(0x29, shared)
    suffix = bytes.fromhex("00 ff09 3f0b 0000000000 47534d 745b") + bytes(range(1, 5))
    for column, flags in enumerate((0x82, 0x80)):
        data = bytes((flags, 0x10, column << 4)) + suffix
        tile_record = record(0x12, data)
        groups = ((cid,), (tile_record,)) if column == 0 else ((cid, tile_record),)
        sections = [parse_displayid_block(did(*g, version=0x12, use=3)) for g in groups]
        assert sections[0].data_blocks[0].payload == shared
        assert sections[-1].data_blocks[-1].payload == data
        tile = sections[-1].tiled_topology
        assert tile.single_enclosure and (tile.columns, tile.rows, tile.column, tile.row) == (2, 1, column, 0)
        assert (tile.manufacturer, tile.product_code, tile.tile_width, tile.tile_height) == ("GSM", 0x5B74, 2560, 2880)
        if column == 1:
            original = edid(did(cid, tile_record, version=0x12, use=3))
            removed = edid(did(cid, version=0x12, use=3))
            review = review_document(original, removed)
            assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
            assert any("DisplayID 0x29" in msg for msg in review["errors"])
            assert any("Linux DRM will lose the tile topology" in msg for msg in review["new_warnings"])

    # A 1920 × 1080 tile at (0, 0). Grid 10h is two columns and one row.
    def payload(caps, grid=0x10, bezel=bytes(5)):
        return (bytes((caps, grid)) + bytes.fromhex("00 00 7f07 3704") + bezel
                + bytes.fromhex("012345 3412 78563412"))

    # libdisplay-info 0.4.0 warns on these legacy codes. Preserve each one for inspection.
    legacy = bytes.fromhex("11 00 00 7f07 3704 00 00000000 414243 3412 78563412")
    for caps in range(64):
        raw = bytes([caps | 0x80]) + legacy
        doc = validated_document(edid(did(record(0x12, raw), version=0x12)))
        assert doc.displayid.data_blocks[0].payload == raw
        warnings = doc.displayid.parse_warnings
        assert any("capability bit 5" in w for w in warnings) == bool(caps & 32)
        assert any("single-tile behavior" in w for w in warnings) == ((caps & 7) > 3)
        assert any("partial-tile behavior" in w for w in warnings) == bool(caps & 16)
        assert len(warnings) == sum((bool(caps & 32), (caps & 7) > 3, bool(caps & 16)))
    stale = bytearray(b"\x80" + legacy)
    stale[9] = 1
    doc = validated_document(edid(did(record(0x12, bytes(stale)), version=0x12)))
    assert any("bezel sizes set without" in w for w in doc.displayid.parse_warnings)


    # 1.3 Tables 4-74/78 and §4.14.6.3 differ from 2.0 Table 4-38 and §4.7.5.3.
    zero = bytes.fromhex("98 10 00 00 7f07 3704 00 00000000 414243 3412 00000000")
    single = validated_document(edid(did(record(0x12, zero), version=0x12)))
    assert single.displayid.tiled_topology.serial_number == 0 and not single.displayid.parse_warnings
    assert not any("tiled DisplayID layout requires" in note for note in observations(single))
    reject(edit.set_displayid_tiled_topology, single, columns=18)
    reject(edit.set_displayid_tiled_topology, single, single_enclosure=False)
    separate = edit.set_displayid_tiled_topology(single, single_enclosure=False, pixel_multiplier=1)
    assert separate.displayid.data_blocks[0].payload == bytes.fromhex("58 10 00 00 7f07 3704 01") + zero[9:]
    reject(validate_displayid_record, Record(5, 0x28, payload(0)[:-4] + bytes(4), 0), content=True)
    shared = payload(0xC0, bezel=bytes.fromhex("01 00 00 00 00"))
    original = parse_edid(edid(did(record(0x28, payload(0)))))
    reject(edit.set_displayid_tiled_topology, original, single_enclosure=True)
    changed = edit.set_displayid_tiled_topology(original, single_enclosure=True, pixel_multiplier=1)
    assert changed.raw == edid(did(record(0x28, shared)))
    assert changed.displayid.tiled_topology.single_enclosure
    sample = payload(0x4B, 0x11, bytes.fromhex("ff 01 02 03 04"))
    validate_displayid_record(Record(5, 0x28, sample, 0), content=True)
    tile = parse_displayid_block(did(record(0x28, sample))).tiled_topology
    assert (tile.single_tile_behavior, tile.partial_tile_behavior, tile.pixel_multiplier) == (3, 1, 255)
    assert (tile.top_bezel, tile.bottom_bezel, tile.right_bezel, tile.left_bezel) == (1, 2, 3, 4)
    # A partial grid cannot arise with only two tiles, in either orientation.
    for caps in (0x10, 0x18):
        for grid in (0x10, 0x01):
            data = payload(caps, grid)
            validate_displayid_record(Record(5, 0x28, data, 0), content=True)
            assert parse_displayid_block(did(record(0x28, data))).tiled_topology is not None
        reject(validate_displayid_record, Record(5, 0x28, payload(caps, 0x11), 0), content=True)
    invalid = [payload(caps) for caps in (4, 5, 6, 7, 0x20, 0x40, 0x80, 0xC0)]
    invalid.extend(payload(0, bezel=bytes(i) + b"\x01" + bytes(4 - i)) for i in range(5))
    for data in invalid:
        reject(validate_displayid_record, Record(5, 0x28, data, 0), content=True)
        assert parse_displayid_block(did(record(0x28, data))).data_blocks[0].payload == data


def generation_tags():
    """DisplayID 2.1a §2.1 p.30 and Table 3-1 p.33 cover separate numbering spaces."""
    from edid_wizard.validation import validate_candidate, validate_export

    # Use the existing timing vectors and independently framed legacy metadata.
    # No assignment is inferred for 14h–1Fh, which carry opaque bytes below.
    legacy = {
        0x00: record(0, b"ABC" + bytes.fromhex("3412 01000000 12 19 00")),
        0x01: record(1, bytes.fromhex("0000 0000 8007 3804 00 78 4e 77")),
        0x02: record(2, bytes.fromhex("31 000a50 0004a0 000210 000554"), 1),
        0x09: record(9, bytes.fromhex("000000 013a00 1e50 4000 3078 0a00 60")),
        0x0A: record(10, b"1234"), 0x0B: record(11, b"Test"),
        0x0C: record(12, bytes(13)), 0x0D: record(13, bytes(6)),
        0x0E: record(14, bytes.fromhex("80 03 22 33"), 1),
        0x0F: record(15, bytes.fromhex("a1 12 02 00 00 00 00 00 00 00")),
        0x10: record(16, bytes.fromhex("02 00 00"), 1),
        0x12: record(18, bytes.fromhex("80100000 7f07 3704 0000000000 414243 3412 01000000")),
    }
    for case in rows("timings.csv"):
        if case["structure_hex"] == "12":
            tag = int(case["tag_hex"], 16)
            legacy.setdefault(tag, record(tag, bytes.fromhex(case["descriptor_hex"]), int(case["header_hex"], 16)))
    assert set(legacy) == set(range(0x14))
    for tag, item in legacy.items():
        assert not parse_displayid_block(did(item, version=0x12, use=0)).parse_warnings, tag

    first = did(legacy[3], version=0x12, use=3)
    params = record(0x21, bytes.fromhex(
        "0000 0000 8007 3804 00 000a50 0004a0 000210 000554 0080 0080 0080 a3 8c"
    ), 1)
    second = did(params, record(0x22, bytes.fromhex("13440284 7f07170157802b00 37042c0003800400")))
    following = record(0x22, bytes.fromhex("65e30104 7f07170157802b00 37042c0003800400"))
    # A 2.x source must resolve conflicts. An editor has to expose both declarations.
    smaller = record(1, bytes.fromhex("0000 0000 0005 d002 00 78 4e 77"))
    conflict = edid(did(smaller, version=0x12, use=3), second)
    parsed = parse_edid(conflict)
    panels = [parsed.with_extension(i).displayid.display_params for i in (1, 2)]
    assert [(p.h_pixel_count, p.v_pixel_count) for p in panels] == [(1280, 720), (1920, 1080)]
    assert parsed.raw == conflict
    assert not panels[1].issues
    good = edid(first, second, did(following, use=0))
    for verify in (validate_export, validate_candidate):
        verify(good, good)

    for tag in range(0x20):
        item = legacy.get(tag, record(tag, b"\xa5"))
        section = did(item, following, use=0)
        raw = edid(first, second, section)
        doc = parse_edid(raw)
        info = doc.extension(3).decoded
        assert doc.raw == raw and info.raw == section
        assert [(r.offset, record(r.tag, r.payload, r.revision)) for r in info.data_blocks] == [
            (5, item), (5 + len(item), following),
        ]
        assert any(f"0x{tag:02x}" in warning.lower() and
                   any(word in warning.lower() for word in ("version", "reserved", "legacy"))
                   for warning in info.parse_warnings), (tag, info.parse_warnings)
        last = info.timings[-1]
        assert (last.record_index, last.slot, last.offset, last.pixel_clock_khz) == (1, 0, 8 + len(item), 123750)
        for verify in (validate_export, validate_candidate):
            reject(verify, good, raw)


def interface_and_range():
    from edid_wizard._capabilities import declaration_issues
    from edid_wizard.validation import validate_candidate, validate_export

    # Table A-1 offset 47h and the three independent bits of Table 4-29.
    data = bytes.fromhex("06 00 00 00 00 60 01 00 00")
    for flag, expected in ((0x20, (48,)), (0x40, (44.1,)), (0x80, (32,)), (0x60, (44.1, 48))):
        sample = data[:5] + bytes([flag]) + data[6:]
        parsed = parse_edid(edid(did(record(0x26, sample))))
        assert parsed.displayid.interface_features.audio_rates_khz == expected
    masks = (
        (0x26, 0, data, (0xc0, 0xc0, 0xe0, 0xe0, 0, 0x1f)),
        (0x25, 0, bytes.fromhex("000000 ffff0f 30 78 80"), (0,) * 8 + (0x7f,)),
        (0x25, 1, bytes.fromhex("000000 ffff0f 30 78 83"), (0,) * 8 + (0x7c,)),
    )
    for tag, revision, raw, reserved in masks:
        clean = edid(did(record(tag, raw, revision)))
        assert not any("Reserved DisplayID" in m for m in declaration_issues(parse_edid(clean)))
        for i, flags in enumerate(reserved):
            for bit in range(8):
                if not flags & (1 << bit):
                    continue
                patch = bytearray(raw)
                patch[i] |= 1 << bit
                bad = edid(did(record(tag, bytes(patch), revision)))
                assert any(f"byte {i} bit {bit}" in m for m in declaration_issues(parse_edid(bad)))
                reject(validate_export, clean, bad)
                reject(validate_candidate, clean, bad)
                validate_candidate(bad, clean)
    # 4:2:0-only VIC 96 and the second regular video entry, VIC 97.
    restricted = bytes.fromhex("81 00 09 42 10 61 e2 0e 60 e2 0f 02")
    unscoped = bytes.fromhex("81 00 03 42 10 61")
    zero = bytes.fromhex("26 00 09 02 00 00 01 00 00 01 00 00")
    floor = bytes.fromhex("26 00 09 02 00 00 01 04 00 01 00 00")
    original = edid(did(zero, restricted))
    bad = edid(did(floor, restricted))
    for check in (validate_export, validate_candidate):
        reject(check, original, bad)
    validate_export(bad, original)
    reject(validate_candidate, original, edid(did(zero, unscoped)))
    for flags in (0x00, 0x01, 0x80, 0x81):
        raw = record(0x25, bytes.fromhex("000000 ffff0f 30 78") + bytes([flags]), 1)
        messages = list(observations(parse_edid(edid(did(raw)))))
        assert any("fixed horizontal rate" in m for m in messages) == (flags < 128)


def retained_420():
    """Tables 4-23 and 4-26 to 4-28. Keep the signal and edit only its interface in another section."""
    from edid_wizard.editor import review_document
    from edid_wizard.signals import inventory
    from edid_wizard.validation import validate_candidate

    params = record(0x21, bytes.fromhex("0000 0000 8007 3804") + bytes(13) + b"\0\x80" * 3 + bytes(2))
    axes = bytes.fromhex("7f07 1701 5780 2b00 3704 2c00 0380 0400")
    # In revision 0 bit 7 marks preference. This 74.25 MHz neighbor has no 4:2:0 claim.
    rgb = record(0x22, bytes.fromhex("092201 84") + axes)

    def interface(depth, minimum):
        return did(record(0x26, bytes((2, 0, 0, depth, minimum)) + bytes(4)), use=0)

    # Type X RB2. Floor the two clocks independently, in kHz.
    pixels = 1880 * 1317 * 60
    assert (pixels // 1000, pixels // 1001) == (148557, 148409)
    for timing, clocks in (
        (record(0x22, bytes.fromhex("134402 84") + axes, 2), [148500]),
        (record(0x2A, bytes.fromhex("82 07 07 ff 04 3b")), [148557]),
        (record(0x2A, bytes.fromhex("92 07 07 ff 04 3b")), [148557, 148409]),
    ):
        first = did(params, rgb, timing)
        original = edid(first, interface(2, 1))
        modes = inventory(parse_edid(original)).supported()
        assert [s.pixel_clock_khz for m in modes if m.ycbcr420 for s in m.signals()] == clocks
        validate_candidate(original, original)
        for depth, rate, allowed in ((2, 2, min(clocks) >= 148500), (2, 4, False), (0, 0, False)):
            candidate = edid(first, interface(depth, rate))
            features = parse_edid(candidate).extension(2).decoded.interface_features
            assert features.ycbcr420 == ((10,) if depth else ())
            assert features.minimum_420_khz == (rate * 74250 or None)
            review = review_document(original, candidate)
            assert review["valid_export"] and review["can_activate"] is allowed
            if not allowed:
                assert any("4:2:0" in error for error in review["activation_errors"])
                warning = "below the minimum interface pixel rate" if depth else "no interface specifies a 4:2:0"
                assert any(warning in message for message in review["new_warnings"])
            # Rechecking the original bytes must tolerate an inherited mismatch.
            validate_candidate(candidate, candidate)


def luminance():
    """DisplayID 2.1a Tables 4-10, 4-13 and 4-55. Independent binary16 examples."""
    from edid_wizard.editor import review_document
    from edid_wizard.validation import validate_candidate, validate_export

    # Reconstruct the worked example on p.146. The nearest binary16 to 0.1 is exact below.
    timing = record(0x22, bytes.fromhex("13440204 7f07170157802b00 37042c0003800400"))
    native = bytes.fromhex("0000 0000 8007 3804 00 000a50 0004a0 000210 000554 d063 dc65 662e 23 8c")
    levels = bytes.fromhex("0045 d05f dc65")

    def profile(params=native, control=levels):
        return edid(did(record(0x21, params, 1), timing, record(0x2E, control)))

    original = profile()
    blank = parse_edid(edid(did(record(0x21, native, 1), timing)))
    created = edit.set_displayid_brightness(
        blank, min_sdr_luminance=5, max_suggested_sdr_luminance=500, max_boost_sdr_luminance=1500, create=True,
    )
    assert created.raw == original
    partial = edit.set_displayid_brightness(created, record_index=2, clear_max_suggested_sdr_luminance=True)
    assert partial.raw == profile(control=bytes.fromhex("0045 0080 dc65"))
    reject(edit.set_displayid_brightness, created, min_sdr_luminance=0.1)
    section = parse_edid(original).displayid
    p = section.display_params
    assert (p.max_luminance, p.peak_luminance, p.min_luminance) == (1000, 1500, 0.0999755859375)
    validate_candidate(original, original)

    for mask in range(8):
        control = b"".join(b"\0\x80" if mask & (1 << i) else levels[i * 2:i * 2 + 2] for i in range(3))
        raw = profile(control=control)
        parsed = parse_edid(raw).displayid
        entry, = parsed.brightness_ranges
        assert entry.record_index == 2 and parsed.data_blocks[2].payload == control
        observed = (entry.min_sdr_luminance, entry.max_suggested_sdr_luminance, entry.max_boost_sdr_luminance)
        assert observed == tuple(None if mask & (1 << i) else x for i, x in enumerate((5, 500, 1500)))
        validate_candidate(original, raw)
        if mask:
            reject(validate_candidate, raw, original)

    for payload in (levels[:-1], levels + b"\0"):
        reject(validate_displayid_record, Record(5, 0x2E, payload, 0), content=True)
    for bit in range(3, 8):
        reject(validate_displayid_record, Record(5, 0x2E, levels, 1 << bit), content=True)
    for i in (0, 2, 4):
        for bad in ("0000", "00bc", "007c", "00fc", "007e"):
            payload = levels[:i] + bytes.fromhex(bad) + levels[i + 2:]
            reject(validate_displayid_record, Record(5, 0x2E, payload, 0), content=True)
    unknown = parse_displayid_block(did(record(0x2E, levels, 1)))
    assert not unknown.brightness_ranges and unknown.data_blocks[0].payload == levels

    # Hardware policy must compare like measurements. A 1000 cd/m² native maximum
    # cannot authorize changing an SDR suggestion from 500 to 1000 cd/m².
    higher = profile(control=bytes.fromhex("0045 d063 dc65"))
    lower = profile(params=native[:21] + bytes.fromhex("d05f") + native[23:])
    guidance = profile(params=native[:8] + b"\x08" + native[9:])
    for source, expanded in ((original, higher), (lower, original), (guidance, original)):
        validate_export(source, expanded)
        reject(validate_candidate, source, expanded)
        validate_candidate(expanded, source)
    for control in ("b060 d05f dc65", "0045 d05f 405e"):
        # 600 > 500 and 400 < 500 invert the range or move boost below the normal maximum.
        inverted = profile(control=bytes.fromhex(control))
        validate_export(original, inverted)
        reject(validate_candidate, original, inverted)
    reject(validate_candidate, original, profile(params=native[:21] + bytes.fromhex("405e") + native[23:]))

    # Section 4.2 allows one native profile per section. Compare the middle
    # SDR record with both, including an exact black-level boundary.
    def chain(first, last, sdr=levels):
        return edid(did(record(0x21, first, 1), timing), did(record(0x2E, sdr), use=0),
                    did(record(0x21, last, 1), use=0))

    dim = native[:21] + bytes.fromhex("405e") + native[23:]  # 400 cd/m²
    black = native[:25] + bytes.fromhex("0045") + native[27:]  # 5 cd/m²
    unknown = native[:21] + b"\0\x80" * 3 + native[27:]
    source = chain(native, native)
    for first, last, issue in (
        (dim, native, "native full-coverage maximum"),
        (unknown, dim, "native full-coverage maximum"),
        (dim, dim, "native full-coverage maximum"),
        (native, black, "native minimum"),
    ):
        review = review_document(source, chain(first, last))
        assert review["valid_export"] and not review["can_activate"]
        assert any("DisplayID SDR brightness" in error for error in review["activation_errors"])
        assert sum(issue in message for message in review["new_warnings"]) == 1

    inherited = chain(dim, native)
    validate_candidate(inherited, chain(native, dim))
    repaired = chain(dim, native, bytes.fromhex("0045 405e dc65"))
    validate_candidate(inherited, repaired)
    assert not any("native full-coverage maximum" in msg for msg in observations(parse_edid(repaired)))


def metadata():
    generation_tags()
    # BOE and Samsung extensions published by superm1 and wyzdwdz, respectively.
    # Standalone extension bytes with synthetic base blocks, preserving both checksums.
    boe = bytes.fromhex(
        "70207902002200147f0d0c85ff099f002f001f003f069f003e0005002500097f"
        "0d0c7f0d0c3ca580810013721a000003c13ca500006a426a42a5002faa0c0000"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000009090"
    )
    samsung = bytes.fromhex(
        "702079020020000cba415997410000000000160021001db80b6c07400b080700"
        "f2ea50d7d3b63d420b014554405ed06018102378260009070603000000500000"
        "220014e6f309843f0b63001f000700070717000700070081001f731a00000303"
        "307800a07402600278000000008de3058000e606050174600200000000002f90"
    )
    for wire, tags, missing in (
        (boe, [0x22, 0x25, 0x81], True),
        (samsung, [0x20, 0x21, 0x26, 0x22, 0x81], False),
    ):
        assert wire[:5] == bytes.fromhex("70 20 79 02 00")
        assert sum(wire) % 256 == sum(wire[1:127]) % 256 == 0
        panel = parse_edid(edid(wire))
        assert panel.displayid.raw == wire and [r.tag for r in panel.displayid.data_blocks] == tags
        notes = list(observations(panel))
        assert any("omits its display parameters" in w for w in notes) == missing
        assert not any("omits a Type VII" in w for w in notes)

    for version, use in [(0x12, 3), *((0x20, n) for n in range(1, 9))]:
        notes = list(observations(parse_edid(edid(did(version=version, use=use)))))
        required = version == 0x20 and use >= 2
        assert any("omits its display parameters" in w for w in notes) == required
        assert any("omits a Type" in w for w in notes) == required
        # Table 4-58 requires revision zero and clear reserved bits on the CTA wrapper.
        for vic, flags in ((0, 0), (97, 0), (97, 1), (97, 0x80)):
            nested = record(0x81, bytes((0xE2, 0x0E, vic)), flags)
            mixed = parse_edid(edid(did(nested, version=version, use=use)))
            missing = [w for w in observations(mixed) if "without display interface features" in w]
            assert len(missing) == int(required and vic == 97 and flags == 0)

    # A capability map and its target can occupy separate CTA collections.
    # Both wrappers must be supported, including for the map that covers all SVDs.
    for mapping in (bytes.fromhex("e2 0f 01"), bytes.fromhex("e1 0f")):
        for video_flags, map_flags in ((0, 0), (1, 0), (0, 1)):
            video = record(0x81, bytes.fromhex("41 61"), video_flags)
            capability = record(0x81, mapping, map_flags)
            mixed = parse_edid(edid(did(video, capability)))
            missing = [w for w in observations(mixed) if "without display interface features" in w]
            assert len(missing) == int(video_flags == map_flags == 0)
    for revision, maximum, suffix in ((0, 255, "00 ff 80"), (1, 1023, "00 ff 83")):
        payload = bytes.fromhex("ff0000 ffff0f 00 00 80")
        zero = edid(did(record(0x25, payload, revision)))
        doc = validated_document(zero)
        span, = doc.displayid.timing_ranges
        assert (span.min_hz, span.max_hz) == (0, 0)
        raised = edit.set_displayid_range(doc, max_hz=maximum)
        assert raised.displayid.data_blocks[0].payload[-3:] == bytes.fromhex(suffix)
        assert edit.set_displayid_range(raised, max_hz=0).raw == zero
        reject(edit.set_displayid_range, doc, min_hz=1)
    active = parse_edid(edid(did(record(0x20, bytes.fromhex("123456341200000000000000")))))
    assert active.displayid.product_identity.model_year is None
    old = record(0, b"ABC" + bytes.fromhex("341278563412361902c3a9"))
    inherited = parse_edid(edid(did(old, version=0x12, use=0)))
    identity = inherited.displayid.product_identity
    assert any("ASCII" in warning for warning in inherited.displayid.parse_warnings)
    assert edit.set_displayid_product_identity(inherited, model_string=identity.model_string).raw == inherited.raw
    reject(edit.set_displayid_product_identity, inherited, model_string="\u00c9")
    fixed = edit.set_displayid_product_identity(inherited, model_string="A")
    assert fixed.displayid.data_blocks[0].payload == old[3:14] + b"\x01A"
    assert (identity.manufacturer, identity.week, identity.model_string) == ("ABC", 54, "\u00e9")
    assert edit.set_displayid_product_identity(active, model_string="A" * 106).displayid.raw[2] == 121
    reject(edit.set_displayid_product_identity, active, model_string="A" * 107)
    for tag, size in ((0x01, 12), (0x09, 15), (0x0C, 13), (0x0D, 6), (0x0F, 10), (0x12, 22),
                      (0x21, 29), (0x25, 9), (0x26, 9), (0x28, 22), (0x29, 16)):
        for short in (size - 1, size + 1):
            wrong = did(record(tag, bytes(short)), version=0x12 if tag < 32 else 0x20)
            assert parse_displayid_block(wrong).parse_warnings
            reject(validated_document, edid(wrong))
    # Tables 4-49 and 4-50. Keep the UUID in display order across an unrelated header edit.
    uuid = bytes.fromhex("01234567 89ab 4def 8234 56789abcdef0")
    container = record(0x29, uuid)
    doc = validated_document(edid(did(container)))
    assert doc.displayid.data_blocks[0].payload == uuid
    assert edit.set_displayid_product_type(doc, 5).raw == edid(did(container, use=5))
    for tag, rev, size in ((0x2C, 1, 79), (0x2D, 1, 20), (0x2E, 0, 6)):
        parsed = parse_displayid_block(did(record(tag, bytes(size - 1), rev)))
        assert parsed.data_blocks[0].payload == bytes(size - 1)
        assert any(f"expected {size} bytes" in text for text in parsed.parse_warnings)
    # AR/VR payloads are opaque here. Check revision, length and the EDID transport warning separately.
    for tag, size in ((0x2C, 79), (0x2D, 20)):
        old = parse_displayid_block(did(record(tag, bytes(size), 0), use=7))
        assert any("deprecated AR/VR revision 0" in w for w in old.parse_warnings)
        for use in (7, 8):
            for count in (size - 1, size, size + 1):
                payload = bytes(range(count))
                doc = parse_edid(edid(did(record(tag, payload, 1), use=use)))
                assert doc.displayid.data_blocks[0].payload == payload
                warnings = doc.displayid.parse_warnings
                assert any(f"expected {size} bytes" in w for w in warnings) == (count != size)
                assert any("belong in standalone" in w for w in observations(doc))
    # 2.1a E1 pp.4–5, 8–11. Keep each first-line location and the layer-metadata bits opaque.
    for location in (0x04, 0x08, 0x0C):
        payload = bytes((location, 0, 0x11)) + bytes(76)
        raw = edid(did(record(0x2C, payload, 1), use=7))
        doc = parse_edid(raw)
        assert doc.displayid.data_blocks[0].payload == payload
        assert any("belong in standalone" in note for note in observations(doc))
        assert edit.set_displayid_product_type(doc, 8).raw == edid(did(record(0x2C, payload, 1), use=8))
    # Each proprietary tag needs a three-octet prefix. A VESA organization
    # payload in particular has one of two widths, depending on DSC support.
    for size in (5, 7):
        validated_document(edid(did(record(0x7E, bytes.fromhex("3a0292").ljust(size, b"\0")))))
    for payload in ("1234", "3a029200"):
        reject(validated_document, edid(did(record(0x7E, bytes.fromhex(payload)))))
    vendor = record(0x7E, bytes.fromhex("123456"))
    issues = list(observations(parse_edid(edid(did(vendor)))))
    assert any("non-VESA" in issue for issue in issues)
    valid = record(0x27, bytes.fromhex("0200004110"), 0x40)
    validated_document(edid(did(valid)))
    reject(validated_document, edid(did(record(0x27, bytes.fromhex("0200004210"), 0x40))))
    reject(validated_document, edid(did(record(0x27, bytes.fromhex("020000e110"), 0x40))))


def samsung_continuation():
    from edid_wizard.format import format_all_fields

    # SDC420B, KDE report 499673 comment 14. The second header repeats
    # product type 2. Preserve both sections for inspection.
    raw = bytes.fromhex(
        "00ffffffffffff004c830b420000000000220104b5221678036685ae5138b924"
        "0a50540000000101010101010101010101010101010100000000000000000000"
        "0000000000000000000000fd0c30f0b1b175010a202020202020000000fe0053"
        "444320202020202020202020000000fc0041544e413630485530312d302002b8"
        "702079020020000cba41590b420000000000180021001d740d6908000a400600"
        "e57a5185a3b94a020a024554d05f4c6400452378260009060000000000500000"
        "22002880c51185ff09870007001f003f06c7007f00070080c51105ff09870007"
        "001f003f06df159715070081000be3058000e60605018f6a020000000000f190"
        "70207902002b000c27003cef00002700303b00002e00060045d05f4c64810014"
        "731a0000030b30f000a08f016a02f0000000008d000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000000000"
        "0000000000000000000000000000000000000000000000000000000000008990"
    )
    assert all(sum(raw[i:i + 128]) % 256 == 0 for i in (0, 128, 256))
    assert all(sum(raw[i + 1:i + 127]) % 256 == 0 for i in (128, 256))
    doc = parse_edid(raw)
    assert [r.tag for r in doc.displayid.data_blocks] == [0x20, 0x21, 0x26, 0x22, 0x81]
    second = doc.extension(2).decoded
    assert [r.tag for r in second.data_blocks] == [0x2B, 0x2E, 0x81]
    assert [(r.min_hz, r.max_hz) for r in second.adaptive_sync] == [(60, 240), (48, 60)]
    fields = format_displayid(doc)
    assert fields["DID CTA Record 1 Colorimetry"] == "BT.2020 RGB"
    assert fields["DID CTA Record 2 HDR Static EOTF"] == "Traditional SDR, PQ"
    all_fields = dict(format_all_fields(doc))
    assert [all_fields[f"Extension {i} · DID Product Type"] for i in (1, 2)] == ["2", "2"]
    for index, low, high in ((1, 60, 240), (2, 48, 60)):
        label = all_fields[f"Extension 2 · DID Adaptive Sync {index}"]
        assert f"min hz {low}" in label and f"max hz {high}" in label
    assert any("continuation header. Section 2 has product type 2, expected 0." in note for note in observations(doc))
    reject(validated_document, raw)
    assert doc.raw == raw


def catalogue():
    rules, sources, tags = map(rows, ("rules.csv", "sources.csv", "tags.csv"))
    for table in (rules, sources):
        assert len({row["id"] for row in table}) == len(table)
        assert all(all(row.values()) and None not in row for row in table)
    allowed = {"normative", "implementation", "partial", "unavailable"}
    references = {entry["id"] for entry in sources}
    assert all(entry["url"].startswith("https://") for entry in sources)
    # Every ID named in a locator must be cited on that same rule.
    all_cited = set()
    for entry in rules:
        cited = {entry["source"]}
        if entry["supporting_sources"] != "none":
            cited.update(entry["supporting_sources"].split(";"))
        all_cited.update(cited)
        named = set(re.findall(r"\bdid-[a-z0-9-]+\b", entry["locator"]))
        assert named <= cited <= references, (entry["id"], named - cited, cited - references)
        assert entry["status"] in allowed
        assert entry["code"] == "none" or (ROOT / entry["code"]).is_file()
        if entry["check"].startswith("check.py#"):
            assert callable(globals().get(entry["check"].split("#")[1]))
    assert all_cited == references, references - all_cited
    assert len(tags) == 39
    assert {t["tag_hex"] for t in tags if t["structure"] == "1.x" and t["revision"] == "1 expected (0 warns)"} == {
        "02", "06", "0e", "10"
    }
    for version, expected in (("1.x", {*range(20), 0x7F, 0x81}), ("2.x", {*range(0x20, 0x2F), 0x7E, 0x81})):
        assert {int(t["tag_hex"], 16) for t in tags if t["structure"] == version} == expected
    for entry in tags + rows("timings.csv"):
        assert entry["source"] in references
    print(len(sources), "sources,", len(rules), "rules,", len(tags), "generation-specific tags")


if __name__ == "__main__":
    for function in (headers, legacy_compatibility, order, identity, timings, blanking, nesting, revisions, adaptive,
                     stereo_methods, stereo_delivery, tile_caps, metadata, interface_and_range,
                     retained_420, luminance, samsung_continuation, catalogue):
        function()
        print("PASS", function.__name__)
