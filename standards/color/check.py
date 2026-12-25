"""Offline color wire probes. Requires only the Python standard library and the supplied source."""

from __future__ import annotations

import csv
import sys
from decimal import Decimal as D
from decimal import localcontext
from fractions import Fraction
from itertools import pairwise
from math import exp, isclose, log, sqrt
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR without -O")
SOURCE = Path(sys.argv[1]).resolve()
if not (SOURCE / "edid_wizard" / "parser" / "cta.py").is_file():
    raise SystemExit("Expected SOURCE_DIR/edid_wizard/parser/cta.py")
sys.path.insert(0, str(SOURCE))

from edid_wizard import modifier as edit
from edid_wizard.format import format_base_features, format_colorimetry, format_displayid, format_hdr
from edid_wizard.modifier.dispatch import apply_modifications_from_args
from edid_wizard.modifier.goals import limit_color_depth
from edid_wizard.parser import parse_edid
from edid_wizard.parser.cta import _pq_luminance
from edid_wizard.validation import validate_candidate, validate_draft, validate_export


def rows(filename):
    with (HERE / filename).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def reject(func, *args, reason="", **kwargs):
    try:
        func(*args, **kwargs)
    except ValueError as exc:
        assert reason in str(exc), (reason, str(exc))
        return
    raise AssertionError(f"Unexpected acceptance by {func.__name__} for {reason or kwargs}")


def checksum(payload):
    assert len(payload) <= 127
    return bytes(payload).ljust(127, b"\0") + bytes([-sum(payload) % 256])


def cta(records=b""):
    return checksum(bytes([2, 3, 4 + len(records), 0]) + records)


def record(tag, data, revision=0):
    return bytes([tag, revision, len(data)]) + data


def did(*records, product=2):
    # A compact section with a separate section checksum, then EDID padding and checksum.
    body = b"".join(records)
    section = bytes([0x20, len(body), product, 0]) + body
    return checksum(b"\x70" + section + bytes([-sum(section) % 256]))


def nested(records):
    return did(record(0x81, records))


SRGB = bytes.fromhex("ee91 a354 4c99 260f 5054")
NO_LIGHT = bytes.fromhex("0080") * 3
XY = ("red_x", "red_y", "green_x", "green_y", "blue_x", "blue_y", "white_x", "white_y")


def file(*extensions, revision=4, gamma=120, features=2, coords=SRGB, analog=False, white=None):
    b = bytearray(127)
    b[:10] = bytes.fromhex("00 ffffffffffff 00 0443")
    b[16:25] = bytes([1, 34, 1, revision, 8 if analog else 128, 53, 30, gamma, features])
    b[25:35] = coords
    b[35] = 32
    b[38:54] = b"\x01\x01" * 8
    b[54:72] = bytes.fromhex("023a801871382d40582c4500fd1e1100001e")
    b[72:90] = bytes.fromhex("000000fd00184b1e6411000a202020202020")
    b[90:108] = b"\0\0\0\xfc\0Color test\n  "
    b[108:126] = white or (b"\0\0\0\x10" + bytes(14))
    b[126] = len(extensions)
    assert len(b) == 127
    return checksum(b) + b"".join(extensions)


def check_coordinates():
    colors = {}
    entries = rows("chromaticity.csv")
    # H.273 Table 2, RGBW xy in units of 0.0001. Check the reference values
    # first because different decimals can round to the same EDID bytes.
    primaries = {
        1: (("sRGB", "BT.709"), (6400, 3300, 3000, 6000, 1500, 600, 3127, 3290)),
        9: (("BT.2020", "BT.2100"), (7080, 2920, 1700, 7970, 1310, 460, 3127, 3290)),
        11: (("P3DCI",), (6800, 3200, 2650, 6900, 1500, 600, 3140, 3510)),
        12: (("P3D65", "Display P3"), (6800, 3200, 2650, 6900, 1500, 600, 3127, 3290)),
    }
    coordinates = {r["name"]: tuple(Fraction(r[k]) for k in XY) for r in entries}
    assert len(coordinates) == len(entries)
    for code, (names, expected) in primaries.items():
        for name in names:
            assert tuple(x * 10000 for x in coordinates[name]) == expected, (code, name)
    blank = parse_edid(file(coords=bytes(10)))
    display = parse_edid(file(did()))
    for entry in entries:
        xy = coordinates[entry["name"]]
        # Independent packing as a bit string and as one little-endian integer.
        narrow = [round(x * 1024) for x in xy]
        lows = int("".join(f"{x % 4:02b}" for x in narrow), 2).to_bytes(2, "big")
        base = lows + bytes(n // 4 for n in narrow)
        wide = [round(x * 4096) for x in xy]
        for scale, codes in ((1024, narrow), (4096, wide)):
            assert all(abs(x - Fraction(n, scale)) <= Fraction(1, 2 * scale)
                       for x, n in zip(xy, codes, strict=True))
        native = sum(n << (12 * i) for i, n in enumerate(wide)).to_bytes(12, "little")
        assert (base.hex(), native.hex()) == (entry["edid_hex"], entry["displayid_hex"]), entry
        colors[entry["name"]] = base, native
        out = edit.set_chromaticity(blank, **dict(zip(XY, map(float, xy), strict=True)))
        assert out.raw == file(coords=base)
        assert [getattr(out.base.chromaticity, k) * 1024 for k in XY] == narrow
        exact = [n / 4096 for n in wide]
        out = edit.set_displayid_parameters(display, create=True, chromaticity=exact)
        assert out.displayid.display_params.chromaticity == tuple(exact)
        assert out.displayid.data_blocks[0].payload == bytes(9) + native + NO_LIGHT + b"\0\xff"
        assert "1931" in format_displayid(out)["DID Color Coordinates"]
        uv = edit.set_displayid_parameters(out, feature_bits=64)
        assert "1976" in format_displayid(uv)["DID Color Coordinates"]
        assert uv.displayid.display_params.chromaticity == tuple(exact)
    assert colors["BT.2020"] == colors["BT.2100"]
    assert colors["BT.709"] == colors["sRGB"] and colors["sRGB"][0] == SRGB
    assert colors["P3D65"] == colors["Display P3"]
    assert len({colors[x] for x in ("P3DCI", "P3D65", "P3D60")}) == 3 and len(entries) == 8
    marked = edit.set_base_features(parse_edid(file()), srgb_default=True)
    assert marked.raw == file(features=6)
    # PNG Third Edition Table 17 stores the white point first, then RGB, in units of 0.00001.
    srgb = coordinates["sRGB"]
    assert tuple(x * 100000 for x in srgb[-2:] + srgb[:-2]) == (
        31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000,
    )
    # PNG gAMA represents the reciprocal approximation. EDID stores display gamma minus one.
    assert round(Fraction(100 * 100000, 45455)) == 100 + marked.base.raw[23]
    for name, value in zip(XY, srgb, strict=True):
        centre = round(1024 * value) / 1024
        for step in (-1, 1):
            assert edit.set_chromaticity(marked, **{name: centre + step / 4096}).raw == marked.raw
            changed = edit.set_chromaticity(marked, **{name: centre + step / 1024})
            assert not changed.base.features.srgb_default
            reject(edit.set_base_features, changed, srgb_default=True)
    assert not edit.set_chromaticity(marked, white_y=0.351).base.raw[24] & 4
    assert not edit.set_base_features(marked, gamma=2.4).base.raw[24] & 4
    reject(edit.set_base_features, parse_edid(file(coords=colors["P3D65"][0])), srgb_default=True)
    reject(edit.set_base_features, parse_edid(file(gamma=121)), srgb_default=True)
    mono = bytes(8) + bytes.fromhex("5054")
    for i in range(8):
        bad = bytearray(mono)
        bad[i] = 0x10
        reject(validate_export, file(coords=mono, analog=True), file(coords=bad, analog=True), reason="monochrome")
        validate_export(file(coords=mono), file(coords=bad))


def check_srgb_transfer():
    # IEC 61966-2-1/A1 F.4-F.6 and F.9-F.11 include both central endpoints.
    # These are reference calculations. The editor stores declarations.
    def decode(value):
        if abs(value) <= 0.04045:
            return value / 12.92
        magnitude = ((abs(value) + 0.055) / 1.055) ** 2.4
        return -magnitude if value < 0 else magnitude

    def encode(value):
        if abs(value) <= 0.0031308:
            return 12.92 * value
        magnitude = 1.055 * abs(value) ** (1 / 2.4) - 0.055
        return -magnitude if value < 0 else magnitude

    for sign in (-1, 1):
        for encoded, linear in ((0.04045, 0.003130804953560371), (0.0404501, 0.003130815155192346),
                                (0.5, 0.21404114048223255)):
            assert isclose(decode(sign * encoded), sign * linear, abs_tol=1e-15, rel_tol=0)
        for linear, encoded in ((0.0031308, 0.040449936), (0.00313081, 0.040450034513346),
                                (0.5, 0.7353569830524495)):
            assert isclose(encode(sign * linear), sign * encoded, abs_tol=1e-15, rel_tol=0)
    # TS 102 728 V1.2.1 prints a joint RGB test against 0.00304.
    # It diverges both with a low neighbor and between the two cutoffs.
    sample = (0.0, 0.0031, 0.5)
    assert not all(c > 0.00304 for c in sample)
    assert 12.92 * sample[2] > 1 > encode(sample[2])
    assert encode(sample[1]) == 12.92 * 0.0031
    assert abs(encode(sample[1]) - (1.055 * 0.0031 ** (1 / 2.4) - 0.055)) > 1e-8
    # ISO 12640-2 section 5.2.2 and ITU-R BT.2380-2 Table 2.3 put every octet on the same branch.
    assert 10 / 255 < 0.040449936 < 0.04045 < 11 / 255
    # The rounded breakpoints differ, even though all eight-bit codes return.
    assert 0 < 0.04045 - encode(decode(0.04045)) < 3e-8
    for code in range(256):
        assert round(255 * encode(decode(code / 255))) == code
    # H.273 §8.2 defines transfer 13 by continuity of value and slope.
    alpha, beta = 1.055010718947587, 0.00304128256012752
    assert isclose(alpha * beta ** (1 / 2.4) - (alpha - 1), 12.92 * beta, rel_tol=1e-13)
    assert isclose(alpha / 2.4 * beta ** (1 / 2.4 - 1), 12.92, rel_tol=1e-13)
    assert beta < 0.0031308 and 12.92 * beta < 0.04045
    # CTA Table 83 has independent sRGB and sYCC601 bits. Neither edits
    # base gamma. Linear sRGB leaves 0.5 unchanged, unlike either curve.
    source = parse_edid(file(cta(), gamma=120))
    both = edit.set_colorimetry(source, srgb=True, sycc601=True)
    assert both.raw == file(cta(bytes.fromhex("e3050420")), gamma=120)
    assert decode(0.5) < 0.5 ** both.base.features.gamma < 0.5
    # E-EDID A1 §6.1 p.25 and A2 §6.3 pp.68-69. Use only bytes 17h-22h
    # from the examples. The earlier declaration survives explicit re-save.
    for revision, gamma, flags, value in ((3, 0x96, 0xEF, 2.5), (4, 0x78, 0x1E, 2.2)):
        raw = file(revision=revision, gamma=gamma, features=flags)
        parsed = parse_edid(raw)
        assert raw[0x17:0x23] == bytes([gamma, flags]) + SRGB
        assert parsed.base.features.srgb_default and parsed.base.features.gamma == value
        assert edit.set_base_features(parsed, srgb_default=True, gamma=value).raw == raw


def check_dtcdb():
    from edid_wizard.parser._cta_vesa import parse_display_transfer

    # VESA DTCDB 1.0 Table 1-1. The peak is implied, leaving 6, 14 or 30 stored increments.
    blank = parse_edid(file(cta()))
    for count, header, step in ((8, 0xA7, 146), (16, 0xAF, 68), (32, 0xBF, 33)):
        points = [step * i for i in range(count - 1)] + [1023]
        for channel, selector in enumerate((0, 0x40, 0x80, 0xC0)):
            wire = bytes((header, selector)) + bytes([step]) * (count - 2)
            doc = edit.set_display_transfer(blank, channel, points)
            curve = doc.cta.records[0].decoded
            assert doc.raw == file(cta(wire))
            assert (curve.channel, curve.points) == (channel, points)
    for length in range(32):
        if length not in (7, 15, 31):
            reject(parse_display_transfer, bytes(length), reason="7, 15 or 31")
    reject(parse_display_transfer, bytes.fromhex("3f ff ff ff c4 00 00"), reason="10-bit endpoint")

    # Tables 2-1 to 2-3. Normalize absolute measurements in hundredths of cd/m² before differencing.
    samples = (56, 321, 745, 1262, 1879, 2463, 3398, 4055, 4792, 5841, 6510, 7784, 8533, 9106, 9751, 10000)
    rounded = [(value * 1023 + 5000) // 10000 for value in samples]
    assert rounded[2] == 0x4C  # Table 2-2 binary. Its hex column and the stored bytes give 4Dh.
    published = bytes.fromhex("af 06 1b 2c 34 3f 3c 60 43 4b 6c 44 82 4d 3b 42")
    # Table 2-2 prints 2Bh in binary at sample 13. The adjacent levels and Table 2-3 agree on 3Bh.
    assert rounded[13] - rounded[12] == published[14] == 0x3B
    # In a 16-point curve bytes 2..15 cover samples 1..14, including the first increment.
    assert len(published[2:]) == len(rounded[1:-1]) == 14
    assert published[2] == rounded[1] - rounded[0] == 0x1B
    recalculated = published[:3] + bytes.fromhex("2b 35") + published[5:]
    for wire, points in ((published, [*rounded[:2], 0x4D, *rounded[3:]]), (recalculated, rounded)):
        raw = file(cta(wire))
        curve = parse_edid(raw).cta.records[0].decoded
        assert curve.channel == 0 and curve.points == points
        assert edit.set_display_transfer(blank, 0, points).raw == raw
        validate_export(raw, file(cta(wire), gamma=255))

    # CTA primary tag 5 differs from extended tag 5 (colorimetry).
    levels = [63, 318, 573, 828, 1022, 1022, 1022, 1023]
    block = edit.set_display_transfer(blank, 0, levels)
    assert block.raw == file(cta(bytes.fromhex("a7 3f ff ff ff c2 00 00")))
    assert block.cta.records[0].decoded.points == levels
    reject(edit.set_display_transfer, block, 1, levels, reason="only one transfer curve")
    reject(edit.set_display_transfer, blank, 0, [64, *levels[1:]], reason="0–63")
    reject(edit.set_display_transfer, blank, 0, [63, 319, *levels[2:]], reason="0–255")


def check_gamma():
    from edid_wizard.diagnostics import observations

    for revision in (3, 4):
        src = parse_edid(file(revision=revision))
        for code in range(255):
            gamma = (100 + code) / 100
            out = edit.set_base_features(src, gamma=gamma)
            assert out.raw == file(revision=revision, gamma=code) and out.base.features.gamma == gamma
        for code in (0, 1, 120, 254, 255):
            doc = parse_edid(file(revision=revision, gamma=code))
            assert any("Table 3.13" in note for note in observations(doc)) == (revision == 4 and code == 0)
        for invalid in (0.99, 2.205, 3.55):
            reject(edit.set_base_features, src, gamma=invalid)
        absent = edit.set_base_features(src, gamma_unspecified=True)
        assert absent.base.features.gamma is None and absent.base.raw[23] == 255
        if revision == 3:
            assert format_base_features(absent)["Gamma"] == "unspecified"
            validate_export(src.raw, absent.raw)
        else:
            assert "extension" in format_base_features(absent)["Gamma"]
            reject(validate_export, src.raw, absent.raw, reason="gamma 0xFF")
    curve = bytes.fromhex("a7 00 20 40 60 80 a0 c0")
    white = bytes.fromhex("000000fb00 0201505478 030b50548c 0a2020")
    for ext in (cta(curve), nested(curve), checksum(b"\x40\x01" + bytes(79) + bytes.fromhex("430440a0"))):
        validate_export(file(ext), file(ext, gamma=255))
        validate_export(file(ext, white=white), file(ext, white=white[:9] + b"\xff" + white[10:]))
    reject(validate_export, file(white=white), file(white=white[:10] + b"\x02" + white[11:]), reason="indices")
    # Proposed E-EDID Verification Guide Tables 3-49 and 3-51, active and unused white points.
    single = white[:10] + bytes(5) + white[15:]
    validate_export(file(white=white), file(white=single))
    stray = single[:14] + b"\xff" + single[15:]
    reject(validate_export, file(white=single), file(white=stray), reason="indices")
    for i in (9, 14):
        for code in (0, 254):
            numeric = white[:i] + bytes([code]) + white[i + 1:]
            validate_export(file(white=white), file(white=numeric))
        bad = white[:i] + b"\xff" + white[i + 1:]
        reject(validate_export, file(white=white), file(white=bad), reason="white point")
        # DI-EXT 51h mode 00 supplies no curve. Mode 01 stores up to 45
        # white samples with the final FFh endpoint implicit.
        for control, points in ((0, bytes(45)), (0x6D, bytes(range(0, 225, 5)))):
            info = checksum(b"\x40\x01" + bytes(79) + bytes([control]) + points)
            plain, linked = file(info, white=white), file(info, white=bad)
            if control:
                validate_export(plain, linked)
            else:
                reject(validate_export, plain, linked, reason="white point")
    hdr = cta(bytes.fromhex("e3 06 0f 01"))
    reject(validate_export, file(hdr), file(hdr, gamma=255), reason="gamma 0xFF")


def check_signals():
    blank = parse_edid(file(cta()))
    names = ("xvycc601", "xvycc709", "sycc601", "opycc601", "oprgb", "bt2020_cycc", "bt2020_ycc",
             "bt2020_rgb", "md0", "md1", "md2", "md3", "default_rgb", "srgb", "ictcp", "dci_p3")
    for bit, name in enumerate(names):
        wire = b"\xe3\x05" + (1 << bit).to_bytes(2, "little")
        source = file(cta(wire))
        doc = parse_edid(source)
        color = doc.cta.colorimetry
        assert color.metadata_profiles == ((1 << bit) >> 8) & 15
        assert {n for n in names if getattr(color, n, False)} == (set() if 8 <= bit <= 11 else {name})
        request = SimpleNamespace(colorimetry=[f"{name}=on"])
        if 9 <= bit <= 11:
            reject(edit.set_colorimetry, blank, **{name: True})
            reject(apply_modifications_from_args, blank, request, reason="Unknown key")
            for wrap in (cta, nested):
                reject(validate_export, file(wrap(bytes.fromhex("e3050000"))), file(wrap(wire)), reason="MD")
            changed = edit.set_colorimetry(doc, bt2020_rgb=True)
            assert changed.raw == file(cta(b"\xe3\x05\x80" + wire[3:]))
            assert not edit.set_colorimetry(doc, **{name: False}).cta.colorimetry.metadata_profiles
        else:
            assert edit.set_colorimetry(blank, **{name: True}).raw == source
            assert apply_modifications_from_args(blank, request).raw == source
    summary = format_colorimetry(parse_edid(file(cta(bytes.fromhex("e305e081")))))["Colorimetry"]
    assert all(k in summary for k in ("P3D65", "P3DCI", "BT.2020 RGB", "BT.2020 YCC", "BT.2020 cYCC", "MD0"))
    # BT.2020 Table 4 and CTA-861-I Table 83. Preserve the adjacent sRGB
    # declaration when setting or clearing any subset of byte 3 bits 5-7.
    modes = ("bt2020_cycc", "bt2020_ycc", "bt2020_rgb")
    for mask in range(8):
        enabled = {key: bool(mask & (1 << bit)) for bit, key in enumerate(modes)}
        original = parse_edid(file(cta(bytes([0xE3, 5, (mask ^ 7) << 5, 0x20]))))
        edited = edit.set_colorimetry(original, **enabled)
        assert edited.raw == file(cta(bytes([0xE3, 5, mask << 5, 0x20])))
        assert {key: getattr(edited.cta.colorimetry, key) for key in modes} == enabled
    fields = ("eotf_sdr", "eotf_hdr", "eotf_pq", "eotf_hlg")
    for flags in range(16):
        for sm in (0, 1):
            src = file(cta(bytes([0xE3, 6, flags, sm])))
            args = {key: bool(flags & (1 << i)) for i, key in enumerate(fields)}
            out = edit.set_hdr_static(blank, metadata_type1=bool(sm), **args)
            assert out.raw == src and out.cta.hdr_static.static_metadata_type1 == bool(sm)
            assert all(getattr(out.cta.hdr_static, k) == value for k, value in args.items())
    for wrap in (cta, nested):
        for bit in (*range(4, 8), *range(9, 16)):
            wire = b"\xe3\x06" + (0x104 | (1 << bit)).to_bytes(2, "little")
            raw = file(wrap(wire))
            validate_draft(raw)
            reject(validate_export, file(wrap(bytes.fromhex("e3060401"))), raw, reason="Reserved HDR")
            validate_candidate(raw, file(wrap(wire), gamma=121))
    extended = bytes.fromhex("e7068401800033cd")
    out = edit.set_hdr_static(parse_edid(file(cta(extended))), eotf_pq=False)
    assert out.raw == file(cta(bytes.fromhex("e7068001800033cd")))


def check_h273_signals():
    # H.273 Tables 2-4 identify the example input (primaries, transfer,
    # matrix). CTA-861-I Tables 82 and 96-98 supply the separate wire bytes.
    examples = {
        (1, 13, 0): ("srgb", "sRGB", "e3050020"),
        (1, 13, 5): ("sycc601", "sYCC601", "e3050400"),
        (9, 14, 0): ("bt2020_rgb", "BT.2020 RGB", "e3058000"),
        (9, 14, 9): ("bt2020_ycc", "BT.2020 YCC", "e3054000"),
        (9, 14, 10): ("bt2020_cycc", "BT.2020 cYCC", "e3052000"),
        # ITU-T H Supplement 19 Table 7 gives the five narrow-range HDR systems below.
        (9, 16, 9): ("bt2020_ycc", "BT.2020 YCC", "e3054000 e3060401"),
        (9, 18, 9): ("bt2020_ycc", "BT.2020 YCC", "e3054000 e3060801"),
        (9, 16, 0): ("bt2020_rgb", "BT.2020 RGB", "e3058000 e3060401"),
        (9, 18, 0): ("bt2020_rgb", "BT.2020 RGB", "e3058000 e3060801"),
        (9, 16, 14): ("ictcp", "ICtCp", "e3050040 e3060401"),
        # H.273 also defines HLG with ICtCp.
        (9, 18, 14): ("ictcp", "ICtCp", "e3050040 e3060801"),
    }
    source = parse_edid(file(cta()))
    hdr_signals = {}
    for signal, (field, label, wire) in examples.items():
        transfer = signal[1]
        encoded = file(cta(bytes.fromhex(wire)))
        parsed = parse_edid(encoded)
        assert format_colorimetry(parsed) == {"Colorimetry": label}, signal
        out = edit.set_colorimetry(source, **{field: True})
        if transfer in (16, 18):
            eotf = format_hdr(parsed)["HDR Static EOTF"]
            assert eotf == {16: "PQ", 18: "HLG"}[transfer], signal
            hdr_signals[signal] = label, eotf
            out = edit.set_hdr_static(out, eotf_pq=transfer == 16, eotf_hlg=transfer == 18, metadata_type1=True)
        else:
            assert not format_hdr(parsed), signal
        assert out.raw == encoded, signal

    # H Supplement 19 Tables 6 and 7. Include the fourth field explicitly.
    narrow = (
        (9, 14, 9, 0), (9, 14, 0, 0),
        (9, 16, 9, 0), (9, 18, 9, 0), (9, 16, 14, 0), (9, 16, 0, 0), (9, 18, 0, 0),
    )
    assert {s[:3] for s in narrow} == {s for s in examples if s[0] == 9} - {(9, 14, 10), (9, 18, 14)}
    assert all(s[3] == 0 for s in narrow)
    # ETSI TS 101 154 V2.10.1 §§5.14.4.4 and 5.14.6.4. Two HEVC
    # profiles can signal HLG differently. A VUI tuple alone cannot choose
    # a CTA flag. Pair each stream example with a separately selected sink.
    for vui, preferred, has_hlg in ((14, 18, True), (14, 14, False), (18, None, True)):
        assert (9, vui, 9, 0) in narrow
        effective = preferred if preferred is not None else vui
        example = parse_edid(file(cta(bytes.fromhex(examples[9, effective, 9][2]))))
        assert format_colorimetry(example) == {"Colorimetry": "BT.2020 YCC"}
        assert (format_hdr(example).get("HDR Static EOTF") == "HLG") == has_hlg
    # H.273 §8.3 equations 27-35. PNG §11.3.2.6 uses identity matrix and
    # full range in examples 1-2. The CTA flags do not encode these levels.
    for cicp, expected in (("09 10 00 01", "PQ"), ("09 12 00 01", "HLG")):
        primaries, transfer, matrix, full_range = bytes.fromhex(cicp)
        assert full_range == 1 and matrix == 0
        assert hdr_signals[primaries, transfer, matrix] == ("BT.2020 RGB", expected)
        assert (primaries, transfer, matrix, 0) in narrow
        for bits, limited, full in ((10, (64, 940), (0, 1023)), (12, (256, 3760), (0, 4095))):
            assert tuple((219 * v + 16) << (bits - 8) for v in (0, 1)) == limited
            assert tuple(((1 << bits) - 1) * v for v in (0, 1)) == full
    # BT.2100-3 Tables 5 and 7 and H.273 Table 3, transfer 18. Use the
    # published decimal constants, including their precision at scene white.
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    for scene, reference in ((0, 0), (1 / 48, 0.25), (1 / 12, 0.5), (0.18, 0.6723581325980925),
                             (0.5, 0.8716434713446153), (1, 0.9999999955365686)):
        encoded_value = sqrt(3 * scene) if scene <= 1 / 12 else a * log(12 * scene - b) + c
        assert isclose(encoded_value, reference, abs_tol=1e-14, rel_tol=0)
        recovered = encoded_value ** 2 / 3 if encoded_value <= 0.5 else (exp((encoded_value - c) / a) + b) / 12
        assert isclose(recovered, scene, abs_tol=1e-14, rel_tol=0)
    # H.273 equations 79-84. Equal L'M'S' gives zero chroma for either
    # ICtCp matrix. The response to (1/2, 1/4, 0) distinguishes them.
    for transfer, ct, cp, chroma in (
        (16, (6610, -13613, 7003), (17933, -17390, -543), (-393, 18476)),
        (18, (3625, -7465, 3840), (9500, -9212, -288), (-215, 9788)),
    ):
        assert sum(ct) == sum(cp) == 0
        assert tuple(2 * row[0] + row[1] for row in (ct, cp)) == chroma  # units of 1/16384
        assert hdr_signals[9, transfer, 14] == ("ICtCp", "PQ" if transfer == 16 else "HLG")


def check_dependencies():
    ic = bytes.fromhex("e3050040")
    source = file(cta())
    for tf in range(16):
        hdr = bytes([0xE3, 6, tf, 1])
        for first, second in ((ic, hdr), (hdr, ic)):
            for extensions in ((cta(first + second),), (cta(first), cta(second)), (cta(first), nested(second))):
                candidate = file(*extensions)
                if tf & 12:
                    validate_export(source, candidate)
                else:
                    reject(validate_export, source, candidate, reason="ICtCp")
    for a, b in (("e3060101", "e3060401"), ("e3058000", "e3058080")):
        first, other = bytes.fromhex(a), bytes.fromhex(b)
        src = file(cta(first), nested(other))
        swap = file(cta(other), nested(first))
        reject(validate_candidate, src, swap, reason="first block")
    old = file(cta(bytes.fromhex("e3060101")), nested(bytes.fromhex("e3060401 e3050000")))
    bad = file(cta(bytes.fromhex("e3060101")), nested(bytes.fromhex("e3060401") + ic))
    reject(validate_export, old, bad, reason="ICtCp")
    # CTA checks the first record. DRM overwrites both masks on the last one.
    all_hdr = bytes.fromhex("e3060f01")
    for missing in (1, 2, 4, 8, 256):
        limited = bytes.fromhex("e306") + (0x10F ^ missing).to_bytes(2, "little")
        for src, dst in (
            (file(cta(all_hdr + limited)), file(cta(all_hdr))),
            (file(cta(all_hdr), nested(limited)), file(cta(all_hdr), nested(all_hdr))),
            (file(nested(all_hdr + limited), cta(all_hdr)), file(nested(all_hdr), cta(all_hdr))),
        ):
            validate_export(src, dst)
            reject(validate_candidate, src, dst, reason="exposed by Linux DRM")
        validate_candidate(file(nested(all_hdr), cta(limited)), file(nested(all_hdr), cta(all_hdr)))


def check_luminance():
    seed = parse_edid(file(cta(bytes.fromhex("e3060401"))))
    # DisplayHDR CTS 1.2 Table 5-2 levels are numeric inputs only.
    # A nearest-code edit can round below the physical test level.
    for target, expected in ((400, 96), (500, 106), (600, 115), (1000, 138), (1400, 154)):
        out = edit.set_hdr_static(seed, max_luminance_cd_m2=target)
        assert out.raw == file(cta(bytes([0xE4, 6, 4, 1, expected])))
        peak = out.cta.hdr_static.max_luminance_cd_m2
        assert (peak < target) == (target in (500, 1000))
        assert 2 ** (-1 / 64) <= peak / target <= 2 ** (1 / 64)
    # iXBT DP captures. Replay just the two independent records in their
    # original order. The Aorus listing omits a later extension. None of
    # these desired-content fields represents a measured brightness.
    for before, wire, after, declared, codes in (
        ("72 1a0000 03033090008464024c029000000000", "e6060d01664f02", "",
         (455.515, 276.782), [100, 2, 76, 2]),  # Aorus CO49DQ
        ("", "e606070175751b", "", (630.392, 630.392), None),  # Dell U3225QE
        ("", "e6060701626004", "74 1a0000 030130f000840000000018010000000000",
         (417.710, 400.0), [0, 0, 0, 0]),  # Titan Army G27W9S
    ):
        meta = bytes.fromhex(wire)
        doc = parse_edid(file(cta(bytes.fromhex(before + wire + after))))
        active = doc.cta.hdr_static
        assert (active.max_luminance, active.max_frame_avg_luminance) == tuple(meta[4:6])
        for value, target in zip((active.max_luminance_cd_m2, active.max_frame_avg_luminance_cd_m2),
                                 declared, strict=True):
            assert isclose(value, target, rel_tol=0, abs_tol=0.0005)
        assert edit.set_hdr_static(doc, luminance_codes=list(meta[4:])).raw == doc.raw
        revised = edit.set_hdr_static(doc, max_luminance_cd_m2=800)
        assert revised.raw == file(cta(bytes.fromhex(before) + meta[:4] + b"\x80" + meta[5:] + bytes.fromhex(after)))
        amd = revised.cta.amd_vsdb
        assert (amd.luminance_codes if amd else None) == codes
    fixtures = rows("luminance.csv")
    assert len(fixtures) == 15
    for row in fixtures:
        wire = bytes.fromhex(row["wire_hex"])
        doc = parse_edid(file(cta(wire)))
        codes = list(wire[4:])
        assert edit.set_hdr_static(seed, luminance_codes=codes).raw == doc.raw
        hs = doc.cta.hdr_static
        assert [hs.max_luminance, hs.max_frame_avg_luminance, hs.min_luminance] == codes + [None] * (3 - len(codes))
        values = (hs.max_luminance_cd_m2, hs.max_frame_avg_luminance_cd_m2, hs.min_luminance_cd_m2)
        for key, result in zip(("peak_cd_m2", "frame_average_cd_m2", "minimum_cd_m2"), values, strict=True):
            if row[key] == "-":
                assert result is None, row
            else:
                assert isclose(result, float(row[key]), rel_tol=2e-14), row
    with localcontext() as ctx:
        ctx.prec = 55
        base = D(2)
        for _ in range(5):
            base = base.sqrt()
        for code in range(1, 256):
            # Use a different, positive average code to reveal slot interchange.
            peak, avg = 50 * base ** code, 50 * base ** (256 - code)
            low = peak * code * code / 6502500
            wire = bytes([0xE6, 6, 4, 1, code, 256 - code, code])
            data = parse_edid(file(cta(wire))).cta.hdr_static
            assert isclose(data.max_luminance_cd_m2, float(peak), rel_tol=2e-14)
            assert isclose(data.max_frame_avg_luminance_cd_m2, float(avg), rel_tol=2e-14)
            assert isclose(data.min_luminance_cd_m2, float(low), rel_tol=2e-14)
            out = edit.set_hdr_static(seed, max_luminance_cd_m2=float(peak), max_frame_avg_luminance_cd_m2=float(avg),
                                      min_luminance_cd_m2=float(low))
            assert out.raw == file(cta(wire)), code
    alone = edit.set_hdr_static(seed, max_frame_avg_luminance_cd_m2=400)
    assert alone.raw == file(cta(bytes.fromhex("e50604010060")))
    assert format_hdr(alone)["Max Luminance (cd/m²)"] == "unspecified"
    split = edit.set_hdr_static(seed, max_luminance_cd_m2=800)
    low = edit.set_hdr_static(split, min_luminance_cd_m2=0.32)
    assert low.raw == file(cta(bytes.fromhex("e6060401800033")))
    assert edit.set_hdr_static(split, min_luminance_cd_m2=8).raw == file(cta(bytes.fromhex("e60604018000ff")))
    # Opposite rounding directions produce the same peak code and relative ceiling.
    for request in (990, 1000):
        peak_only = edit.set_hdr_static(seed, max_luminance_cd_m2=request)
        for doc, fields in ((seed, {"max_luminance_cd_m2": request}), (peak_only, {})):
            encoded = edit.set_hdr_static(doc, min_luminance_cd_m2=9.92, **fields)
            assert encoded.raw == file(cta(bytes.fromhex("e60604018a00ff")))
            reject(edit.set_hdr_static, doc, min_luminance_cd_m2=10, reason="encoded peak", **fields)
    reject(edit.set_hdr_static, alone, min_luminance_cd_m2=0.32)
    reject(edit.set_hdr_static, seed, max_luminance_cd_m2=0)
    reject(edit.set_hdr_static, seed, luminance_codes=[1, 2, 3, 4])


def check_pq():
    # Every full-range code must increase. Invert the fixed decimal samples
    # with ST 2084's forward coding function instead of reusing the decoder.
    values = [_pq_luminance(i) for i in range(4096)]
    assert values[0] == 0 and values[-1] == 10000
    assert all(a < b for a, b in pairwise(values))
    # H.273 Table 3, transfer 16. Use its forward equation and independently
    # round back to the 12-bit grid, including the nonzero PQ offset at black.
    for index, value in enumerate(values):
        linear = (value / 10000) ** (1305 / 8192)
        encoded = ((107 + 2413 * linear) / (128 + 2392 * linear)) ** (2523 / 32)
        assert round(encoded * 4095) == index, index
    samples = rows("pq.csv")
    assert len(samples) == 15
    with localcontext() as ctx:
        ctx.prec = 60
        for sample in samples:
            index = int(sample["full_range_12bit"])
            light = D(sample["pq_cd_m2"])
            linear = (light / 10000) ** (D(2610) / 16384)
            signal = (D(3424) / 4096 + D(2413) / 128 * linear) / (1 + D(2392) / 128 * linear)
            assert round(4095 * signal ** (D(2523) / 32)) == index
            assert isclose(values[index], float(light), rel_tol=2e-12, abs_tol=1e-18), sample


def check_displayid():
    def panel(depth=0, gamma=120, levels=NO_LIGHT, mode=0):
        return record(0x21, bytes(8) + bytes([mode]) + bytes(12) + levels + bytes([depth, gamma]))

    def interface(mask=0, extra=b""):
        return record(0x26, bytes(6) + mask.to_bytes(2, "little") + bytes([len(extra)]) + extra)

    empty = parse_edid(file(did(panel())))
    for code, depth in enumerate((0, 6, 8, 10, 12, 16)):
        out = edit.set_displayid_parameters(empty, native_color_depth=depth)
        assert out.raw == file(did(panel(code)))
        assert out.displayid.display_params.native_color_depth == (depth or None)
    reject(edit.set_displayid_parameters, empty, native_color_depth=14)
    for raw in (6, 7, 8, 0x30, 0x80):
        reject(validate_export, empty.raw, file(did(panel(raw))), reason="DisplayID")
    inputs = record(0x26, bytes.fromhex("3f3f1f1f0000000000"))
    source = parse_edid(file(did(panel(4), inputs)))
    assert source.displayid.interface_features.rgb == (6, 8, 10, 12, 14, 16)
    limited = limit_color_depth(source, 10)
    assert limited.displayid.data_blocks[0].payload == panel(4)[3:]
    assert limited.displayid.interface_features.rgb == (6, 8, 10)
    reject(validate_candidate, file(did(panel(2))), file(did(panel(3))), reason="native depth")
    for code in range(255):
        out = edit.set_displayid_parameters(empty, gamma=(code + 100) / 100)
        assert out.raw == file(did(panel(gamma=code)))
        assert out.displayid.display_params.gamma == (code + 100) / 100
    assert edit.set_displayid_parameters(empty, clear_gamma=True).raw == file(did(panel(gamma=255)))
    validate_export(empty.raw, file(did(panel()), gamma=255))
    reject(validate_export, empty.raw, file(did(panel(gamma=255)), gamma=255), reason="gamma 0xFF")
    levels = bytes.fromhex("b05c d05f 0030")
    full = edit.set_displayid_parameters(
        empty, feature_bits=8, max_luminance=300, peak_luminance=500, min_luminance=0.125,
    )
    assert full.raw == file(did(panel(levels=levels, mode=8)))
    assert edit.set_displayid_parameters(full, clear_luminance=True).raw == empty.raw
    for mode in (8, 16, 32):
        reject(validate_export, empty.raw, file(did(panel(mode=mode))), reason="DisplayID")
    for light in (bytes(6), levels[:2] + NO_LIGHT[2:], NO_LIGHT[:2] + levels[2:]):
        reject(validate_export, empty.raw, file(did(panel(levels=light))), reason="three positive")
    assigned = ("sRGB", "BT.601", "BT.709 / BT.1886", "Adobe RGB", "DCI-P3", "BT.2020", "BT.2020 / PQ")
    for bit, label in enumerate(assigned):
        out = edit.set_displayid_interface(empty, create=True, color_eotf_flags=1 << bit)
        assert out.raw == file(did(panel(), interface(1 << bit)))
        assert out.displayid.interface_features.color_eotf_flags == 1 << bit
        assert format_displayid(out)["DID Color and EOTF 1"] == label
    both = file(did(interface(16, b"\x69"), record(0x81, bytes.fromhex("e3050080 e3060801"))))
    labels = format_displayid(parse_edid(both))
    assert labels["DID Color and EOTF 1"] == "DCI-P3, BT.2020 / HLG"
    assert "P3D65 and P3DCI" in labels["DID CTA Record 1 Colorimetry"]
    assert labels["DID CTA Record 2 HDR Static EOTF"] == "HLG"
    for bit in range(7, 16):
        reject(validate_export, empty.raw, file(did(panel(), interface(1 << bit))), reason="Reserved DisplayID")
    for code in range(256):
        if code // 16 <= 7 and code % 16 <= 10:
            out = edit.set_displayid_interface(empty, create=True, color_combinations=[code])
            assert out.raw == file(did(panel(), interface(extra=bytes([code]))))
            assert out.displayid.interface_features.color_combinations == (code,)
        else:
            reject(edit.set_displayid_interface, empty, create=True, color_combinations=[code])
    # DisplayID 2.1a Table 4-30 requires another block to define each
    # custom value. The following documents have only the interface block.
    original = file(did(interface(extra=b"\x68")))
    for code in (0x6A, 0x78, 0x7A):
        custom_block = did(interface(extra=bytes([code])))
        orphan = edit.set_displayid_interface(parse_edid(original), color_combinations=[code])
        assert orphan.raw == file(custom_block)
        validate_draft(orphan.raw)
        reject(validate_export, original, orphan.raw, reason="custom DisplayID")
        inherited = edit.set_base_features(orphan, gamma=2.21)
        assert inherited.raw == file(custom_block, gamma=121)
        validate_export(orphan.raw, inherited.raw)
    native = interface(extra=b"\x67")

    def split(gamma, params_first):
        ordered = (panel(gamma=gamma), native) if params_first else (native, panel(gamma=gamma))
        return file(did(ordered[0]), did(ordered[1], product=0))

    for params_first in (False, True):
        unspecified, specified = split(255, params_first), split(120, params_first)
        validate_export(unspecified, specified)
        reject(validate_export, specified, unspecified, reason="EOTF 7")


if __name__ == "__main__":
    check_coordinates()
    check_srgb_transfer()
    check_dtcdb()
    check_gamma()
    check_signals()
    check_h273_signals()
    check_dependencies()
    check_luminance()
    check_pq()
    check_displayid()
    print("color: 8 RGBW sets, EDID 1.3/1.4 and DisplayID 2.x gamma, CTA flags, 255 luminance codes, "
          "12 DTCDB layouts and 2 sample variants, 4096 PQ levels, 11 H.273 signal examples, "
          "256 DisplayID combinations, native depth and cross-section dependencies passed")
