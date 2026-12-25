"""Offline CTA-861 regression checks. Use python3 -I -B check.py SOURCE_DIR."""
import csv
import hashlib
import sys
from dataclasses import replace
from fractions import Fraction
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("use python3 -I -B check.py SOURCE_DIR without optimization")
HERE = Path(__file__).resolve().parent
SOURCE = Path(sys.argv[1]).resolve()
if not (SOURCE / "edid_wizard" / "parser" / "cta.py").is_file():
    raise SystemExit("SOURCE_DIR must contain edid_wizard/parser/cta.py")
sys.path.insert(0, str(SOURCE))
from edid_wizard import layout
from edid_wizard import video_formats as vf
from edid_wizard.modes import CTA_MODES, cta_avi_pr_codes, cta_timing_variants
from edid_wizard.modifier import cta as edit
from edid_wizard.modifier._cta_video import _svd
from edid_wizard.parser import parse_cta_block, parse_edid
from edid_wizard.validation import validate_candidate, validate_export, validated_document

failures = []
unhex = bytes.fromhex


def rejects(label, action, *args, **kwargs):
    try:
        action(*args, **kwargs)
    except ValueError:
        return
    failures.append(label + " accepted")


def read(name, digest=None):
    path = HERE / name
    if digest:
        normalized = path.read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(normalized).hexdigest() == digest, name + " changed"
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def checksum(data):
    assert len(data) <= 127
    return bytes(data).ljust(127, b"\x00") + bytes([-sum(data) & 255])


def block(records=b"", flags=0, revision=3):
    return checksum(bytes([2, revision, len(records)+4, flags]) + records)


def document(*extensions):
    # In-memory harness for exercising record writers. No real monitor identifiers.
    base = bytearray(127)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = bytes([1, 33, 1, 4, 128])
    base[35] = 0x20
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = bytes.fromhex("00 00 00 10").ljust(18, b"\x00") * 4
    base[126] = len(extensions)
    return checksum(base) + b"".join(extensions)


def check_vics():
    from edid_wizard.diagnostics import observations

    rows = read("vic.csv", "b1a1a8fea224c687acd264eaa5dd2491fa3d86f98ad1204c9bd17354d69bd151")
    assigned = set(range(1, 128)) | set(range(193, 220))
    assert len(rows) == 154 and {int(r["vic"]) for r in rows} == assigned == set(CTA_MODES)
    for row in rows:
        n = int(row["vic"])
        m = CTA_MODES[n]
        h_start = m.width + m.h_front_porch
        v_start = m.height + m.v_front_porch
        result = (m.code, m.pixel_repetition, m.pixel_clock_khz * 1000, m.aspect, m.refresh_hz,
                  int(m.interlaced), int(m.h_sync_positive), int(m.v_sync_positive),
                  m.width, h_start, h_start + m.h_sync_width, m.h_total,
                  m.height, v_start, v_start + m.v_sync_width, m.v_total)
        assert tuple(map(str, result)) == tuple(row.values()), (n, row, result)
    # CTA-861-I Table 1 notes b, c, k and w. The listed clock gives different
    # frame rates as vertical blanking changes, even within one nominal family.
    v240 = ((262, 4, 60.054), (263, 5, 59.826))
    v288 = ((312, 2, 50.080), (313, 3, 49.920), (314, 4, 49.761))
    porches = dict.fromkeys((8, 9, 12, 13), v240)
    porches.update(dict.fromkeys((23, 24, 27, 28), v288))

    # Tables 15 and 16 specify counts on the wire. The four-bit AVI field
    # encodes one less. Codes 10–15 are reserved for every timing.
    doubled = {6, 7, 8, 9, 21, 22, 23, 24, 44, 45, 50, 51, 54, 55, 58, 59}
    variable = dict.fromkeys((10, 11, 12, 13, 25, 26, 27, 28), tuple(range(1, 11)))
    variable.update(dict.fromkeys((14, 15, 29, 30), (1, 2)))
    variable.update(dict.fromkeys((35, 36, 37, 38), (1, 2, 4)))
    choices = set()
    for n in assigned:
        m = CTA_MODES[n]
        assert m.pixel_repetition == (2 if n in doubled else 1), n
        if n in doubled:
            assert m.width == 1440, n
        timings = cta_timing_variants(n)
        if n in porches:
            measured = tuple((v.v_total, v.v_front_porch, round(v.actual_refresh_hz, 3)) for v in timings)
            assert measured == porches[n], n
            for v, (total, front, _) in zip(timings, porches[n], strict=True):
                assert v == replace(m, v_total=total, v_front_porch=front), n
        else:
            assert timings == (m,), n
        codes = cta_avi_pr_codes(n)
        expected = variable.get(n, (2,) if n in doubled else (1,))
        assert tuple(pr + 1 for pr in codes) == expected, n
        assert (len(codes) > 1) == (n in variable), n
        choices.update((n, v.v_total, pr) for v in timings for pr in codes)
    assert len({(n, total) for n, total, _ in choices}) == 166
    assert len({(n, pr) for n, _, pr in choices}) == 238
    assert len(choices) == 304

    for code in range(256):
        native = 129 <= code <= 192
        vic = code - 128 if native else code
        for header in ("41", "e2 0e"):
            parsed = parse_cta_block(block(unhex(header) + bytes([code])))
            video = parsed.video_data_block if header == "41" else parsed.y420_video_data_block
            assert [(s.vic, s.native) for s in video] == [(vic, native)], code
            assert bool(parsed.parse_warnings) == (vic not in assigned), code
        if code in assigned:
            assert _svd(code) == code
        else:
            rejects(f"reserved VIC {code}", _svd, code)
        if 1 <= code <= 64:
            assert _svd(code, True) == code + 128
        else:
            rejects(f"native VIC {code}", _svd, code, True)

    # CTA-861-I §7.2.2 separates preference and native resolution. The
    # 4096-pixel advice follows edid-decode and never changes the wire.
    for wire, advise in (("41 61", False), ("41 62", True), ("41 c2", True),
                         ("42 90 62", False), ("e2 0e c2", False), ("e2 0e 61 41 62", True),
                         ("41 62 e2 0d 62", False), ("41 62 e2 08 62", True)):
        raw = document(block(unhex(wire)))
        doc = parse_edid(raw)
        assert any("first regular CTA VIC" in w for w in observations(doc)) == advise, wire
        assert doc.raw == raw


def check_ovt():
    frames = {}
    for r in read("rates.csv"):
        for key in ("integer_fr", "fractional_fr"):
            if int(r[key]):
                frames[int(r[key])] = (r, key == "fractional_fr")
    assert set(frames) == set(range(1, 25))
    rows = read("ovt.csv", "d68e43116faa45f5b7683e1de474e89cc9ac7da64ff49b6518778e2e098af643")
    assert len(rows) == 672
    assert {(int(r["rid"]), int(r["fr_code"])) for r in rows} == {
        (rid, fr) for rid in range(1, 29) for fr in range(1, 25)
    }
    blocked = 0
    for row in rows:
        rid, fr, index, hz, frac, w, h, aspect, vic, ht, vt, hf, vfront, clock_millihz = (
            x if k == "aspect" else int(x) for k, x in row.items()
        )
        rates, fractional = frames[fr]
        assert (index, hz, frac) == (int(rates["rate_index"]), int(rates["hz"]), fractional)
        rate = Fraction(hz * 1000, 1000 + frac)
        assert round(ht * vt * rate * 1000) == clock_millihz, row
        assert (vf.rid_to_vic(rid, hz) or 0) == vic, row
        wire = bytes([0x82 + 64 * frac, rid | int(rates["vfd_byte1_flags"], 16),
                      int(rates["vfd_byte2"], 16), int(rates["vfd_byte3"], 16)])
        if vic:
            blocked += 1
            m = CTA_MODES[vic]
            assert (m.width, m.height, m.aspect, m.refresh_hz) == (w, h, aspect, hz), row
            rejects(f"OVT for VIC {vic}", vf.calculate_ovt, rid, hz, fractional=fractional)
            rejects(f"VFD for VIC {vic}", vf.decode_video_formats, wire)
            continue
        timing = vf.calculate_ovt(rid, hz, fractional=fractional)
        assert (timing.width, timing.height, timing.aspect, timing.refresh_hz,
                timing.h_total, timing.v_total, timing.sync, timing.pixel_clock_khz) == (
                    w, h, aspect, rate, ht, vt, (hf, 32, vfront, 8, 1, 1), rate * ht * vt / 1000
                ), row
        desc = vf.decode_video_formats(wire)
        assert desc.ycbcr420 and desc.prefer_fractional == fractional
        assert desc.descriptor_size == 3 and len(desc.descriptors) == 1
        item = desc.descriptors[0]
        assert (item.rid, item.rates, item.fractional_rates) == (
            rid, (hz,), (hz,) if int(rates["fractional_fr"]) else ()
        ), row
        assert vf.encode_video_formats(None, [{"rid": rid, "rates": [hz]}], ycbcr420=True,
                                       prefer_fractional=fractional, descriptor_size=3) == wire, row
        assert vf.resolve_video_reference(wire, 160 + index) == timing
    assert blocked == 156
    short = vf.decode_video_formats(unhex("00 87"))
    assert short.descriptors[0].rates == (25, 30, 50, 60)
    assert vf.supports_video_reference(unhex("01 47 00 07 40"), 161)
    assert not vf.supports_video_reference(unhex("01 47 00 07 40"), 169)
    for wire in ("00 00", "00 1d", "01 07", "01 07 00", "02 07 40 02", "03 07 40 00 01"):
        rejects("invalid VFDB " + wire, vf.decode_video_formats, unhex(wire))
    rejects("fractional 300 Hz", vf.calculate_ovt, 7, 300, fractional=True)


def check_framing():
    tags = read("tags.csv")
    assert sorted(int(r["tag"]) for r in tags if r["tag"] != "7") == list(range(7))
    assert [n for r in tags if r["tag"] == "7"
            for n in range(int(r["extended_first"]), int(r["extended_last"]) + 1)] == list(range(256))
    for header in range(1, 256):
        tag, length = divmod(header, 32)
        payload = bytes(range(length))
        if header == 0xE0:
            rejects("empty extended tag", layout.encode_cta, tag, payload)
            rejects("missing extended tag", tuple, layout.cta_collection(b"\xe0", 0, 1))
            continue
        wire = bytes([header]) + payload
        assert layout.encode_cta(tag, payload) == wire
        record, = layout.cta_collection(wire, 0, len(wire))
        assert (record.tag, record.payload) == (tag, payload)
        if length:
            rejects("short payload", tuple, layout.cta_collection(wire, 0, length))
    rejects("oversized record", layout.encode_cta, 2, bytes(32))
    for rev in (1, 2, 3):
        c = parse_cta_block(block(unhex("41 01"), flags=0xF3, revision=rev))
        assert bool(c.records) == (rev == 3)
        assert (c.underscan, c.basic_audio, c.ycbcr444, c.ycbcr422) == (rev > 1,) * 4
        assert c.native_dtds == (3 if rev > 1 else 0)
    for flags in (0, 16, 32, 64, 128):
        c = parse_cta_block(block(flags=flags))
        assert (c.underscan, c.basic_audio, c.ycbcr444, c.ycbcr422) == tuple(
            flags == bit for bit in (128, 64, 32, 16)
        )
    assert not parse_cta_block(checksum(b"\x02\x03")).records
    for offset in (0, 1, 2, 3, 5, 128, 255):
        wire = checksum(bytes([2, 3, offset, 0, 0x41, 1]))
        rejects(f"invalid or splitting offset {offset}", parse_cta_block, wire)
    rejects("wrong checksum", parse_cta_block, block()[:-1] + b"\x00")


def check_video():
    a = block(unhex("48 01 02 03 04 05 06 07 08 e2 0e 61"))
    b = block(unhex("42 09 0a e3 0f 82 01"))
    parsed = validated_document(document(a, b))
    flags = [s.y420_capable for ext in parsed.extensions for s in ext.decoded.video_data_block]
    assert [i for i, enabled in enumerate(flags) if enabled] == [1, 7, 8]
    assert parsed.extensions[0].decoded.y420_video_data_block[0].vic == 97
    c = parse_cta_block(block(unhex("42 01 04 e1 0f")))
    assert c.y420_capability_map.all_modes and all(s.y420_capable for s in c.video_data_block)
    d = parse_edid(document(block(unhex("42 01 04"))))
    d = edit.set_y420_capability_map(d, [1])
    assert d.cta.raw == block(unhex("42 01 04 e2 0f 02"))
    d = edit.move_video_mode(d, 1, 0)
    assert d.cta.raw == block(unhex("42 04 01 e2 0f 01"))
    rejects("duplicate SVD in 420-only block", edit.set_y420_video_modes, d, [4])
    # Tables 66, 67 and 93. The restricted entries use SVD encoding,
    # but never consume a capability-map bit. SVRs here use the VIC.
    restricted = edit.add_video_mode(d, 64, native=True, y420_only=True)
    restricted = edit.add_video_mode(restricted, 193, y420_only=True)
    assert restricted.cta.raw == block(unhex("42 04 01 e2 0f 01 e3 0e c0 c1"))
    rejects("native marker outside low VIC range", edit.add_video_mode, d, 65, native=True, y420_only=True)
    rejects("reserved restricted VIC", edit.add_video_mode, d, 220, y420_only=True)
    named = edit.set_video_preferences(restricted, [64, 193, 1])
    moved = edit.move_video_mode(named, 1, 0, y420_only=True)
    assert moved.cta.raw == block(unhex("42 04 01 e2 0f 01 e3 0e c1 c0 e4 0d 40 c1 01"))
    reduced = edit.remove_video_mode(moved, 64, y420_only=True)
    assert reduced.cta.raw == block(unhex("42 04 01 e2 0f 01 e2 0e c1 e3 0d c1 01"))
    rejects("map past SVD count", validated_document, document(block(unhex("41 01 e2 0f 02"))))
    rejects("conflicting 420", validated_document, document(block(unhex("41 01 e2 0e 01"))))
    dupe = block(unhex("42 01 04 e2 0f 01 e2 0f 02"))
    if [s.y420_capable for s in parse_cta_block(dupe).video_data_block] != [True, False]:
        failures.append("CTA-861-I Table 123 source used duplicate 4:2:0 map")
    rejects("duplicate 4:2:0 map", validate_export, d.raw, document(dupe))

    # CTA-861-I §7.6. Ignore later VCDB flags and DDDB clock limits.
    def device(max_mhz):
        return unhex("ff 02 92 11 03") + max_mhz.to_bytes(2, "big") + unhex(
            "7f07 3704 4e 00 00 18 18 00 00 00 00 3c 77"
        ) + bytes(10)

    for first, ignored in ((unhex("e2 00 0a"), unhex("e2 00 ca")), (device(165), device(340))):
        original = document(block(first), block(ignored))
        validate_candidate(original, original)
        validate_candidate(original, document(block(first)))
        promoted = document(block(ignored))
        validate_export(original, promoted)
        rejects("later CTA video capability became effective", validate_candidate, original, promoted)

    base = unhex("42 81 c1 e2 0e 61 c3 01 07 40")
    d = parse_edid(document(block(base)))
    # Regular VICs 1 and 193, 4:2:0-only VIC 97 and rate index 9 of RID 7.
    order = [193, 1, 97, 169]
    edited = edit.set_video_preferences(d, order)
    assert edited.cta.raw == block(base + unhex("e5 0d c1 01 61 a9"))
    assert edited.cta.video_preferences == order
    for code in (0, 4, 128, 129, 144, 145, 160, 161, 175, 176, 192, 220, 253, 254, 255):
        rejects(f"unresolved SVR {code}", edit.check_reference, d, code)
    for w, h, wire in [(65535, 1, "e7 08 01 81 ff ff 01 00"), (0.1, 6553.5, "e7 08 01 01 01 00 ff ff")]:
        e = edit.set_native_video_resolution(d, 1, width_mm=w, height_mm=h)
        assert e.cta.raw == block(base + unhex(wire))
        mode = e.cta.native_video_resolution
        assert (mode.reference, mode.width_mm, mode.height_mm) == (1, w, h)
    rejects("unsupported native precision", edit.set_native_video_resolution,
            d, 1, width_mm=6553.6, height_mm=0.1)

    check_reference_codes()


def check_reference_codes():
    """Exercise every Table 95 byte, including both ends of each positional range."""
    from edid_wizard.modifier.dtd import remove_detailed_timing

    dtd = unhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1e")

    def dtd_block(n):
        return checksum(unhex("02 03 04 00") + dtd * n)

    # 16 DTDs across the base and CTA sections. The extra VTB DTD is outside that index.
    # 16 CTA VTDB entries in a separate index. Type VIII uses only reference FE.
    vtb = checksum(unhex("10 01 01 00 00") + dtd)
    vii = unhex("f6 22 02 14 44 02 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    viii = unhex("e4 23 01 48 49")
    x = unhex("03 ff13 9f05 31")
    four = unhex("fa 2a 00") + x * 4
    three = unhex("f4 2a 00") + x * 3
    # RID 7 has no equivalent VIC. Both multiplier families and 24, 48 and 144 Hz.
    modes = unhex("42 81 c1 e2 0e 61 c4 02 c7 ff 01")
    data = document(block(modes + viii), block(vii + four * 2), block(four + three),
                    dtd_block(5), vtb, dtd_block(5), dtd_block(4))
    source = parse_edid(checksum(data[:54] + dtd * 2 + data[90:127]) + data[128:])
    available = {1, 97, 193, 254, *range(129, 176)}
    for code in range(256):
        if code in available:
            assert edit.check_reference(source, code) == code, code
        else:
            rejects(f"unassigned or absent reference {code}", edit.check_reference, source, code)

    # Taking a row out of either index must not change references from the other index.
    order = [254, 160, 145, 144, 129, 175, 161, 97]
    linked = edit.set_video_preferences(source.with_extension(1), order)
    assert linked.extensions[0].decoded.video_preferences == order
    revised = remove_detailed_timing(linked, 0)
    assert revised.extensions[0].decoded.video_preferences == [254, 160, 145, 143, 175, 161, 97]
    rejects("VTB is outside the DTD index", edit.check_reference, revised, 144)
    revised = edit.remove_cta_timing(revised.with_extension(2), record_index=0)
    assert revised.extensions[0].decoded.video_preferences == [254, 159, 143, 175, 161, 97]
    rejects("Type VIII is outside the VTDB index", edit.check_reference, revised, 160)
    revised = edit.remove_cta_timing(revised.with_extension(1), record_index=3)
    assert revised.extensions[0].decoded.video_preferences == [159, 143, 175, 161, 97]
    assert edit.check_reference(revised, 254) == 254  # A new link may select the new first code.


def check_type_x():
    from edid_wizard._capabilities import check_declarations
    from edid_wizard.diagnostics import observations
    from edid_wizard.parser.displayid import displayid_timing_issue

    # CTA-861.7 §6 retains the one-to-four, uniform-size descriptor layout.
    before = parse_edid(document(block()))
    timing = unhex("00 7f07 af04 3b")
    for header in range(256):
        issue = displayid_timing_issue(0x2A, header, cta=True)
        assert (issue is None) == (header in (0, 0x10)), header
    for header, descriptor in ((0, timing), (0x10, timing + bytes(1))):
        for count in range(1, 5):
            data = layout.encode_cta(7, bytes([42, header]) + descriptor * count)
            doc = validated_document(document(block(data)))
            slots = doc.cta.displayid_enumerated_timings
            assert [(t.slot, t.h_active, t.v_active) for t in slots] == [
                (n, 1920, 1200) for n in range(count)
            ]
        mixed = layout.encode_cta(7, bytes([42, header]) + timing * 2 + bytes(1))
        rejects("mixed six- and seven-byte Type X entries", validated_document, document(block(mixed)))

    # DMT 45h matches D1 00. RB1, stereo or extra 4:2:0 support would lose information.
    for options in (0, 1, 0x20, 0x80):
        data = unhex("e8 2a 00") + bytes([options]) + timing[1:]
        raw = document(block(data))
        doc = parse_edid(raw)
        advice = [s for s in observations(doc) if "Standard Timing ID D1 00" in s]
        assert bool(advice) == (options == 0)
        if advice:
            check_declarations(before, doc)
            assert "in the base block" in advice[0]
            full = unhex("3140 314c 314f 3159 4540 454c 454f 4559")
            filled = parse_edid(checksum(raw[:38] + full + raw[54:127]) + raw[128:])
            assert any("Standard Timing ID D1 00" in s and "in CTA Type VIII" in s for s in observations(filled))


def check_fields():
    d = parse_edid(document(block()))
    for x in range(256):
        vc = parse_cta_block(block(bytes([0xE2, 0, x]))).video_capability
        assert (vc.selectable_ycc_quantization, vc.selectable_rgb_quantization,
                vc.pt_overunderscan, vc.it_overunderscan, vc.ce_overunderscan) == (
                    bool(x & 128), bool(x & 64), x // 16 % 4, x // 4 % 4, x % 4
                )
        encoded = edit.set_video_capability(
            d, qs=bool(x & 64), qy=bool(x & 128),
            pt_overunderscan=(x >> 4) & 3, it_overunderscan=(x >> 2) & 3, ce_overunderscan=x & 3,
        )
        assert encoded.cta.raw == block(bytes([0xE2, 0, x]))
    vc = edit.set_video_capability(d, qs=True, qy=False, ce_overunderscan=1,
                                   it_overunderscan=2, pt_overunderscan=3)
    assert vc.cta.raw == block(unhex("e2 00 79"))
    from edid_wizard.diagnostics import observations

    # 113E153F4C9E advertises F9h with bit 7 clear in its CTA header.
    # Check both fixed scan directions and leave selectable behavior alone.
    for header in (0x70, 0xF0):
        for it in range(4):
            vcdb = bytes((0xE2, 0, 0xF1 | (it << 2)))
            sample = parse_edid(document(block(vcdb, flags=header)))
            flagged = any("Check both scan settings" in note for note in observations(sample))
            assert flagged == (it in (1, 2) and bool(header & 128) != (it == 2))
    # A scan edit must not claim either selectable range for a legacy display.
    # Also exercise a 4:2:0-only VIC with both header color bits clear.
    for colors, video in ((0, "41 01"), (0x10, "41 01"), (0x20, "41 01"), (0x30, "41 01"),
                          (0, "41 01 e2 0e 61")):
        previous = document(block(unhex(video + " e2 00 0a"), flags=colors | 0x80))
        legacy = parse_edid(previous)
        scan = edit.set_video_capability(legacy, pt_overunderscan=1)
        assert scan.cta.raw == block(unhex(video + " e2 00 1a"), flags=colors | 0x80)
        validate_candidate(previous, scan.raw)
        include_ycc = bool(colors or legacy.cta.y420_video_data_block)
        design = edit.set_video_capability(legacy, qs=True, qy=include_ycc)
        expected = 0xCA if colors or "0e 61" in video else 0x4A
        assert design.cta.raw == block(unhex(video + " e2 00") + bytes([expected]), flags=colors | 0x80)
        validate_export(previous, design.raw)
        rescan = edit.set_video_capability(design, pt_overunderscan=1)
        assert rescan.cta.raw == block(unhex(video + " e2 00") + bytes([expected | 0x10]), flags=colors | 0x80)
        validate_candidate(design.raw, rescan.raw)
        for choice in ({"qs": True}, {"qy": True}):
            changed = edit.set_video_capability(legacy, **choice)
            try:
                validate_candidate(previous, changed.raw)
            except ValueError as error:
                assert "selectable video quantization" in str(error), error
            else:
                failures.append("unverified selectable range accepted")
    names = ("xvycc601", "xvycc709", "sycc601", "opycc601", "oprgb", "bt2020_cycc",
             "bt2020_ycc", "bt2020_rgb", "md0", "md1", "md2", "md3",
             "default_rgb", "srgb", "ictcp", "dci_p3")
    for pos, name in enumerate(names):
        if 9 <= pos <= 11:
            rejects("reserved color " + name, edit.set_colorimetry, d, **{name: True})
            continue
        result = edit.set_colorimetry(d, **{name: True})
        assert result.cta.raw == block(unhex("e3 05") + (1 << pos).to_bytes(2, "little"))
        color = result.cta.colorimetry
        for attr in names[:8] + names[12:]:
            assert getattr(color, attr) == (attr == name)
        assert color.metadata_profiles == int(name == "md0")
    for i, attr in enumerate(("eotf_sdr", "eotf_hdr", "eotf_pq", "eotf_hlg")):
        hdr = edit.set_hdr_static(d, **{attr: True})
        assert hdr.cta.raw == block(bytes([0xE3, 6, 1 << i, 0]))
        assert getattr(hdr.cta.hdr_static, attr)
    hdr = edit.set_hdr_static(d, eotf_pq=True, metadata_type1=True, max_luminance_cd_m2=800,
                               max_frame_avg_luminance_cd_m2=200, min_luminance_cd_m2=0.32)
    assert hdr.cta.raw == block(unhex("e6 06 04 01 80 40 33"))
    for x in range(256):
        h = parse_cta_block(block(bytes([0xE6, 6, 4, 1, x, x, x]))).hdr_static
        assert h.static_metadata_type1
        peak = 50 * 2 ** (x / 32) if x else None
        assert h.max_luminance_cd_m2 == h.max_frame_avg_luminance_cd_m2 == peak
        if x:
            assert abs(h.min_luminance_cd_m2 - peak * x * x / 6502500) < 1e-10
        else:
            assert h.min_luminance_cd_m2 is None
    for wire in ("e3 06 04 01", "e4 06 04 01 00", "e5 06 04 01 00 20"):
        h = parse_cta_block(block(unhex(wire))).hdr_static
        assert h.max_luminance_cd_m2 is h.min_luminance_cd_m2 is None
        assert h.max_frame_avg_luminance_cd_m2 == (100 if wire.startswith("e5") else None)
    entries = [(2, None, b""), (1, 0x123456, b"\xab")]
    frame = edit.set_infoframes(d, 1, entries)
    assert frame.cta.raw == block(unhex("e9 20 00 01 02 21 56 34 12 ab"))
    info = frame.cta.records[0].decoded
    assert (info.additional_vsifs, info.descriptors) == (1, entries)


def check_dynamic():
    from edid_wizard.format import cta_record_summary

    # CTA-861-I Table 101 invokes ETSI TS 103 433-1 V1.4.1, Annex G.2 Table G.1.
    # Check actual labels independently of raw flag retention.
    for value in range(256):
        payload = unhex("07 03 02 00") + bytes([value])
        summary = cta_record_summary(7, payload)
        if value >= 128:
            assert summary is None
        elif value % 16 == 0:
            assert summary == "SL-HDR version 0 (legacy, ignore mode bits)"
        else:
            labels = [name for bit, name in ((16, "SL-HDR1"), (32, "SL-HDR2"), (64, "SL-HDR3")) if value & bit]
            expected = ", ".join(labels) or "No modes indicated"
            assert summary == f"SL-HDR version {value % 16} · {expected}", value

    baseline = document(block(unhex("41 01")))
    valid = [(1, b"\x00"), (2, b"\x71"), (3, b""), (4, b"\x0f"), (256, b"\x01")]
    hdr = edit.set_hdr_dynamic(parse_edid(baseline), valid)
    assert hdr.cta.raw == block(unhex(
        "41 01 f4 07 03 01 00 00 03 02 00 71 02 03 00 03 04 00 0f 03 00 01 01"
    ))
    assert hdr.cta.hdr_dynamic.entries == valid
    validate_export(baseline, hdr.raw)
    for code, options in ((0, ""), (255, "01"), (1, "10"), (2, "00"), (2, "10"), (2, "81"), (3, "00"),
                          (4, "15"), (256, "ab"), (4, "0300"), (1, "")):
        label = f"CTA-861-I dynamic HDR {code:#06x} flags {options or '(missing)'}"
        extra = unhex(options)
        rejects(label + " setter", edit.set_hdr_dynamic, parse_edid(baseline), [(code, extra)])
        entry = code.to_bytes(2, "little") + extra
        wire = bytes([0xE2 + len(entry), 7, len(entry)]) + entry
        new = document(block(unhex("41 01") + wire))
        rejects(label + " export", validate_export, baseline, new)
    for wire in ("e4 07 03 01 00", "e4 07 01 01 00", "e3 07 00 01"):
        rejects("malformed dynamic HDR " + wire, validate_export, baseline,
                document(block(unhex("41 01 " + wire))))


def check_product():
    from edid_wizard._capabilities import _CTA_EXTENDED_SINGLETONS, _CTA_SINGLETONS, declaration_issues

    # Compare both the reference registry and the validator with amended Table 123.
    singles = [row for row in read("tags.csv") if row["multiplicity"] == "one"]
    assert {int(r["tag"]) for r in singles if r["tag"] != "7"} == set(_CTA_SINGLETONS) == {4, 5}
    assert {int(r["extended_first"]) for r in singles if r["tag"] == "7"} == set(_CTA_EXTENDED_SINGLETONS) == {
        0, 2, 5, 6, 8, 13, 15, 18, 19, 33, 120, 121, 122,
    }
    first = unhex("42 01 04 e2 0f 01 e6 21 56 34 12 00 41")
    later = unhex("e2 0f 02 e6 21 56 34 12 00 42")
    duplicate = parse_edid(document(block(first), block(later)))
    assert duplicate.display_name == "A"
    assert [v.y420_capable for v in duplicate.extensions[0].decoded.video_data_block] == [True, False]
    issues = declaration_issues(duplicate)
    for kind in ("product information", "4:2:0 capability map"):
        assert f"Duplicate CTA {kind} data block" in issues

    # The PNP sentinel 'CID' delegates identity to PIDB.
    def with_product(wire):
        raw = bytearray(document(block(unhex("41 01 " + wire))))
        raw[8:10] = unhex("0d 24")
        return checksum(raw[:127]) + raw[128:]

    compact = "e4 21 56 34 12"
    baseline = with_product(compact)
    product = validated_document(baseline).product_information
    assert (product.identifier, product.version, product.name) == ("12-34-56", None, None)
    for count in range(26):
        wire = bytes([0xE5 + count, 33, 0x56, 0x34, 0x12, 0]) + b"a" * count
        doc = validated_document(with_product(wire.hex()))
        product = doc.product_information
        assert (product.identifier, product.version, product.name) == ("12-34-56", 0, "a" * count or None)
        assert doc.display_name == (product.name or doc.base.monitor_name)
    for value in range(256):
        doc = parse_edid(with_product(f"e6 21 56 34 12 00 {value:02x}"))
        product = doc.product_information
        assert product.identifier == "12-34-56"
        assert bool(product.issue) == (value >= 128), value
        assert product.name == (chr(value) if value < 128 else None), value
    for wire, detail in [(compact + " " + compact, "duplicate"), ("e3 21 56 34", "short ID"),
                         ("e6 21 56 34 12 00 80", "non-ASCII"),
                         ("ff 21 56 34 12 00" + " 61" * 26, "26-byte name")]:
        rejects("CTA-861.7 PIDB " + detail, validate_export, baseline, with_product(wire))
    rejects("CTA-861.7 duplicate PIDB activation", validate_candidate, baseline,
            with_product(compact + " " + compact))


if __name__ == "__main__":
    for check in (check_vics, check_ovt, check_framing, check_video, check_type_x, check_fields,
                  check_dynamic, check_product):
        check()
    if failures:
        for failure in failures:
            print("FAIL", failure, file=sys.stderr)
        raise SystemExit(f"CTA: {len(failures)} mismatches")
    print("CTA: 154 VICs, 672 calculator cases (516 OVT and 156 VIC), block and field probes passed.")


