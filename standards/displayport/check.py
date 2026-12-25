"""Repeat the DisplayPort EDID and DisplayID probes without hardware access."""
from __future__ import annotations

import csv
import sys
from fractions import Fraction
from itertools import product
from math import isclose
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard/parser/displayid.py").is_file():
    raise SystemExit("Expected an EDID Wizard source or installation directory")
sys.path.insert(0, str(ROOT))

from edid_wizard._capabilities import drm_mso
from edid_wizard.modifier._adaptive import drm_vrr_range
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import _displayport
from edid_wizard.signals import inventory
from edid_wizard.validation import displayid_adaptive_ranges, validate_candidate, validate_export


def checked(prefix):
    return prefix + bytes((-sum(prefix) & 255,))


def base(interface, continuous=0, extensions=0):
    data = bytearray(127)
    data[:10] = bytes.fromhex("00 ffffffffffff 00 220d")
    data[18:21] = bytes((1, 4, interface))
    data[24] = continuous
    data[38:54] = b"\x01" * 16
    data[126] = extensions
    return data


def ranges():
    with (HERE / "ranges.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 10
    for r in rows:
        data = base(int(r["input"], 16), int(r["continuous"]))
        data[54:72] = bytes((0, 0, 0, 253, int(r["offset"]), int(r["low"]), int(r["high"]),
                            30, 250, 60, int(r["formula"]), 10)) + b" " * 6
        doc = parse_edid(bytes(checked(data)))
        assert (doc.base.features.video_input.interface == "DisplayPort") == (r["input"][-1] == "5")
        expected = None if r["first"] == "-" else (int(r["first"]), int(r["last"]))
        assert drm_vrr_range(doc) == expected, r


def masks():
    # Independent sets, including both interpretations of unspecified RGB.
    controls = {bytes((rgb + interface, second)): (name, default, streams, overlap)
                for rgb, default in [(0, "sRGB"), (128, "native")]
                for interface, name in [(0, "eDP"), (1, "DisplayPort")]
                for mode, streams in [(0, 1), (32, 2), (64, 4)]
                for overlap in range(9)
                for second in [mode + overlap] if not interface or second == 0}
    targets = {bytes((whole, fraction)): whole + fraction / 16
               for whole in range(8, 17) for fraction in range(16)}
    # DisplayID 2.0 E9 Table B-1 lists zero as an integer field value.
    targets.update({bytes((0, fraction)): None for fraction in range(16)})
    assert len(controls) == 56 and len(targets) == 160
    for part, accepted in ((bytes.fromhex("3a0292"), controls), (bytes.fromhex("3a02920100"), targets)):
        for pair in range(65536):
            bits = pair.to_bytes(2, "big")
            try:
                row = _displayport(part + bits)
            except ValueError:
                assert bits not in accepted, bits
                continue
            actual = ((row.interface, row.default_rgb, row.streams, row.overlap_pixels)
                      if len(part) == 3 else row.dsc_target_bpp)
            assert bits in accepted and actual == accepted[bits], bits


def section(body, first):
    header = bytes((32, 121, 2 if first else 0, 0))
    return b"\x70" + checked(header + body.ljust(121, b"\0")) + b"\x90"


def frame_limits():
    # Verify both directions and the absent limits independently of any claim
    # about physical flicker, jitter or frame drops.
    header = bytes(checked(base(0x85, extensions=1)))
    for up, down, expected in ((34, 39, (8.5, 9.75)), (39, 34, (9.75, 8.5)), (0, 0, (0.0, 0.0))):
        block = bytes((0x2B, 0, 6, 0x10, up, 48, 143, 0, down))
        row, = parse_edid(header + section(block, True)).extensions[0].decoded.adaptive_sync
        assert (row.min_hz, row.max_hz) == (48, 144)
        assert (row.increase_ms, row.decrease_ms) == expected

    # Exercise each tolerance code with a different value in the opposite direction.
    # DisplayID carries its own range even if the EDID has no continuous-frequency descriptor.
    for up in range(256):
        down = 255 - up
        block = bytes((0x2B, 0, 6, 0x32, up, 48, 143, 0, down))
        doc = parse_edid(header + section(block, True))
        row, = doc.displayid.adaptive_sync
        assert row.increase_no_jitter and row.decrease_no_jitter
        assert (row.increase_ms * 4, row.decrease_ms * 4) == (up, down)
        assert (row.min_hz, row.max_hz) == (48, 144) and drm_vrr_range(doc) is None


def embedded_ranges():
    # Omarchy PR 18379, commit 2435c713. Isolate the modified panel's range
    # descriptor at 48h–59h in a synthetic base. Its upper offset adds 255 to 105.
    override = base(0xA5, continuous=1)
    override[72:90] = bytes.fromhex("00 00 00 fd 0e 30 69 9b 9b 52 01 0a 20 20 20 20 20 20")
    assert drm_vrr_range(parse_edid(bytes(checked(override)))) == (48, 360)

    # CTS 1.1 §2.3.1 p.24. A 48–60 Hz EDID alone does not settle playback at 47.952 Hz.
    panel = base(0x85, continuous=1, extensions=1)
    panel[54:72] = bytes.fromhex("00 00 00 fd 00 30 3c 1e fa 3c 01 0a") + b" " * 6
    header = bytes(checked(panel))
    edp = bytes.fromhex("7e 00 05 3a0292 00 00")
    # Add a deliberately different DisplayID range and its 144 Hz RB3 timing for a read-only comparison.
    timing = bytes.fromhex("2a 00 06 03 7f07 3704 8f")
    adaptive = bytes.fromhex("2b 00 06 10 00 30 8f 00 00")
    for records, expected in ((edp, []), (edp + timing + adaptive, [(48, 144)])):
        raw = header + section(records, True)
        doc = parse_edid(raw)
        port, = doc.displayid.displayport
        assert port.interface == "eDP" and doc.raw == raw
        assert drm_vrr_range(doc) == (48, 60)
        assert [(r.min_hz, r.max_hz) for r in doc.displayid.adaptive_sync] == expected

    # BOE NE180QA1-MM1, drm/edid posting of 13 November 2026. The three
    # published descriptors share synthetic EDID and DisplayID headers.
    # Neither the maximum of the three nor their intersection is the base range.
    panel[60] = 120
    bands = bytes.fromhex("2b 00 12 27 00 30 ef 00 00 27 00 30 77 00 00 27 00 30 3b 00 00")
    raw = bytes(checked(panel)) + section(bands, True)
    sample = parse_edid(raw)
    assert sample.raw == raw and drm_vrr_range(sample) == (48, 120)
    assert [(r.slot, r.min_hz, r.max_hz) for r in sample.displayid.adaptive_sync] == [
        (0, 48, 240), (1, 48, 120), (2, 48, 60),
    ]
    assert all(r.native and r.seamless and r.adaptive_vtotal and r.increase_no_jitter
               and r.decrease_no_jitter for r in sample.displayid.adaptive_sync)
    # Move the synthetic base maximum off all three descriptors.
    panel[60] = 110
    control = parse_edid(bytes(checked(panel)) + section(bands, True))
    assert drm_vrr_range(control) == (48, 110)
    assert control.displayid.adaptive_sync == sample.displayid.adaptive_sync

    # DisplayID 2.1a Table 4-52, pp.113–114. Two 3840 × 2160 Type X RB3
    # descriptors, deliberately in descending order, share one 48–120 Hz band.
    timings = bytes.fromhex("2a 00 0c 03 ff0e 6f08 77 03 ff0e 6f08 3b")
    band = bytes.fromhex("2b 00 06 10 00 30 77 00 00")
    ext = section(edp + timings + band, True)
    no_range = bytes(checked(base(0x85, extensions=1)))
    # The 350 ppm rate offset and 300 ppm tolerance apply to the descriptor maximum.
    tolerance = Fraction(1_000_300, 1_000_000)
    upper = 120 * Fraction(1_000_350, 1_000_000) * tolerance
    for base_block, edid_range in ((header, (48, 60)), (no_range, None)):
        doc = parse_edid(base_block + ext)
        assert drm_vrr_range(doc) == edid_range
        bounds, = ((r.min_hz, r.max_hz) for r in doc.displayid.adaptive_sync)
        assert bounds == (48, 120)
        limits = displayid_adaptive_ranges(inventory(doc), [bounds])[bounds]
        # The two clocks require different whole-line totals at the lower limit.
        expected = ((60, 522798, 2782), (120, 1076182, 5726))
        for actual, (rate, clock, lines) in zip(limits, expected, strict=True):
            assert actual[:5] == (3840, 2160, rate, clock, 3920)
            assert (lines - 1) * 3920 * 48 < 1001 * clock <= lines * 3920 * 48
            lower = Fraction(clock * 1000, 3920 * lines) / tolerance
            assert actual[5] is not None and isclose(actual[5], lower, rel_tol=0, abs_tol=1e-10)
            assert isclose(actual[6], upper, rel_tol=0, abs_tol=1e-10)


def receiver_reads():
    """Check expected receiver selections independently of the kernel helper run."""
    with (HERE / "receiver.csv").open(encoding="ascii", newline="") as stream:
        rows = list(csv.DictReader(stream, strict=True))
    assert len(rows) == 11
    assert {r["case"] for r in rows} == {
        "no-flag", "identical", "older", "equal-revision", "xiaomi-a24i",
        "base-failed", "extended-failed", "zero-revision", "lgd0727", "studio-xdr", "pro-xdr",
    }
    for row in rows:
        base_data, extended = (bytes.fromhex(row[k]) for k in ("base", "extended"))
        assert len(base_data) == len(extended) == 15
        error = int(row["base_result"]) or (0 if base_data[0] else -5)
        request = not error and bool(base_data[14] & 0x80)
        assert row["addresses"] == ("0000 2200" if request else "0000"), row
        if request:
            error = int(row["extended_result"])
        chosen = extended if request and extended[0] >= base_data[0] else base_data
        assert int(row["result"]) == error
        assert row["selected"] == ("-" if error else chosen.hex()), row
        if row["case"] == "xiaomi-a24i":
            assert (base_data[0], base_data[2], base_data[14]) == (0x12, 0xC4, 0x81)
            assert (chosen[0], chosen[2]) == (0x14, 0x44)
        elif row["case"] == "lgd0727":
            # The working and blank X13s boots returned the same capabilities.
            assert not request and (chosen[1], chosen[2] & 31, chosen[7]) == (10, 2, 0xC0)
            # X13s MSM logs, 107h write and 202h read. The owner reported
            # different pictures despite matching successful training status.
            # Observations from the two boots, not a rule predicting the picture.
            states = {
                "visible": (0xC0, "10 01", "77 00 81 00 00 11"),
                "blank": (0xC0, "90 01", "77 00 81 00 00 11"),
            }
            for outcome, (capability, config, status) in states.items():
                assert capability == chosen[7]
                write = bytes.fromhex(config)
                assert bool(write[0] & 0x80) == (outcome == "blank") and write[0] & 127 == 0x10
                lanes = bytes.fromhex(status)
                assert lanes[0] & 0x77 == 0x77 and lanes[2] & 1
        elif row["case"] in ("studio-xdr", "pro-xdr"):
            # The two XDRs report different base/extended pairs. Both pairs
            # have equal revisions and differ by exactly one byte.
            offset, old, new = (4, 0, 1) if row["case"] == "studio-xdr" else (12, 32, 15)
            assert request and base_data[0] == extended[0] == 0x14
            assert [(i, a, b) for i, (a, b) in enumerate(zip(base_data, chosen, strict=True))
                    if a != b] == [(offset, old, new)]
            if row["case"] == "studio-xdr":
                # Same 060h capabilities and 100h link, DSC disabled and enabled at 160h.
                caps = bytes.fromhex("05 21 00 0f 2b 04 00 00 00 01 0e 22 0c 00 00 00")
                assert caps[0] & 3 == 1  # Sink decoding, no passthrough.
                # Receiver registers 060h, 100h, 101h and 160h, grouped by
                # firmware and EDID override state in sections 8 and 14.4.
                states = {
                    ("26.3", False): bytes.fromhex("05 1e 84 00"),
                    ("26.4", True): bytes.fromhex("05 1e 84 01"),
                }
                for sample in states.values():
                    assert sample[:3] == bytes((caps[0], chosen[1], 0x80 | (chosen[2] & 31)))
                    assert sample[0] == 0x05
                assert states["26.3", False][3] == 0 and states["26.4", True][3] == 1


def wire():
    # DP04. Replay the measured Type VII and VESA blocks, with a synthetic base.
    # BIG1234 has one mode. The Beyond 2e capture has two and swaps the preferred flag.
    header = bytes(checked(base(0x85, extensions=1)))
    target = bytes.fromhex("7e 00 07 3a0292 81 00 08 00")
    small = bytes.fromhex("1ef50a 88 ff0e ff00 3f80 1f00 7f07 1b00 0e80 0100")
    large = bytes.fromhex("39540f 88 df13 7f00 3f80 1f00 ef09 1700 0e80 0100")
    for frames, sizes, checksum in (
        (small, [(3840, 1920)], 0x86),
        (large + small[:3] + b"\x08" + small[4:], [(5088, 2544), (3840, 1920)], 0xE1),
    ):
        body = bytes((0x22, 0x09, len(frames))) + frames + target
        ext = b"\x70" + checked(b"\x20\x79\x07\0" + body.ljust(121, b"\0")) + b"\x90"
        assert ext[-2] == checksum
        info = parse_edid(header + ext).extensions[0].decoded
        port, = info.displayport
        assert port.interface == "DisplayPort" and port.dsc_target_bpp == 8
        assert [(t.h_active, t.v_active) for t in info.timings] == sizes
        assert all(t.timing_type == 7 and t.dsc_passthrough for t in info.timings)

    # A full Type VII timing carried separately from the selected VESA block.
    frame = bytes.fromhex("13 44 02 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    ports = ((0x80, "eDP"), (0x81, "DisplayPort"))
    for revision, input_code, (control, name) in product((1, 2), (0x85, 0x80), ports):
        timing = section(bytes((34, revision + 8, 20)) + frame, True)
        prefix = bytes(checked(base(input_code, extensions=2))) + timing
        vendor = bytes.fromhex("7e 00 07 3a0292") + bytes((control, 0, 10, 15))
        short = bytes.fromhex("7e 00 05") + vendor[3:-2]
        unresolved = vendor[:-2] + b"\x00\x0f"
        good = prefix + section(vendor, False)
        port, = parse_edid(good).extensions[1].decoded.displayport
        assert port.interface == name and port.dsc_target_bpp == 10.9375 and port.default_rgb == "native"
        for verify in (validate_export, validate_candidate):
            verify(good, good)
            for invalid in (b"", short, vendor[:-2] + bytes(2), unresolved,
                            vendor.replace(b"\x3a\x02\x92", b"\x92\x02\x3a"),
                            vendor + vendor[:-2] + b"\x08\x00"):
                try:
                    verify(good, prefix + section(invalid, False))
                except ValueError as exc:
                    expected = "Unresolved DisplayPort DSC target" if invalid == unresolved else "DisplayPort Type VII"
                    assert expected in str(exc), exc
                else:
                    raise AssertionError("Missing or ambiguous DSC target accepted")
        # The target is retained but the only Type VII declaration would become unrestricted.
        ordinary = section(bytes((34, revision, 20)) + frame, True)
        cleared = good[:128] + ordinary + good[256:]
        validate_export(good, cleared)
        try:
            validate_candidate(good, cleared)
        except ValueError as exc:
            assert "only with DSC pass-through" in str(exc), exc
        else:
            raise AssertionError("Activation removed the only DSC restriction")
        # Repairing an unresolved target or replacing a different one cannot grant hardware support.
        for previous in (unresolved, vendor[:-2] + b"\x0a\x0e"):
            original = prefix + section(previous, False)
            validate_export(original, good)
            try:
                validate_candidate(original, good)
            except ValueError as exc:
                assert "Original display does not advertise the DisplayPort DSC target" in str(exc), exc
            else:
                raise AssertionError("New DSC target accepted for activation")

    # Synthetic 8 bpp profiles. Code 2 permits mono and stereo. The 27h method covers marked timings only.
    stereo = frame[:3] + b"\x44" + frame[4:]
    method = bytes.fromhex("27 00 03 02 00 00")
    for independent, allowed in ((frame, False), (stereo, True)):
        rest = bytes.fromhex("22 02 14") + independent + method + target
        original = header + section(bytes.fromhex("22 0a 14") + stereo + rest, True)
        cleared = header + section(bytes.fromhex("22 02 14") + stereo + rest, True)
        validate_candidate(original, original)
        validate_export(original, cleared)
        try:
            validate_candidate(original, cleared)
        except ValueError as exc:
            assert not allowed and "only with DSC pass-through" in str(exc), exc
        else:
            assert allowed, "Independent mono timing authorized stereo without DSC pass-through"


def mso_layout():
    # B135QAN01.0 DTD and DisplayID section, synthetic base identity.
    # The EDID identifies streams. The link count would come from DPCD.
    panel = base(0xA5, extensions=1)
    panel[54:72] = bytes.fromhex("d5 2b 68 50 40 e0 2c 50 18 10 3a 00 1c bd 10 00 00 18")
    ext = bytes.fromhex("70 20 08 06 00 7e 00 05 3a 02 92 00 20 61") + bytes(113) + b"\x90"
    assert not sum(ext) % 256 and not sum(ext[1:14]) % 256
    doc = parse_edid(bytes(checked(panel)) + ext)
    dtd, = doc.base.detailed_timings
    split, = doc.displayid.displayport
    assert drm_mso(doc) == (split.streams, split.overlap_pixels) == (2, 0)
    assert (dtd.h_active, dtd.v_active, dtd.h_total, dtd.frame_v_total) == (1128, 1504, 1208, 1548)
    assumed_links = 2
    width = (dtd.h_active - split.overlap_pixels) * assumed_links
    assert (width, assumed_links * dtd.pixel_clock_khz) == (2256, 224420)
    assert isclose(dtd.frame_rate, 224_420_000 / (2416 * 1548))

    # Linux v6.19 drm_displayid_internal.h:148–153 and drm_edid.c:6530–6602.
    # The decoder retains every declaration. DRM applies only the five-byte payloads.
    header = bytes(checked(base(0x85, extensions=1)))
    for mode, streams in ((0, 1), (0x20, 2), (0x40, 4)):
        for overlap in range(9):
            control = bytes((mode | overlap,))
            short = bytes.fromhex("7e 00 05 3a0292 00") + control
            long = bytes.fromhex("7e 00 07 3a0292 00") + control + bytes.fromhex("0a 03")
            for raw, target, expected in ((short, None, overlap if mode else 0), (long, 10.1875, 0)):
                doc = parse_edid(header + section(raw, True))
                row, = doc.displayid.displayport
                assert (row.streams, row.overlap_pixels, row.dsc_target_bpp) == (streams, overlap, target)
                assert doc.displayid.data_blocks[0].payload == raw[3:]
                assert drm_mso(doc) == (streams if mode and raw == short else 0, expected)

    # A longer record is skipped even if it advertises a different overlap.
    active = bytes.fromhex("7e 00 05 3a0292 00 26")
    longer = bytes.fromhex("7e 00 07 3a0292 00 43 0a 03")
    off = bytes.fromhex("7e 00 05 3a0292 00 07")
    for last, effective in ((longer, 6), (off, 0)):
        doc = parse_edid(header + section(active + last, True))
        assert [r.payload for r in doc.displayid.data_blocks] == [active[3:], last[3:]]
        assert drm_mso(doc) == (2 if last == longer else 0, effective)


def mso():
    # Digital 1.4, Type VII without DSC pass-through. The input itself can
    # remain unchanged while the effective Linux horizontal geometry changes.
    header = bytes(checked(base(0x85, extensions=1)))
    timing = bytes.fromhex("22 01 14 13 44 02 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    active = bytes.fromhex("7e 00 05 3a0292 00 28")
    disabled = bytes.fromhex("7e 00 05 3a0292 00 08")
    extended = bytes.fromhex("7e 00 07 3a0292 00 28 09 0b")
    for original, edited, changes_overlap in (
        (active, b"", True),
        (active + disabled, active, True),
        (active + extended, extended, True),
        (extended, b"", False),
        (disabled, b"", False),
        (disabled + active, active, False),
    ):
        before = header + section(timing + original, True)
        after = header + section(timing + edited, True)
        validate_export(before, after)
        try:
            validate_candidate(before, after)
        except ValueError as exc:
            assert changes_overlap and "multi-SST pixel overlap" in str(exc), exc
        else:
            assert not changes_overlap, "Linux MSO overlap change accepted"


if __name__ == "__main__":
    ranges()
    embedded_ranges()
    frame_limits()
    masks()
    wire()
    receiver_reads()
    mso_layout()
    mso()
    print("DisplayPort verified 10 ranges, 2 eDP declarations, 11 DPCD cases, 131072 field pairs, "
          "16 intact and 96 rejected DSC comparisons, 16 repairs with blocked activation, "
          "8 DSC-only activation refusals, 2 optional stereo controls, 259 frame-duration pairs, "
          "one panel timing, 54 individual and 2 paired MSO layouts and 6 MSO transitions.")
