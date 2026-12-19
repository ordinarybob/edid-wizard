"""Repeat the DisplayPort EDID and DisplayID probes without hardware access."""
from __future__ import annotations

import csv
import sys
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard/parser/displayid.py").is_file():
    raise SystemExit("Expected an EDID Wizard source or installation directory")
sys.path.insert(0, str(ROOT))

from edid_wizard.modifier._adaptive import drm_vrr_range
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import _displayport
from edid_wizard.validation import validate_candidate, validate_export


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
    targets[bytes(2)] = None
    assert len(controls) == 56 and len(targets) == 145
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


def wire():
    # A full Type VII timing carried separately from the selected VESA block.
    frame = bytes.fromhex("13 44 02 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    for revision in (1, 2):
        timing = section(bytes((34, revision + 8, 20)) + frame, True)
        for input_code in (0x85, 0x80):
            prefix = bytes(checked(base(input_code, extensions=2))) + timing
            vendor = bytes.fromhex("7e 00 07 3a0292 81 00 0a 0f")
            good = prefix + section(vendor, False)
            port, = parse_edid(good).extensions[1].decoded.displayport
            assert port.dsc_target_bpp == 10.9375 and port.default_rgb == "native"
            for verify in (validate_export, validate_candidate):
                verify(good, good)
                for invalid in (b"", bytes.fromhex("7e 00 05 3a0292 81 00"), vendor[:-2] + bytes(2),
                                vendor.replace(b"\x3a\x02\x92", b"\x92\x02\x3a"),
                                vendor + vendor[:-2] + b"\x08\x00"):
                    try:
                        verify(good, prefix + section(invalid, False))
                    except ValueError as exc:
                        assert "DisplayPort Type VII" in str(exc), exc
                    else:
                        raise AssertionError("Missing or ambiguous DSC target accepted")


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
    frame_limits()
    masks()
    wire()
    mso()
    print("DisplayPort verified 10 ranges, 131072 field pairs, 8 intact and 40 rejected DSC comparisons, "
          "3 frame-duration pairs and 6 MSO transitions.")
