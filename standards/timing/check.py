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
        assert printed == bytes.fromhex("c11868" if code == 0x31 else "0c2868"), row
        assert triple == printed[:2] + b"\x62", row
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
    from edid_wizard.parser import parse_standard_timing
    from edid_wizard.signals import standard_signal
    from edid_wizard.timing import calculate_timing

    table = rows("dmt", DMT_SHA)
    assert [int(row["id_hex"], 16) for row in table] == list(range(1, 89))
    assert set(DMT_MODES) == set(range(1, 89))
    assert {int(row["page"]) for row in table} == set(range(18, 106))
    pairs = {int(r["id_hex"], 16): bytes.fromhex(r["standard_hex"]) for r in table if r["standard_hex"]}
    assert pairs == DMT_STANDARD_CODES and len(pairs) == 49
    inverse = {raw: code for code, raw in pairs.items()}
    assert len(inverse) == len(pairs)
    # fbdev repeats 9500h for 2Eh and 2Fh with null mode pointers.
    # Both published DMT tables assign it only to normal blanking.
    assert 0x2E not in pairs and pairs[0x2F] == bytes.fromhex("9500")
    assert dmt_id_from_standard(bytes.fromhex("9500")) == 0x2F
    for revision in range(5):
        height, aspect = (1440, "1:1") if revision < 3 else (900, "16:10")
        std = parse_standard_timing(pairs[0x2F], revision)
        assert (std.h_active, std.v_active, std.aspect_ratio, std.refresh_rate) == (1440, height, aspect, 60)
        signal = standard_signal(pairs[0x2F], revision)
        assert (signal.width, signal.height) == (1440, height)
        if revision >= 3:
            assert signal.pixel_clock_khz == 106500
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


def standard_rates():
    from edid_wizard.timing import MarginTiming, calculate_cvt, calculate_cvt_rb, calculate_timing

    # CVT 1.2 §3.3. Nominal CRT rates, before clock quantization.
    for rate, ht, vt, clock in ((50, 2544, 1114, 141500), (60, 2576, 1120, 173000),
                                (75, 2608, 1130, 220750), (85, 2624, 1137, 253250)):
        mode = calculate_cvt(1920, 1080, rate)
        assert (mode.h_total, mode.v_total, mode.pixel_clock_khz) == (ht, vt, clock), rate

    # §§5.2–5.4 at 1.8% per edge. 540 lines per field yield nine border lines.
    # Store one border per field in the DTD. Keep addressable pixels separate.
    for calculate, interlaced, ht, vt, clock, vb in (
        (calculate_cvt, False, 2656, 1160, 184500, 42),
        (calculate_cvt_rb, False, 2144, 1150, 147750, 32),
        (calculate_cvt, True, 2512, 1163, 87500, 23),
        (calculate_cvt_rb, True, 2144, 1149, 73750, 16),
    ):
        mode = calculate(1920, 1080, 60, interlaced=interlaced, margins=True)
        assert isinstance(mode, MarginTiming)
        assert (mode.h_margin, mode.v_margin) == (32, 18 if interlaced else 19)
        assert (mode.h_total, mode.v_total, mode.pixel_clock_khz) == (ht, vt, clock)
        wire = mode.as_dtd()
        assert (wire["h_active"], wire["h_border"]) == (1920, 32)
        assert (wire["v_active"], wire["v_border"]) == ((540, 9) if interlaced else (1080, 19))
        assert (wire["v_blanking"], wire["v_sync_width"]) == (vb, 5)
    # CVT 1.2 Errata E2 §3.4.3 item 3 requires zero margins on RB2.
    reject(calculate_timing, 1920, 1080, 60, method="cvt-rb2", margins=True)


def gtf_inputs():
    """GTF 1.1 §§7.3–7.6. The vertical-rate vectors in formulas() also cover fractional rates."""
    from edid_wizard.timing import MarginTiming, calculate_gtf, calculate_timing

    # NVIDIA DRIVE OS, Headless Mode, printed p.746. The clock is displayed in MHz to two decimals.
    # Solving the printed 67.08 kHz gives 172798.08 kHz before rounding to kHz.
    for options, clock in (({"refresh_hz": 60}, 172798), ({"h_rate_khz": Fraction(1677, 25)}, 172798),
                           ({"pixel_clock_khz": 172800}, 172800)):
        t = calculate_gtf(1920, 1080, **options)
        assert t.pixel_clock_khz == clock
        assert (t.h_total, t.v_total, t.h_sync_positive, t.v_sync_positive) == (2576, 1118, False, True)
        assert (t.h_active + t.h_front_porch, t.h_total - t.h_back_porch) == (2040, 2248)
        assert (t.v_active + t.v_front_porch, t.v_total - t.v_back_porch) == (1081, 1084)

    # Appendix A. If a synthesizer offers a 10 kHz grid, use the nearest
    # achievable clock as the sole defining input for the second pass.
    first = calculate_timing(1920, 1080, 60, method="gtf", dtd=True)
    second = calculate_gtf(1920, 1080, pixel_clock_khz=first.pixel_clock_khz)
    assert first.pixel_clock_khz == 172800 and (second.h_total, second.v_total) == (2576, 1118)
    assert second.refresh_rate == 172800000 / (2576 * 1118) and second.refresh_rate != 60

    # §7.5 steps 6 and 7 repeat the margins in the root. The two input paths
    # select different totals at the same final line frequency of 62.5 kHz.
    for options, ht, clock, sync in (({"h_rate_khz": Fraction(125, 2)}, 2656, 166000, 216),
                                     ({"pixel_clock_khz": 165000}, 2640, 165000, 208)):
        t = calculate_gtf(1920, 1080, margins=True, **options)
        assert isinstance(t, MarginTiming)
        assert (t.h_margin, t.v_margin, t.h_total, t.v_total) == (32, 19, ht, 1153)
        assert (t.h_sync_width, t.h_front_porch, t.v_blanking) == (sync, 120, 35)
        assert t.pixel_clock_khz == clock and 2 * clock == 125 * ht
        assert (t.as_dtd()["h_border"], t.as_dtd()["v_border"]) == (32, 19)
        reject(t.as_displayid, 7)

    # At 52.272 MHz, 1024 active plus 296 ideal blank pixels exactly reaches
    # the midpoint between 18 and 19 double cells. §7.2 rounds the tie up.
    for clock, ht in ((52271, 1312), (52272, 1328), (52273, 1328)):
        assert calculate_gtf(1024, 768, pixel_clock_khz=clock).h_total == ht

    # Interlaced API rates are per field. §7.6 adds one full-frame line across
    # the two fields. E-EDID Table 3.21 stores one border per side per field.
    for options, ht, vt, clock in (({"refresh_hz": 60}, 2528, 1161, 88050),
                                   ({"h_rate_khz": Fraction(135, 4)}, 2512, 1161, 84780),
                                   ({"pixel_clock_khz": 74250}, 2464, 1157, 74250)):
        t = calculate_gtf(1920, 1080, interlaced=True, margins=True, **options)
        assert isinstance(t, MarginTiming)
        assert (t.h_margin, t.v_margin, t.h_total, t.v_total, t.pixel_clock_khz) == (32, 20, ht, vt, clock)
        wire = t.as_dtd()
        assert (wire["v_active"], wire["v_border"], wire["v_front_porch"], wire["v_sync_width"]) == (540, 10, 1, 3)
        assert 2 * (wire["v_active"] + wire["v_blanking"] + 2 * wire["v_border"]) + 1 == vt


def secondary_gtf():
    from edid_wizard import _implicit
    from edid_wizard.parser.base import parse_range_limits

    # E-EDID A2 Table 3.27. Exercise descriptor offsets, including the reserved byte.
    prefix = bytes.fromhex("00 00 00 fd 00 1e 82 14 b4 1e 02 00")
    # GTF 1.1 §6 example coefficients. The example's 85 kHz is not a whole number of 2 kHz steps.
    curve = bytes.fromhex("50 10 0e 80 46")  # C = 40, M = 3600, K = 128, J = 35

    # E-EDID A1 §6.1 p.27, descriptor at 6Ch. The breakpoint here is exactly 80 kHz.
    sample = parse_range_limits(bytes.fromhex("00 00 00 fd 00 30 a0 1e 79 1c 02 00 28 50 10 0e 80 46"), 3)
    assert (sample.min_v_rate_hz, sample.max_v_rate_hz, sample.min_h_rate_khz,
            sample.max_h_rate_khz, sample.max_pixel_clock_mhz) == (48, 160, 30, 121, 280)
    assert (sample.timing_support, sample.formula_data) == (2, bytes((0, 40)) + curve)
    mode = _implicit.standard(1600, 900, 100, 3, sample, True, drm=True)
    assert (mode.pixel_clock_khz, mode.h_total, mode.v_total) == (186109, 1952, 953)

    def resolve(revision, start, coefficients, rate=100):
        raw = prefix + bytes([start]) + coefficients
        limits = parse_range_limits(raw, revision)
        assert (limits.timing_support, limits.formula_data) == (2, raw[11:])
        return _implicit.standard(1600, 900, rate, revision, limits, True, drm=True)

    for revision in (3, 4):
        # DRM rounds to 93, 94 and 95 kHz. Equality at 94 stays on the default curve.
        for rate, start, clk, pixels, hf, hs, vt, second in (
            (98, 47, 204596, 2192, 120, 176, 952, False),
            (99, 47, 206793, 2192, 120, 176, 953, False),
            (100, 47, 186109, 1952, 16, 160, 953, True),
            (100, 48, 208991, 2192, 120, 176, 953, False),
        ):
            m = resolve(revision, start, curve, rate)
            assert (m.pixel_clock_khz, m.h_total, m.h_front_porch, m.h_sync_width, m.v_total,
                    m.h_sync_positive, m.v_sync_positive) == (clk, pixels, hf, hs, vt, second, not second)
        # Table 3.27 permits a zero breakpoint, K and M. GTF 1.1 p.11 gives C'=J when K=0.
        flat = bytes.fromhex("50 10 0e 00 28")
        zero = resolve(revision, 0, flat)
        assert (zero.pixel_clock_khz, zero.h_total) == ((208991, 2192) if revision == 3 else (190686, 2000))
        for coefficients in (flat, bytes.fromhex("3c 00 00 80 14"), bytes.fromhex("2d 58 02 80 2e")):
            m = resolve(revision, 47, coefficients)
            assert (m.pixel_clock_khz, m.h_total, m.h_front_porch, m.h_sync_width, m.v_total,
                    m.h_sync_positive, m.v_sync_positive) == (190686, 2000, 40, 160, 953, True, False)
        # Figure 4 allows J above C. K=0 and J=40 yield 40 percent blanking.
        high = resolve(revision, 47, bytes.fromhex("3c 58 02 00 50"))
        assert (high.pixel_clock_khz, high.h_total, high.h_front_porch, high.h_sync_width) == (254756, 2672, 320, 216)
        # Halving either 2C or 2J too early changes the first clock. The next vector uses K = 183.
        for data, clk, pixels in (("51 10 0e 80 47", 189160, 1984), ("53 2b 08 b7 39", 193736, 2032)):
            m = resolve(revision, 47, bytes.fromhex(data))
            assert (m.pixel_clock_khz, m.h_total, m.h_sync_positive, m.v_sync_positive) == (clk, pixels, True, False)

    # D1 28 at a 126 kHz breakpoint. Separate the EDID arithmetic from Linux's 32-bit product.
    wide = parse_range_limits(bytes.fromhex("00 00 00 fd 00 1e 82 14 b4 3c 02 00 3f 63 28 23 80 78"), 4)
    for linux, clock, total in ((False, 302980, 2384), (True, 522589, 4112)):
        observed = _implicit.standard(1920, 1200, 100, 4, wide, True, drm=linux)
        assert (observed.pixel_clock_khz, observed.h_total, observed.v_total) == (clock, total, 1271)


def rb2_minimum():
    from edid_wizard.modifier._displayid_formula import type10_descriptor
    from edid_wizard.signals import displayid_signals

    # DisplayID 2.1a Table 4-23. Keep the same raster, rate and stride while flipping byte 7 bit 0.
    start = bytes.fromhex("02 7f 07 37 04 3b")
    options = dict(width=None, height=None, refresh_hz=None, method=None, h_blank=None,
                   early_vsync=None, video_optimized=None, ycbcr420=None, stereo=None)
    for bit, minimum, lines, clock in ((0, 460, 1111, 133320), (1, 300, 1100, 132000)):
        raw = start + bytes([0, bit])
        for prior in (start, start + bytes([0, 1 - bit])):
            actual = type10_descriptor(prior, cta=False, min_vblank_us=minimum, **options)
            assert actual == (raw if bit or len(prior) == 8 else start)
            (_, mode, _), = displayid_signals(0x2A, (len(actual) - 6) << 4, actual)
            assert (mode.h_total, mode.v_total, mode.pixel_clock_khz) == (2000, lines, clock)
    reject(type10_descriptor, start, cta=True, min_vblank_us=300, **options)
    reject(type10_descriptor, start, cta=False, min_vblank_us=320, **options)


def generator_differences():
    from math import ceil

    from edid_wizard.modes import DMT_MODES, DMT_STANDARD_CODES, dmt_id_from_standard
    from edid_wizard.timing import calculate_cvt_rb3

    # v4l-utils 1.32.0 parse-base-block.cpp. Compare the published entries to the decoder's pulse edges.
    assert DMT_STANDARD_CODES[0x11] == bytes.fromhex("614a")
    assert dmt_id_from_standard(bytes.fromhex("614c")) is None
    for code, decoder, difference in ((0x43, (1395, 1399, 1473), (0, 0, 1)),
                                      (0x4B, (1442, 1445, 1523), (1, 2, 2))):
        m = DMT_MODES[code]
        start = m.height + m.v_front_porch
        actual = (start, start + m.v_sync_width, m.v_total)
        assert tuple(a - b for a, b in zip(actual, decoder, strict=True)) == difference

    # CVTv2.1 U29, U77, U32, U37 versus CVT 2.1 §4.2 steps 4–7.
    rate = 240 * Fraction(20007, 20000)
    period = 1_000_000 / rate
    workbook = 2160 + ceil(565 * 2160 / (period - 565))
    written = 2160 + ceil(565 * 2160 / (period - 460))
    assert (workbook, ceil(3920 * workbook * rate / 1000)) == (2499, 2351883)
    assert (written, ceil(3920 * written * rate / 1000)) == (2490, 2343412)

    # calc-gtf-cvt.cpp uses the nominal rate and floor-plus-one for RB3.
    for w, h, hz, blank, decoder, standard in (
        (1920, 1080, 60, 460, (1111, 133320), (1111, 133367)),
        (3840, 2160, 240, 565, (2499, 2351060), (2490, 2343412)),
    ):
        lines = h + blank * h * hz // (1_000_000 - blank * hz) + 1
        assert (lines, ceil(Fraction((w + 80) * lines * hz, 1000))) == decoder
        mode = calculate_cvt_rb3(w, h, hz, h_blank=80, min_vblank_us=blank)
        assert (mode.v_total, mode.pixel_clock_khz) == standard


def implementations():
    from edid_wizard import _implicit
    from edid_wizard.timing import calculate_timing

    # The same raster has different sync polarities in VESA and Linux DRM v6.16.
    for drm in (False, True):
        hd = _implicit.standard(1920, 1080, 60, 4, None, True, drm=drm)
        assert hd.code == 0x52 and (hd.h_sync_positive, hd.v_sync_positive) == (not drm, not drm)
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
    standard_rates()
    gtf_inputs()
    secondary_gtf()
    rb2_minimum()
    cases = type_x()
    generator_differences()
    implementations()
    print(f"Timing OK. 88 DMT modes, 49 pairs, 28 F8 codes, 46 DMT formula matches, "
          f"{vectors} formula vectors and {cases} RB3 combinations.")


if __name__ == "__main__":
    main()
