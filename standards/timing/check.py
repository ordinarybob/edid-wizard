"""Verify DMT and timing calculations offline against independent numeric records."""

from __future__ import annotations

import csv
import hashlib
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
DMT_SHA = "8c333cf1ae924cd274ec33f8e136e4296225012cd4d096634cc537419134b6a3"
FORMULA_SHA = "b6d4dad7439f0e9bbdc8b5fc9e3747d292c969337f1407e70d9b9fd5c24d5769"
FIELDS = ("clock_khz", "width", "h_start", "h_end", "h_total", "h_positive",
          "height", "v_start", "v_end", "v_total", "v_positive")


def rows(name, digest=None):
    path = HERE / f"{name}.csv"
    if digest:
        data = path.read_bytes().replace(b"\r\n", b"\n")
        assert hashlib.sha256(data).hexdigest() == digest, f"Review changed timing data in {path.name}"
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def reject(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError(f"{fn.__name__} accepted {args!r} {kwargs!r}")


def compare(row, mode):
    """Support a VideoMode, TimingParams or resolved Signal. Use absolute pulse edges."""
    label = row.get("id_hex") or (row["method"], row["case"], row["input_width"])
    if hasattr(mode, "sync"):
        hf, hs, vf, vs, hp, vp = mode.sync
        w, h = mode.width, mode.height
    else:
        hf, hs = mode.h_front_porch, mode.h_sync_width
        vf, vs = mode.v_front_porch, mode.v_sync_width
        hp, vp = mode.h_sync_positive, mode.v_sync_positive
        w, h = (mode.width, mode.height) if hasattr(mode, "width") else (mode.h_active, mode.v_active)
    actual = (mode.pixel_clock_khz, w, w + hf, w + hf + hs, mode.h_total, int(hp),
              h, h + vf, h + vf + vs, mode.v_total, int(vp))
    errors = {key: (int(row[key]), value) for key, value in zip(FIELDS, actual, strict=True)
              if int(row[key]) != value}
    assert not errors, (label, "expected / observed", errors)
    assert mode.interlaced == (row["scan"] == "i"), label
    exact = mode.pixel_clock_khz * (2000 if mode.interlaced else 1000) / (mode.h_total * mode.v_total)
    if hasattr(mode, "hz"):
        assert mode.hz == exact, label
    elif hasattr(mode, "actual_refresh_hz"):
        assert mode.actual_refresh_hz == exact, label
    else:
        assert mode.refresh_rate == exact, label


def base():
    from edid_wizard.parser import parse_edid

    block = bytearray(128)
    block[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    block[16:25] = bytes([1, 34, 1, 4, 128, 53, 30, 120, 2])
    block[38:54] = b"\x01" * 16
    block[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 fd 1e 11 00 00 1e")
    block[72:126] = bytes.fromhex("00 00 00 10").ljust(18, b"\0") * 3
    block[-1] = -sum(block) % 256
    return parse_edid(bytes(block))


def codes(row, doc):
    from edid_wizard.modifier.base import set_cvt_timings, set_standard_timings
    from edid_wizard.parser import parse_cvt_timing, parse_standard_timing
    from edid_wizard.signals import cvt_signals, displayid_signals

    code = int(row["id_hex"], 16)
    pair = bytes.fromhex(row["standard_hex"])
    for flags, data in [(0, bytes([code]))] + ([(8, pair)] if pair else []):
        (slot, signal, resolved), = displayid_signals(0x23, flags, data)
        assert (slot, resolved, signal.nominal_hz) == (0, code, float(row["field_hz"])), row
        compare(row, signal)
    w, h, aspect = int(row["width"]), int(row["height"]), row["aspect"]
    if pair:
        rate = int(row["field_hz"])
        std = parse_standard_timing(pair, 4)
        assert (std.h_active, std.v_active, std.aspect_ratio, std.refresh_rate) == (w, h, aspect, rate), row
        assert set_standard_timings(doc, [(w, aspect, rate)]).raw[38:40] == pair, row
    if not row["f8_hex"]:
        return
    triple = bytes.fromhex(row["f8_hex"])
    printed = bytes.fromhex(row["table_cvt_hex"])
    if code in (0x31, 0x3C):
        assert triple == printed[:2] + b"\x62" and printed[2] == 0x68, row
        reject(parse_cvt_timing, printed)
    else:
        assert triple == printed, row
    rate = int(row["field_hz"])
    rb = row["rb"] == "1"
    params = (h, aspect, rate, [] if rb else [rate], rb)
    cvt = parse_cvt_timing(triple)
    assert cvt.h_active == w, row
    assert (cvt.v_active, cvt.aspect_ratio, cvt.preferred_rate, cvt.rates, cvt.reduced_blanking) == params, row
    descriptor = bytes.fromhex("00 00 00 f8 00 01") + triple + bytes(9)
    assert set_cvt_timings(doc, [params]).raw[72:90] == descriptor, row
    (_, signal), = cvt_signals(triple)
    compare(row, signal)


def dmt():
    from edid_wizard.modes import DMT_MODES, DMT_STANDARD_CODES, dmt_id_from_standard
    from edid_wizard.timing import calculate_timing

    table = rows("dmt", DMT_SHA)
    assert [int(row["id_hex"], 16) for row in table] == list(range(1, 89))
    assert set(DMT_MODES) == set(range(1, 89))
    assert {int(row["page"]) for row in table} == set(range(18, 106))
    pairs = {int(r["id_hex"], 16): bytes.fromhex(r["standard_hex"]) for r in table if r["standard_hex"]}
    assert pairs == DMT_STANDARD_CODES and len(pairs) == 49
    inverse = {raw: code for code, raw in pairs.items()}
    assert len(inverse) == len(pairs)
    for n in range(65536):
        raw = n.to_bytes(2, "big")
        assert dmt_id_from_standard(raw) == inverse.get(raw), raw.hex()
    assert sum(bool(row["f8_hex"]) for row in table) == 28
    doc = base()
    generated = 0
    for row in table:
        code = int(row["id_hex"], 16)
        mode = DMT_MODES[code]
        compare(row, mode)
        assert (mode.code, mode.aspect, mode.refresh_hz, mode.pixel_repetition, mode.reduced_blanking) == (
            code, row["aspect"], float(row["field_hz"]), 1, row["rb"] == "1"
        ), row
        for axis in ("h", "v"):
            border = int(row[axis + "_border"])
            assert border == (8 if code in (4, 5) else 0)
            assert min(getattr(mode, axis + "_front_porch"), getattr(mode, axis + "_back_porch")) >= border
        codes(row, doc)
        if row["formula"] != "none":
            generated += 1
            optimized = code == 0x58
            t = calculate_timing(int(row["width"]), int(row["height"]), 60 if optimized else int(row["field_hz"]),
                                 method=row["formula"], video_optimized=optimized)
            compare(row, t)
    assert generated == 46


def formulas():
    from edid_wizard import timing
    from edid_wizard.signals import displayid_signals

    vectors = rows("formulas", FORMULA_SHA)
    methods = {"gtf": timing.calculate_gtf, "cvt": timing.calculate_cvt, "cvt-rb": timing.calculate_cvt_rb,
               "cvt-rb2": timing.calculate_cvt_rb2}
    for row in vectors:
        name = row["method"]
        w, h, rate = int(row["input_width"]), int(row["height"]), Fraction(row["field_hz"])
        interlaced = row["scan"] == "i"
        if name == "type-x-rb2":
            data = (b"\x02" + (w - 1).to_bytes(2, "little") + (h - 1).to_bytes(2, "little")
                    + (int(rate) - 1).to_bytes(2, "little"))
            minimum = int(row["vblank_us"])
            assert minimum in (300, 460) and int(row["hblank_px"]) == 80
            if minimum == 300:
                data += b"\x01"
            (_, signal, _), = displayid_signals(0x2A, (len(data) - 6) << 4, data)
            compare(row, signal)
            continue
        if name == "cvt-rb3":
            t = timing.calculate_cvt_rb3(w, h, rate, h_blank=int(row["hblank_px"]),
                                         min_vblank_us=int(row["vblank_us"]), early_vsync=row["early"] == "1")
        else:
            kwargs = {"interlaced": interlaced}
            if name == "cvt-rb2":
                kwargs["video_optimized"] = row["video_optimized"] == "1"
            t = methods[name](w, h, rate, **kwargs)
            assert t == timing.calculate_timing(w, h, rate, method=name, **kwargs), row
        compare(row, t)
        if interlaced:
            fields = t.as_dtd()
            assert 2 * fields["v_active"] == h
            assert 2 * fields["v_blanking"] + 1 == int(row["v_total"]) - h
            assert 2 * fields["v_front_porch"] == int(row["v_start"]) - h
            assert 2 * fields["v_sync_width"] == int(row["v_end"]) - int(row["v_start"])
            assert fields["pixel_clock_khz"] == (int(row["clock_khz"]) + 5) // 10 * 10
            assert t.as_displayid(7)["v_active"] == h
    for name in methods:
        reject(timing.calculate_timing, 1920, 1079, 60, method=name, interlaced=True)
        reject(timing.calculate_timing, 1920, 1080, 2500, method=name)
    reject(timing.calculate_timing, 1280, 720, 60, method="cvt-rb", video_optimized=True)
    reject(timing.calculate_gtf, 1024, 768, 5)
    return len(vectors)


def type_x():
    from edid_wizard.modifier._displayid_formula import type10_descriptor
    from edid_wizard.signals import displayid_signals
    from edid_wizard.timing import calculate_cvt_rb3

    # CTA-I Tables 115-117. In the high group delta codes 6 and 7 decrease HBlank.
    horizontal = (80, 88, 96, 104, 112, 120, 128, 136, 160, 168, 176, 184, 192, 200, 152, 144)
    vertical = (460, 495, 530, 565, 600, 635, 670, 705, 300, 320, 340, 360, 380, 400, 420, 440)
    start = bytes.fromhex("03 7f 07 37 04 3b")
    count = 0
    for i, hblank in enumerate(horizontal):
        for j, interval in enumerate(vertical):
            for early in (False, True):
                options = dict(width=1920, height=1080, refresh_hz=320, method="cvt-rb3", h_blank=hblank,
                               min_vblank_us=interval, early_vsync=early, video_optimized=None, ycbcr420=None,
                               stereo=None)
                flags = 3 + 16 * (i // 8) + 8 * early
                extra = 1 + (i % 8) * 4 + (j % 8) * 32
                raw = bytes([flags, 127, 7, 55, 4, 63, extra]) + (b"\x01" if j >= 8 else b"")
                assert type10_descriptor(start, cta=False, **options) == raw, options
                if j < 8:
                    assert type10_descriptor(start, cta=True, **options) == raw, options
                else:
                    reject(type10_descriptor, start, cta=True, **options)
                (_, mode, _), = displayid_signals(0x2A, (len(raw) - 6) << 4, raw)
                # Integer form of CVT 2.1 section 4.2 at 320 Hz plus 350 ppm.
                hz_milli = 320112
                divisor = 10**9 - (460 if j < 8 else 300) * hz_milli
                lines = -(-interval * 1080 * hz_milli // divisor)
                ht, vt = 1920 + hblank, 1080 + lines
                clk = -(-hz_milli * ht * vt // 10**6)
                vf = lines - 8 - (lines // 2 if early else 6)
                assert (mode.h_total, mode.v_total, mode.pixel_clock_khz, mode.sync) == (
                    ht, vt, clk, (8, 32, vf, 8, 1, 0)
                ), options
                count += 1
    for kw in ({"h_blank": 72}, {"h_blank": 81}, {"h_blank": 208}, {"min_vblank_us": 299},
               {"min_vblank_us": 441}, {"min_vblank_us": 459}, {"min_vblank_us": 706}):
        reject(calculate_cvt_rb3, 1920, 1080, 60, **kw)
    return count


def implementations():
    from edid_wizard import _implicit
    from edid_wizard.parser.models import DisplayRangeLimits
    from edid_wizard.timing import calculate_timing

    # The same raster has different sync polarities in VESA and Linux DRM v6.16.
    for drm in (False, True):
        hd = _implicit.standard(1920, 1080, 60, 4, None, True, drm=drm)
        assert hd.code == 0x52 and (hd.h_sync_positive, hd.v_sync_positive) == (not drm, not drm)
    # Same secondary curve, opposite sides of the 95 kHz rounded line frequency.
    for start, clk, pixels, hf, hs, second in [(47, 186109, 1952, 16, 160, True), (48, 208991, 2192, 120, 176, False)]:
        curve = bytes([0, start, 80, 16, 14, 128, 70])
        limits = DisplayRangeLimits(30, 130, 20, 180, 300, 2, curve)
        m = _implicit.standard(1600, 900, 100, 3, limits, True, drm=True)
        assert (m.pixel_clock_khz, m.h_total, m.h_front_porch, m.h_sync_width, m.v_total,
                m.h_sync_positive, m.v_sync_positive) == (clk, pixels, hf, hs, 953, second, not second)
    for name in ("cvt", "cvt-rb"):
        assert calculate_timing(640, 480, 30, method=name).v_back_porch == 7
        assert calculate_timing(640, 480, 30, method=name + "-standard").v_back_porch == 6
    for name in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
        profile = calculate_timing(1366, 768, 60, method=name + "-standard")
        assert profile.h_active == 1366
        requested = 60 * profile.h_total * profile.v_total
        assert (profile.pixel_clock_khz - 1) * 1000 < requested <= profile.pixel_clock_khz * 1000


def main():
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("Run python3 -I -B check.py SOURCE_DIR without optimization")
    source = Path(sys.argv[1]).resolve()
    if not (source / "edid_wizard" / "timing.py").is_file():
        raise SystemExit("SOURCE_DIR must contain edid_wizard/timing.py")
    sys.path.insert(0, str(source))
    dmt()
    vectors = formulas()
    cases = type_x()
    implementations()
    print(f"Timing OK. 88 DMT modes, 49 pairs, 28 F8 codes, 46 DMT formula matches, "
          f"{vectors} formula vectors and {cases} RB3 combinations.")


if __name__ == "__main__":
    main()
