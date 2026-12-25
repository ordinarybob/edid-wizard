"""Offline HDMI field probes. Run python3 -I -B check.py SOURCE_DIR."""
import csv
import hashlib
import sys
from dataclasses import replace
from fractions import Fraction
from math import ceil, floor
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR without optimization")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard" / "modifier" / "hdmi.py").is_file():
    raise SystemExit("SOURCE_DIR must contain edid_wizard/modifier/hdmi.py")
sys.path.insert(0, str(ROOT))
from edid_wizard import layout
from edid_wizard._capabilities import declaration_issues
from edid_wizard._frl import chunk_bytes, dsc_fits, primary, uncompressed_fits
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.diagnostics import observations
from edid_wizard.format import cta_record_summary, format_hf_vsdb
from edid_wizard.modes import CTA_MODES
from edid_wizard.modifier import add_localized_table, blocks, hdmi
from edid_wizard.parser import parse_cta_block, parse_edid
from edid_wizard.signals import HDMI_VICS, Signal, _table_signal, inventory
from edid_wizard.validation import (
    _DSC_PRIMARY,
    _DSC_PRIMARY_420,
    _FRL_8BPC,
    LinkLimits,
    _can_retain_dsc,
    _check_signal,
    _fits_link,
    _hdmi_420_timing,
    hdmi_vrr_signals,
    link_limits,
    validate_candidate,
    validate_export,
)

hexbytes = bytes.fromhex
LEGACY = hexbytes("03 0c 00 12 00 00 44")
VSDB = hexbytes("d8 5d c4 01")
SCDB = hexbytes("79 00 00 01")
HIGH = hexbytes("78 80 60")
DSC = HIGH + hexbytes("00 00 00 80 65")
TAIL = hexbytes("64 ed 7e 12 a5")
failures = []


def read(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def rejects(label, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    failures.append(label + " accepted")


def checksum(block):
    assert len(block) <= 127
    return bytes(block).ljust(127, b"\0") + bytes([-sum(block) & 255])


def record(payload, tag=3):
    assert 0 < len(payload) <= 31
    return bytes([32 * tag + len(payload)]) + payload


def cta(*records):
    wire = b"".join(records)
    return checksum(bytes([2, 3, 4 + len(wire), 0]) + wire)


def document(*extensions, count=None, revision=4):
    # Synthetic 1080p60 continuous-frequency base with a wide display range.
    base = bytearray(127)
    base[:10] = hexbytes("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = bytes([1, 33, 1, revision, 128])
    base[24] = 3
    base[35] = 32
    base[38:54] = b"\x01\x01" * 8
    base[54:72] = hexbytes("02 3a 80 18 71 38 2d 40 58 2c 45 00 28 96 21 00 00 1e")
    base[72:90] = hexbytes("00 00 00 fd 00 18 90 0f aa 41 00 0a") + b" " * 6
    base[90:126] = hexbytes("00 00 00 10").ljust(18, b"\0") * 2
    base[126] = len(extensions) if count is None else count
    return checksum(base) + b"".join(extensions)


def forum(prefix, body):
    return record(prefix + body, 7 if prefix == SCDB else 3)


def sink(prefix, body, *, legacy=LEGACY, vic=16):
    return parse_edid(document(cta(record(bytes([vic]), 2), record(legacy), forum(prefix, body), TAIL)))


def check_legacy():
    minimal = hdmi.add_hdmi_support(parse_edid(document(cta(TAIL))), "1.2.0.0")
    assert minimal.raw == document(cta(TAIL, record(LEGACY[:5])))
    assert minimal.cta.hdmi_vsdb.source_physical_address == "1.2.0.0"
    address = hdmi.set_hdmi_physical_address(minimal, "a.b.c.d")
    assert address.raw == document(cta(TAIL, hexbytes("65 03 0c 00 ab cd")))
    assert address.cta.hdmi_vsdb.source_physical_address == "10.11.12.13"
    # Test the four fields independently of the address assignment in a CEC tree.
    for index, shift in enumerate((12, 8, 4, 0)):
        for digit in range(16):
            values = ["1", "2", "3", "4"]
            values[index] = str(digit)
            dotted = ".".join(values)
            expected = ((0x1234 & ~(15 << shift)) | (digit << shift)).to_bytes(2, "big")
            edited = hdmi.set_hdmi_physical_address(minimal, dotted)
            assert edited.raw == document(cta(TAIL, record(LEGACY[:3] + expected)))
            assert edited.cta.hdmi_vsdb.source_physical_address == dotted
    for bad_address in ("1.2.3", "16.2.3.4", "1.2.-1.4", "1.2.3.g"):
        rejects("out-of-range address " + bad_address, hdmi.set_hdmi_physical_address, minimal, bad_address)
    base = parse_edid(document(cta(record(LEGACY), TAIL)))
    for name, mask in (("supports_ai", 128), ("dc_48bit", 64), ("dc_36bit", 32),
                       ("dc_30bit", 16), ("dc_y444", 8), ("dual_link_dvi", 1)):
        changed = hdmi.set_hdmi_deep_color(base, **{name: True})
        assert changed.raw == document(cta(record(LEGACY[:5] + bytes([mask, 68])), TAIL)), name
        assert getattr(changed.cta.hdmi_vsdb, name)
    for bit, name in enumerate(("graphics", "photo", "cinema", "game")):
        changed = hdmi.set_hdmi_content_types(base, **{name: True})
        assert changed.raw == document(cta(record(LEGACY + bytes([1 << bit])), TAIL)), name
        assert getattr(changed.cta.hdmi_vsdb, "content_type_" + name)
    for n in range(256):
        x = parse_cta_block(cta(record(LEGACY + bytes([128, n, 0])), TAIL)).hdmi_vsdb
        assert x.video_latency_ms == (2 * (n - 1) if 1 <= n <= 251 else None), n
        assert x.video_supported is (True if 1 <= n <= 251 else False if n == 255 else None), n
        assert bool(x.issues) == (252 <= n <= 254), n
    timed = hdmi.set_hdmi_latency(base, video_ms=0, audio_ms=500, interlaced_video_ms=18,
                                 interlaced_audio_supported=False)
    assert timed.raw == document(cta(record(LEGACY + hexbytes("c0 01 fb 0a ff")), TAIL))
    assert hdmi.set_hdmi_latency(timed, include=False).cta.hdmi_vsdb.raw_payload == LEGACY + b"\0"
    for suffix in ("40", "80 00", "c0 00 00", "20 00", "20 00 20", "20 80 02 00"):
        rejects("truncated legacy " + suffix, validate_complete_edid,
                document(cta(record(LEGACY + hexbytes(suffix)), TAIL)))
    for n in range(69):
        changed = hdmi.set_hdmi_tmds_clock(base, n * 5)
        assert changed.raw == document(cta(record(LEGACY[:6] + bytes([n])), TAIL))
        assert changed.cta.hdmi_vsdb.max_tmds_clock_mhz == n * 5
    for mhz in (-5, 1, 339, 345):
        rejects(f"legacy TMDS {mhz}", hdmi.set_hdmi_tmds_clock, base, mhz)
    for bit in (1, 16, 32, 64):
        bad = document(cta(record(LEGACY[:5] + bytes([bit]))))
        rejects(f"missing legacy clock with flag {bit}", validate_export,
                document(cta(record(LEGACY[:5] + bytes([bit, 68])))), bad)


def check_video():
    rows = read("vic")
    # Compare nominal HDMI timings and the CTA aliases identified by Linux DRM.
    # The comparison is nominal. The 1.4b fractional rules remain unverified.
    assert [tuple(map(int, row.values())) for row in rows] == [
        (1, 95, 3840, 2160, 30, 297000, 4400, 2250),
        (2, 94, 3840, 2160, 25, 297000, 5280, 2250),
        (3, 93, 3840, 2160, 24, 297000, 5500, 2250),
        (4, 98, 4096, 2160, 24, 297000, 5500, 2250),
    ]
    for row in rows:
        code, alias, width, height, rate, khz, ht, vt = map(int, row.values())
        mode = CTA_MODES[alias]
        assert HDMI_VICS[code] == alias
        assert (mode.width, mode.height, mode.refresh_hz, mode.pixel_clock_khz, mode.h_total,
                mode.v_total, mode.interlaced) == (width, height, rate, khz, ht, vt, False)
        assert ht * vt * rate == khz * 1000
        source = parse_edid(document(cta(record(bytes([alias]), 2), record(LEGACY))))
        target = hdmi.set_hdmi_vics(source, [code])
        payload = LEGACY + bytes([32, 0, 32, code])
        assert target.cta.hdmi_vsdb.raw_payload == payload
        # HDMI sinks declare both forms. Keep this advisory distinct from authoring checks.
        hdmi_only = parse_edid(document(cta(record(payload))))
        cta_only = parse_edid(document(cta(record(bytes([alias]), 2))))
        for sample, expected in ((source, True), (hdmi_only, True), (target, False), (cta_only, False)):
            assert any(
                "HDMI code pairing" in note and f"CTA VIC {alias}" in note and f"HDMI VIC {code}" in note
                for note in observations(sample)
            ) is expected, (code, alias, expected)
        rejects("HDMI VIC without corresponding SVD", hdmi.set_hdmi_vics,
                parse_edid(document(cta(record(LEGACY)))), [code])
    svds = record(bytes([95, 94, 93, 98, 4, 5, 6, 7, 16, 17, 18, 19, 20, 21, 22, 32]), 2)
    source = parse_edid(document(cta(svds, record(LEGACY), TAIL)))
    listed = hdmi.set_hdmi_vics(source, [4, 1, 2, 3], image_size_code=3)
    stereo = hdmi.set_hdmi_3d(listed, [(1, 6, 0), (15, 8, 1)], structures_all=0x0141, mask=0x8001)
    suffix = hexbytes("20 d8 87 04 01 02 03 01 41 80 01 16 f8 10")
    assert stereo.raw == document(cta(svds, record(LEGACY + suffix), TAIL))
    info = stereo.cta.hdmi_vsdb
    assert (info.hdmi_vics, info.image_size_code, info.three_d_mask) == ([4, 1, 2, 3], 3, 0x8001)
    assert info.three_d_structures_all == 0x0141 and info.three_d_entries == [(1, 6, 0), (15, 8, 1)]
    assert {(s.vic_index, s.structure_type, s.detail) for s in stereo.cta.cta_3d_structures} == {
        (0, 0, 0), (0, 6, 0), (0, 8, 0), (15, 0, 0), (15, 6, 0), (15, 8, 0), (1, 6, 0), (15, 8, 1)}
    timed = hdmi.set_hdmi_latency(stereo, audio_ms=4, video_ms=12)
    assert timed.raw == document(cta(svds, record(LEGACY + hexbytes("a0 07 03") + suffix[1:]), TAIL))
    assert hdmi.set_hdmi_latency(timed, include=False).raw == stereo.raw
    order = [None] + list(range(15))
    moved = hdmi.remap_3d(LEGACY + suffix, order, removed_vics=[95])
    assert moved == LEGACY + hexbytes("20 d8 67 04 02 03 01 41 40 00 06 e8 10")
    for detail in range(16):
        if detail in (0, 1, 6, 7, 8, 9, 10):
            value = hdmi.set_hdmi_3d(source, [(15, 8, detail)])
            assert value.cta.hdmi_vsdb.raw_payload[-2:] == bytes([248, detail << 4])
        else:
            rejects(f"3D detail {detail}", hdmi.set_hdmi_3d, source, [(15, 8, detail)])
    rejects("reserved 3D structure", hdmi.set_hdmi_3d, source, [(1, 7, 0)])
    rejects("3D mask beyond first 16", hdmi.set_hdmi_3d, source, [], structures_all=1, mask=65536)


def check_forum():
    fields = read("bits")
    assert {row["source"] for row in fields} <= {source["id"] for source in read("sources")}
    assert len(fields) == len({r["field"] for r in fields}) == 28
    assert len({(r["payload_index"], r["bit"]) for r in fields}) == 28
    for tag, prefix in ((3, VSDB), (7, SCDB)):
        # Keep the carrier and high-rate body fixed while varying only the version.
        for version in (0, 1, 2, 255):
            raw = prefix[:3] + bytes([version]) + HIGH
            sample = parse_edid(document(cta(record(LEGACY), record(raw, tag))))
            hf = sample.cta.hf_vsdb
            assert (hf.is_scdb, hf.version, hf.raw_payload) == (tag == 7, version, raw)
            if version == 1:
                limits = link_limits(sample)
                assert not hf.issues and (limits.forum_mhz, limits.scdc, limits.frl) == (600, True, 6)
            else:
                issue = f"Unsupported HDMI Forum version {version}"
                assert issue in hf.issues
                rejects(issue, link_limits, sample)

        initial = parse_edid(document(cta(record(LEGACY), TAIL)))
        new = hdmi.add_hdmi_forum(initial, scdb=prefix == SCDB)
        assert new.raw == document(cta(record(LEGACY), forum(prefix, bytes(3)), TAIL))
        assert new.cta.hf_vsdb.is_scdb == (prefix == SCDB)
        for row in fields:
            field = row["field"]
            index, bit = int(row["payload_index"]), int(row["bit"])
            payload = bytearray(max(3, index - 3))
            payload[index - 4] = 1 << bit
            edited = hdmi.set_hdmi_forum_features(new, **{field: True})
            assert edited.raw == document(cta(record(LEGACY), forum(prefix, payload), TAIL)), field
            assert [r["field"] for r in fields if getattr(edited.cta.hf_vsdb, r["field"])] == [field]
        for n in (0, *range(69, 121)):
            result = hdmi.set_max_tmds_character_rate(new, n * 5)
            assert result.cta.hf_vsdb.raw_payload == prefix + bytes([n, 0, 0])
            assert result.cta.hf_vsdb.max_tmds_character_rate_mhz == n * 5
        for n in (-5, 5, 340, 341, 599, 605):
            rejects(f"Forum TMDS {n}", hdmi.set_max_tmds_character_rate, new, n)
        for body in ("78 00 00", "00 40 00", "00 08 00", "78 00 60", "77 80 20", "00 80 10"):
            bad = sink(prefix, hexbytes(body)).cta.hf_vsdb
            assert bad.issues, body
        for body in ("00 00 00", "00 c8 00", "45 80 10", "78 80 20", "78 80 60"):
            good = sink(prefix, hexbytes(body)).cta.hf_vsdb
            assert not good.issues, (body, good.issues)
        rejects("short Forum", validate_complete_edid, document(cta(forum(prefix, bytes(2)))))
        unordered = document(cta(record(LEGACY), TAIL, forum(prefix, bytes(3))))
        rejects("nonadjacent Forum", validate_export, new.raw, unordered)
    bad = parse_cta_block(cta(record(hexbytes("79 00 01 01 78 80 60"), 7)))
    assert bad.hf_vsdb.issues


def check_vrr():
    rows = read("vrr")
    assert len(rows) == 17
    for prefix in (VSDB, SCDB):
        original = sink(prefix, HIGH)
        short = sink(prefix, HIGH + hexbytes("00 28")).cta.hf_vsdb
        assert short.vrr_enabled and short.vrr_min_present and not short.vrr_max_present
        for row in rows:
            lo, hi = int(row["min_hz"]), int(row["max_hz"])
            raw = HIGH + b"\0" + hexbytes(row["octets_hex"])
            decoded = sink(prefix, raw).cta.hf_vsdb
            assert (decoded.vrr_min_hz, decoded.vrr_max_hz) == (lo, hi), row
            assert decoded.vrr_min_present and decoded.vrr_max_present
            if row["valid"] == "1":
                assert decoded.vrr_enabled == bool(lo) and not decoded.issues, row
                result = hdmi.set_vrr_range(original, lo, hi).cta.hf_vsdb
                assert result.raw_payload.ljust(10, b"\0") == prefix + raw, row
                assert result.vrr_max_present or not hi, row
            else:
                assert not decoded.vrr_enabled and decoded.issues, row
                rejects(f"VRR {lo}..{hi}", hdmi.set_vrr_range, original, lo, hi)
        rejects("VRR overflow", hdmi.set_vrr_range, original, 48, 1024)

    # Xilinx SampleEdid_1 and _3. Isolate VIC 63 and both vendor records.
    # The inherited 300 MHz legacy limit is below our FVA authoring profile.
    legacy = hexbytes("03 0c 00 10 00 38 3c 20 00 20 03")
    for body, frl in (("78 80 63 1e 18 78", 6), ("78 80 03 1e 18 78", 0)):
        sample = sink(VSDB, hexbytes(body), legacy=legacy, vic=63)
        hf = sample.cta.hf_vsdb
        assert hf.vrr_enabled and hf.fva and hf.negative_mvrr
        assert (hf.vrr_min_hz, hf.vrr_max_hz) == (24, 120)
        link = link_limits(sample)
        assert (link.tmds_mhz, link.forum_mhz, link.frl) == (300, 600, frl)
        usable = hdmi_vrr_signals(sample, inventory(sample), link)
        assert any((s.width, s.height, s.hz, s.interlaced) == (1920, 1080, 120, False) for s in usable)


def check_selectors():
    rates, slices = read("frl"), read("slices")
    assert [int(r["selector"]) for r in rates] == list(range(10))
    assert [int(r["selector"]) for r in slices] == list(range(8))
    # Physical lane rates from Unigraf Fig. 2, selector numbers from Linux DRM.
    assert [tuple(map(int, list(row.values())[:4])) for row in rates[7:]] == [
        (7, 4, 16, 64), (8, 4, 20, 80), (9, 4, 24, 96),
    ]
    for prefix in (VSDB, SCDB):
        source = sink(prefix, DSC + b"\x05")
        for row in rates:
            n, lanes, per_lane, total = [int(x) for x in list(row.values())[:4]]
            assert lanes * per_lane == total
            result = hdmi.set_dsc_frl_rate(hdmi.set_max_frl_rate(source, n), n)
            raw = bytes([120, 128, 16*n, 0, 0, 0, 128, 16*n + 5, 5])
            assert result.cta.hf_vsdb.raw_payload == prefix + raw
            fields = format_hf_vsdb(result)
            assert fields["Max FRL (Gbit/s)"] == fields["DSC FRL (Gbit/s)"] == str(total), row
        # Selectors 7–9 are public driver encodings. These are byte probes,
        # not combinations certified by the Forum or a link training result.
        # Even a contradictory DSC-only increase needs an inspection warning.
        probe = sink(prefix, hexbytes("78 80 60 00 00 00 80 75 09"))
        assert any("SCDC status reader" in s for s in observations(probe))
        for regular, compressed in ((7, 3), (8, 7), (9, 8), (9, 2), (6, 3)):
            body = bytes([120, 128, 16 * regular + 1, 0, 0, 0, 128, 16 * compressed + 5, 9])
            split = sink(prefix, body)
            limits = link_limits(split)
            assert (limits.frl, limits.dsc_frl) == (regular, compressed)
            tips = [m for m in observations(split) if "SCDC status reader" in m]
            assert len(tips) == int(regular > 6)
            if tips:
                assert "7.4-rc3" in tips[0] and "lane lock" in tips[0]
            fields = format_hf_vsdb(split)
            assert fields["Max FRL (Gbit/s)"] == str(tuple(rates[regular].values())[3])
            assert fields["DSC FRL (Gbit/s)"] == str(tuple(rates[compressed].values())[3])
            lowered = hdmi.set_dsc_frl_rate(split, 1)
            reduced = hdmi.set_max_frl_rate(lowered, 4)
            assert lowered.cta.hf_vsdb.raw_payload == prefix + body[:7] + bytes([0x15, 9])
            assert reduced.cta.hf_vsdb.raw_payload == prefix + hexbytes("78 80 41 00 00 00 80 15 09")
            for fn in (validate_candidate, validate_export):
                rejects("DSC ceiling increased below regular ceiling", fn, lowered.raw, split.raw)
        for row in slices:
            n, count, mhz = map(int, row.values())
            edited = hdmi.set_dsc_max_slices(source, n)
            result = edited.cta.hf_vsdb
            assert any("DSC slice selector 7" in note for note in observations(edited)) == (n == 7)
            assert result.raw_payload[11] == 96 + n
            assert (result.dsc_max_slices_code, result.dsc_max_slices,
                    result.dsc_clock_per_slice_mhz) == (n, count, mhz), row
        inactive = sink(prefix, HIGH + hexbytes("00 00 00 00 67 05"))
        assert not any("DSC slice selector 7" in note for note in observations(inactive))
        for n in range(8, 16):
            rejects(f"DSC slice {n}", hdmi.set_dsc_max_slices, source, n)
        for n in range(10, 16):
            for setter in (hdmi.set_max_frl_rate, hdmi.set_dsc_frl_rate):
                rejects(f"{setter.__name__} {n}", setter, source, n)
        for fn in (validate_candidate, validate_export):
            rejects("DSC FRL > physical FRL", fn, source.raw,
                    hdmi.set_max_frl_rate(source, 5).raw)
            rejects("disabled SCDC with high TMDS and FRL", fn, source.raw,
                    hdmi.set_hdmi_forum_features(source, scdc_present=False).raw)


class _ReferenceLine:
    """Independent calculation for the first six FRL rates. Express time as a fraction of a line."""

    def __init__(self, signal, frl, *, audio_hz=48_000, packets_per_sample=4):
        self.blank = signal.h_blanking
        self.width = signal.h_total - self.blank
        self.active_share = Fraction(self.width, signal.h_total)
        lanes = 3 if frl <= 2 else 4
        lane_rate = (0, 3, 6, 6, 8, 10, 12)[frl] * 10**9
        # Fast pixel clock, slow link and fast audio clock. Framing, parity,
        # map characters and margin consume the same fraction in both transports.
        period = Fraction(signal.h_total, signal.pixel_clock_khz * 1000) / Fraction(1005, 1000)
        gross = period * lane_rate * lanes * Fraction(9997, 10000) / 18
        overhead = (lanes + 32 + Fraction(5, 2)) / (2040 + lanes) + Fraction(3, 1000)
        self.characters = floor(gross)
        self.available = floor(self.characters * (1 - overhead))
        self.capacity = gross * (1 - overhead)  # Metering uses the continuous rate.
        self.packets = ceil(period * audio_hz * Fraction(1001, 1000) * packets_per_sample)
        self.min_blank = 64 + 32 * self.packets

    def uncompressed(self, bpc, half):
        # Steps 1.17–1.37. Only control characters qualify for repeat compression.
        scale = Fraction(bpc, 16 if half else 8)
        free = self.blank * scale - 32 * (1 + self.packets) - 7
        saved = max(0, floor(floor(free) * Fraction(7, 8)) - 4)
        active, blank = ceil(self.width * scale), ceil(self.blank * scale)
        active_time = Fraction(3 * active, 2) / self.capacity
        blank_time = blank / self.capacity
        borrowed = ceil(max(0, active_time - self.active_share) * (active + blank))
        used = ceil(Fraction(3 * active, 2)) + blank - saved
        fits = (blank >= self.min_blank and blank_time <= 1 - self.active_share
                and borrowed <= 400 and used <= self.available)
        return fits, (active, blank, saved, borrowed, used)

    def compressed(self, count, width, bpp_x16):
        # Steps 2.20–2.26. Each slice rounds to bytes before the line rounds to tri-bytes.
        size = count * ceil(Fraction(width * bpp_x16, 128))
        active = ceil(Fraction(size, 3))
        target = max(ceil(Fraction(active * self.blank, self.width)), self.min_blank)
        cost = Fraction(3 * active, 2)
        blank = 4 * (min(target, self.available - cost) // 4)
        if blank < self.min_blank:
            return False, (size, active, blank, None, None)
        # Steps 2.27–2.39. Either part of the line can borrow transmission time.
        active_time = max(Fraction(active, active + blank), cost / self.capacity)
        borrowed = abs(active_time - self.active_share) * (active + blank)
        used = ceil(cost) + blank
        return borrowed <= 400 and used <= self.available, (size, active, blank, round(1000 * borrowed), used)


def check_frl_examples():
    # Check intermediate values separately from the product decision.
    for vic, frl, depth, half, gross, audio, expected in (
        (97, 3, 10, False, 9824, 128, (4800, 700, 518, 0, 7382)),
        (199, 6, 12, True, 10047, 96, (5760, 990, 800, 174, 8830)),
        (64, 1, 10, False, 4421, 128, (2400, 900, 693, 346, 3807)),
    ):
        signal = _table_signal(CTA_MODES[vic])
        line = _ReferenceLine(signal, frl)
        assert (line.characters, line.min_blank) == (gross, audio)
        assert line.uncompressed(depth, half) == (True, expected)
        assert uncompressed_fits(signal, frl, bpc=depth, only_420=half)

    # RTX 5090 Laptop to Odyssey Ark, NVIDIA issue 1446. Identical timing.
    # Both runs reported audio enabled. Only the second actually played it.
    # Use the eight-channel 192 kHz reservation, not the undocumented cause
    # of that failure, and compare our conservative bound with both traces.
    ark = Signal(3840, 2160, 1_697_380_000 / (4400 * 2338),
                 pixel_clock_khz=1_697_380, h_total=4400, v_total=2338)
    for rate, bits, size, active, blank, fits in (
        (2, 163, 4896, 1632, 72, False),
        (3, 192, 5760, 1920, 280, True),
    ):
        line = _ReferenceLine(ark, rate, audio_hz=192_000, packets_per_sample=1)
        assert line.min_blank == 96
        result, counts = line.compressed(8, 480, bits)
        assert counts[:3] == (size, active, blank)
        # The AMD calculation reserves 32 fixed units, the editor reserves 64.
        assert line.packets == 1 and 32 + 32 * line.packets == 64 <= blank
        assert result is fits and (blank >= line.min_blank) is fits
        assert dsc_fits(ark, rate, 8, 480, bits, audio_hz=192_000, packets_per_sample=1) is fits

    # Both clocks have identical rounded capacity. One crosses the 400 tri-byte limit.
    for khz, fits in ((1_273_316, True), (1_273_317, False)):
        signal = Signal(3840, 2160, khz * 1000 / (4400 * 2250), pixel_clock_khz=khz, h_total=4400, v_total=2250)
        line = _ReferenceLine(signal, 4)
        assert line.available == 5976
        assert line.uncompressed(8, False) == (fits, (3840, 560, 423, 400 if fits else 401, 5897))
        assert uncompressed_fits(signal, 4) is fits

    # 25 free characters save 17 after four alignment characters, not 18.
    edge = Signal(3840, 2160, 1_166_000_000 / (3936 * 2250), pixel_clock_khz=1_166_000, h_total=3936, v_total=2250)
    line = _ReferenceLine(edge, 4)
    fits, (_, _, saved, _, used) = line.uncompressed(8, False)
    assert (line.packets, saved, used, line.available) == (1, 17, 5839, 5838)
    assert not fits and not uncompressed_fits(edge, 4)

    # Compare packet factors at 44.1 kHz with a 96-character blanking interval.
    narrow = Signal(3840, 2160, 120, pixel_clock_khz=1_062_720, h_total=3936, v_total=2250)
    for factor, packets, fits in ((4, 1, True), (Fraction(4 * 64, 28), 2, False)):
        line = _ReferenceLine(narrow, 4, audio_hz=44_100, packets_per_sample=factor)
        assert line.packets == packets and line.uncompressed(8, False)[0] is fits
        assert uncompressed_fits(narrow, 4, audio_hz=44_100, packets_per_sample=factor) is fits

    # A 128-character blank fits two packets. At 64/7 packets per sample, compare
    # 3968 * 44100 * (64/7) * 1001 = 1601497497600 with 2 * 1005 * kHz * 1000.
    # At 796400 kHz the latter is 1600764000000. Omitting the 1000 ppm tolerance
    # would give 1599897600000 on the left and incorrectly allow the line.
    # At 810000 kHz the right side is 1628100000000. Rounding 64/7 up fails here.
    for khz, factor, packets, fits in (
        (796_400, 9, 2, True), (796_400, Fraction(64, 7), 3, False),
        (810_000, Fraction(64, 7), 2, True), (810_000, 10, 3, False),
    ):
        signal = Signal(3840, 2160, khz * 1000 / (3968 * 2250), pixel_clock_khz=khz, h_total=3968, v_total=2250)
        line = _ReferenceLine(signal, 4, audio_hz=44_100, packets_per_sample=factor)
        assert line.packets == packets and line.uncompressed(8, False)[0] is fits
        assert uncompressed_fits(signal, 4, audio_hz=44_100, packets_per_sample=factor) is fits

    # AP=0 still reserves 64 blanking characters. An 80-character interval
    # cannot accommodate even one audio packet plus the fixed reserve.
    silent = Signal(3840, 2160, 120, pixel_clock_khz=1_058_400, h_total=3920, v_total=2250)
    assert uncompressed_fits(silent, 4, audio_hz=0, packets_per_sample=0)
    assert not uncompressed_fits(silent, 4, packets_per_sample=1)
    assert not uncompressed_fits(replace(silent, h_total=3900), 4, packets_per_sample=0)

    # Keep CVT-RBv2's kHz precision instead of rounding to 1.082 GHz.
    cvt_khz = 10320 * 4369 * 24 // 1000
    cvt = Signal(10240, 4320, 24, pixel_clock_khz=cvt_khz, h_total=10320, v_total=4369)
    uhd = _table_signal(CTA_MODES[199])
    # DSC metrics are bytes, active, blank, borrowed in thousandths, and payload.
    for signal, frl, width, bpp, gross, available, expected in (
        (uhd, 2, 1920, 116, 3767, 3686, (6960, 2320, 204, 228198, 3684)),
        (cvt, 2, 2560, 128, 9486, 9283, (10240, 3414, 128, 100543, 5249)),
        (_table_signal(CTA_MODES[194]), 3, 1920, 116, 12280, 12011, (6960, 2320, 1000, 2036, 4480)),
    ):
        line = _ReferenceLine(signal, frl)
        assert (line.characters, line.available) == (gross, available)
        assert line.compressed(4, width, bpp) == (True, expected)
        assert dsc_fits(signal, frl, 4, width, bpp)

    # Compare packet loads for VIC 199, native 4:2:2 at FRL2.
    # These cases use 4 for 32-channel PCM and 4 × 64/28 for one-bit 3D.
    for hz, factor, maximum in ((48_000, 4, 119), (96_000, 4, 118), (44_100, Fraction(4 * 64, 28), 118)):
        line = _ReferenceLine(uhd, 2, audio_hz=hz, packets_per_sample=factor)
        best = next(bpp for bpp in range(192, 111, -1) if line.compressed(4, 1920, bpp)[0])
        assert best == maximum
        assert primary(uhd, 6, 4, 1920, 112, audio_hz=hz, packets_per_sample=factor) == (2, best)
        for bpp in range(112, 193):
            fits, _ = line.compressed(4, 1920, bpp)
            assert dsc_fits(uhd, 2, 4, 1920, bpp, audio_hz=hz, packets_per_sample=factor) is fits

    # Arithmetic only. Silence can fit in 84 blanking tri-bytes, but this
    # does not change the reference audio required for the primary format.
    assert _ReferenceLine(uhd, 2, packets_per_sample=0).compressed(4, 1920, 120)[0]
    assert dsc_fits(uhd, 2, 4, 1920, 120, audio_hz=0, packets_per_sample=0)
    assert primary(uhd, 1, 4, 1920, 112) is None
    assert primary(uhd, 6, 8, 960, 128) == (3, 159)
    assert primary(_table_signal(CTA_MODES[194]), 6, 4, 1920, 128) == (2, 192)

    # Same raster and target, different per-slice rounding. The 8-slice
    # layout crosses the metering limit despite fitting the payload. This
    # is a calculation check only. The editor keeps a separate listed-timing limit.
    fast = _table_signal(CTA_MODES[200])
    line = _ReferenceLine(fast, 5)
    for count, width, fits, expected in (
        (12, 640, True, (8100, 2700, 752, 399068, 4802)),
        (8, 960, False, (8104, 2702, 748, 400991, 4801)),
    ):
        assert line.compressed(count, width, 135) == (fits, expected)
        assert dsc_fits(fast, 5, count, width, 135) is fits


def check_frl_formats():
    # Group the reference full and 4:2:0 limits by nominal clock
    # within these 60 VICs only. They cannot be inferred for other timings.
    vics = (63, 64, 77, 78, *range(93, 108), *range(114, 128), *range(193, 220))
    by_khz = {
        297000: (1, None), 396000: (2, None), 594000: (2, 1), 742500: (3, 2), 1188000: (4, 2),
        1485000: (5, 3), 2376000: (None, 4), 2970000: (None, 5), 4752000: (None, None), 5940000: (None, None),
    }
    for vic in vics:
        signal = _table_signal(CTA_MODES[vic])
        wire = replace(signal, nominal_hz=None)
        for half, minimum in zip((False, True), by_khz[signal.pixel_clock_khz], strict=True):
            assert _FRL_8BPC.get((wire, half)) == minimum, (vic, half)
            if half and signal.pixel_clock_khz in (297000, 396000):
                continue  # Footnote 2 prohibits this sampling.
            for frl in range(1, 7):
                expected, _ = _ReferenceLine(signal, frl).uncompressed(8, half)
                assert uncompressed_fits(signal, frl, only_420=half) is expected, (vic, half, frl)
                # The calculation alone permits one lower rate in these three cases.
                extra = half and ((vic in (124, 125) and frl == 1) or (vic == 127 and frl == 2))
                assert expected == (extra or (minimum is not None and frl >= minimum)), (vic, half, frl)
                if extra:
                    # Keep TMDS below this timing to isolate the table's minimum FRL selector.
                    link = LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=345 if frl == 1 else 600, scdc=True, frl=frl)
                    assert not _fits_link(signal, link, frozenset({(wire, half)}), only_420=half)


def check_dsc_paths():
    # Recover all 44 primary combinations independently from the AMD DML
    # active tri-byte counts. See README.md for the pin and tuple format.
    rows = []
    native_rows = []
    for vic in (96, 97, 101, 102, 106, 107, *range(114, 121), *range(124, 128), *range(193, 220)):
        wire = replace(_table_signal(CTA_MODES[vic]), nominal_hz=None)
        rgb, y422 = _DSC_PRIMARY[wire]
        selector, q = _DSC_PRIMARY_420[wire]
        native_rows.append(f"{vic},{selector},{q}\n")
        row = (vic, *(rgb or (0, 0)), *y422)
        rows.append(",".join(map(str, row)) + "\n")
    normalized = "".join(rows).encode("ascii")
    assert len(rows) == 44 and len(normalized) == 698
    assert hashlib.sha256(normalized).hexdigest() == "2918784e2e4aaf021d6acf93606978e5e1f11d238bd5e8b2f6f6c55a9ff0f800"
    # AMD DC fixed rates joined with DML native selector pairs, indexed by CTA code.
    native_data = "".join(native_rows).encode("ascii")
    assert len(native_data) == 434
    assert hashlib.sha256(native_data).hexdigest() == "4c33a8ade083a458cae8c938c1d22823bd24ecaec59536c9b3859cca1f68bbe2"
    # At the limit a one-sixteenth increase exceeds the metering allowance.
    tight = _table_signal(CTA_MODES[210])
    assert dsc_fits(tight, 2, 8, 1280, 182)
    assert not dsc_fits(tight, 2, 8, 1280, 183)
    # The decode and the effective PPS limits come from distinct tagged source paths.
    sources = {r["id"]: r["url"] for r in read("sources")}
    base = "https://github.com/NVIDIA/open-gpu-kernel-modules/blob/"
    for key, tag, path in (
        ("610", "610.57.04", "timing/nvt_edidext_861.c#L3911-L3921"),
        ("615", "615.71.09", "timing/nvt_edidext_861.c#L3911-L3922"),
        ("620", "620.85.02", "timing/nvt_edidext_861.c#L3911-L3934"),
        ("link620", "620.85.02", "hdmipacket/nvhdmipkt_C671.c#L517-L572"),
        ("pps620", "620.85.02", "timing/nvt_dsc_pps.c#L1319-L1382"),
        ("c671", "615.71.09", "hdmipacket/nvhdmipkt_C671.c#L517-L552"),
        ("pps", "615.71.09", "timing/nvt_dsc_pps.c#L1853-L1865"),
    ):
        assert sources["hdmi-nvidia-" + key] == f"{base}{tag}/src/common/modeset/{path}"
    for tag, prefix in ((3, VSDB), (7, SCDB)):
        # Separate interpretations of the same bytes. No new editing rights for code 8.
        for selector, mhz in ((7, 600), (8, 900)):
            for code, gbps in ((7, 64), (8, 80), (9, 96)):
                body = bytes([120, 128, 16*code, 0, 0, 0, 128, 16*code + selector, 5])
                note = cta_record_summary(tag, prefix + body)
                assert note and "620.85.02" in note and f"at {mhz} MHz" in note
                assert note.count(f"{gbps} Gbit/s") == 2 and note.count("48 Gbit/s") == 2
                assert sink(prefix, body).cta.hf_vsdb.dsc_max_slices_code == selector
        notes = observations(sink(prefix, DSC[:-1] + hexbytes("67 05")))
        # AMD DC and NVIDIA share the 12/600 decode. DRM and libdisplay-info give 16/400.
        assert any(all(term in note for term in (
            "615.71.09", "620.85.02", "16 slices at 400 MHz", "12 at 600 MHz", "340 Mpixel/s",
        )) for note in notes)
    # The model gives 7.6875 bpp for VIC 197 at FRL2. VIC 200 cannot reach
    # 6 bpp at FRL3 using the 32-channel 48 kHz reference and four lanes.
    cinema = Signal(7680, 4320, 48, pixel_clock_khz=2376000, h_total=11000, v_total=4500,
                    sync=(2552, 176, 16, 20, 1, 1))
    fast = Signal(7680, 4320, 100, pixel_clock_khz=4752000, h_total=10560, v_total=4500,
                  sync=(2112, 176, 16, 20, 1, 1))
    line = _ReferenceLine(fast, 3)
    fits, (size, active, blank, _, _) = line.compressed(8, 960, 96)
    assert (line.characters, line.available, active, line.min_blank) == (2947, 2882, 1920, 96)
    assert ceil(Fraction(3 * active, 2)) + line.min_blank > line.available
    assert (size, blank, fits) == (5760, 0, False)
    assert not dsc_fits(fast, 3, 8, 960, 96)
    assert dsc_fits(fast, 4, 8, 960, 96)

    # Independent CTA vectors for VICs 219, 118, 199 and 212, including sync placement.
    wide = Signal(4096, 2160, 120, pixel_clock_khz=1188000, h_total=4400, v_total=2250,
                  sync=(88, 88, 8, 10, 1, 1))
    uhd = replace(wide, width=3840, sync=(176, 88, 8, 10, 1, 1))
    large = Signal(7680, 4320, 60, pixel_clock_khz=2376000, h_total=9000, v_total=4400,
                   sync=(552, 176, 16, 20, 1, 1))
    ultrawide = Signal(10240, 4320, 30, pixel_clock_khz=1485000, h_total=11000, v_total=4500,
                       sync=(288, 176, 16, 20, 1, 1))
    for prefix in (VSDB, SCDB):
        def path(signal, flags, chunk, *, colors=0, selector=0x23, half=False, prefix=prefix):
            vdb = (record(bytes([14, 219, 200]), 7) if half else
                   record(bytes([219, 118, 199, 212, 197, 117, 119, 201]), 2))
            params = HIGH + bytes([0, 0, 0, flags, selector, chunk])
            ext = bytearray(cta(vdb, record(LEGACY), forum(prefix, params)))
            ext[3] = colors
            link = link_limits(parse_edid(document(checksum(ext[:127]))))
            return _can_retain_dsc(signal, link, only_420=half)

        # WO2021155869A1 Table 1 example. Eight slices at 8K120 allow
        # paired 4:2:2 here. The 8 KiB line buffer is a test assumption.
        mode = _table_signal(CTA_MODES[201])
        assert path(mode, 0x80, 7, colors=0x30, selector=0x55)
        assert not path(mode, 0x80, 7, selector=0x55)

        # At FRL1 4K100 reaches 8.5625 bpp, while 4K120 only reaches 7.0625.
        for vic in (117, 119):
            assert path(_table_signal(CTA_MODES[vic]), 0x88, 3, selector=0x13)
        assert not path(uhd, 0x88, 3, selector=0x13)
        assert not path(cinema, 0x88, 7, selector=0x24)
        assert path(cinema, 0x88, 7, colors=0x30, selector=0x24)
        assert path(cinema, 0x88, 7, selector=0x34)
        # VIC 200. Fixed 7 bpp uses 6720 bytes. Flexible 6 bpp uses 5760.
        for flags, chunk in ((0xC0, 6), (0xC8, 5)):
            assert not path(fast, flags, chunk, selector=0x34, half=True)
            assert path(fast, flags, chunk, selector=0x44, half=True)
            assert not path(fast, flags, chunk - 1, selector=0x44, half=True)

        # 4096 pixels at 12 bpp take 6144 bytes. All_bpp also permits 4096 bytes.
        assert path(wide, 0x80, 5) and not path(wide, 0x83, 4)
        assert path(wide, 0x88, 3) and not path(wide, 0x88, 2)
        assert not path(replace(wide, interlaced=True), 0x88, 5)
        alternate = replace(wide, hz=1186813000 / (4400 * 2250), pixel_clock_khz=1186813)
        assert path(alternate, 0x80, 5) and not path(alternate, 0x80, 4)
        custom = replace(wide, sync=(86, 88, 8, 10, 1, 1))
        assert wide in _DSC_PRIMARY and custom not in _DSC_PRIMARY
        assert primary(custom, 2, 4, 1024, 128) == (2, 192)
        assert path(custom, 0x80, 5) and not path(custom, 0x80, 4)
        assert path(custom, 0x88, 3) and not path(custom, 0x88, 2)
        # A retained custom timing can rely on the computed primary. A new
        # timing with the same dimensions and clock still needs an uncompressed link.
        link = link_limits(sink(prefix, hexbytes("78 80 20 00 00 00 80 23 05"), vic=219))
        assert _can_retain_dsc(custom, link, only_420=False)
        try:
            _check_signal(custom, None, link, {wide}, frozenset({(wide, False)}),
                          only_420=False, revision=4, static_range=False)
        except ValueError as exc:
            assert "uncompressed HDMI link budget" in str(exc)
        else:
            raise AssertionError("new mode relied on a retained DSC path")
        # VICs 121–123 fall outside our 44-code subset. AMD DML lines 70–72 and 132–134 give FRL1 at 12 bpp.
        # At 345 MHz TMDS and FRL1 the raw link fails. The computed primary requires
        # two 2560-pixel slices and 7680 bytes. A smaller buffer cannot lower its bpp.
        for vic in (121, 122, 123):
            mode = _table_signal(CTA_MODES[vic])
            wire = replace(mode, nominal_hz=None)
            assert _FRL_8BPC[wire, False] == 2 and wire not in _DSC_PRIMARY
            link = link_limits(sink(prefix, hexbytes("45 80 10 00 00 00 80 12 07"), vic=vic))
            assert not _fits_link(mode, link) and not uncompressed_fits(mode, 1)
            assert primary(mode, 1, 2, 2560, 128) == (1, 192)
            assert _can_retain_dsc(mode, link, only_420=False)
            assert not _can_retain_dsc(mode, replace(link, dsc_kib=7), only_420=False)
        # A 4:2:2 primary fits VIC 118 in 3390 bytes. HDMI requires both color flags.
        for color in (0, 0x10, 0x20, 0x30):
            assert path(uhd, 0x80, 3, colors=color, selector=0x12) is (color == 0x30)
        # 8 slices of 960 pixels at 159/16 bpp require 8 * 1193 bytes.
        assert path(large, 0x80, 9, selector=0x34) and not path(large, 0x80, 8, selector=0x34)
        assert not path(large, 0x80, 9, selector=0x33)
        # VIC 212 fits 14 KiB with eight slices at three lanes of 6 Gbit/s.
        assert path(ultrawide, 0x80, 13, selector=0x24)
        assert not path(ultrawide, 0x80, 12, selector=0x24)
        # Code 7 in NVIDIA 615.71.09. A selected count of eight must itself fit.
        def test_clock(khz, width=7680):
            return replace(large, width=width, pixel_clock_khz=khz, hz=khz * 1000 / (9000 * 4400))

        assert path(test_clock(2720000), 0x88, 7, selector=0x67)
        assert not path(test_clock(3000000), 0x88, 7, selector=0x67)
        # Compare the 615.71.09 PPS throughput predicate for twelve selected slices.
        # Its integer MHz division admits a narrow range above the editor's kHz ceiling.
        for khz, driver_limit, editor_limit in (
            (4080000, True, True), (4080001, True, False), (4091999, True, False), (4092000, False, False),
        ):
            assert (khz // 1000 // 12 <= 340) is driver_limit
            assert path(test_clock(khz), 0x88, 7, selector=0x67) is editor_limit
        assert path(test_clock(4800000), 0x88, 7, selector=0x66)
        assert not path(test_clock(4800000), 0x88, 7, selector=0x67)
        # These wider lines fit a nominal byte count, but exceed either the
        # metering limit (504 tri-bytes) or the available 2861 payload characters.
        assert not path(test_clock(8160000, 6144), 0x88, 7, colors=0x30, selector=0x67)
        assert not path(test_clock(8160000), 0xC0, 7, selector=0x67, half=True)
        # Isolate the doubled per-slice rate with two lines that meet the FRL limits.
        for rate, fits in ((8160000, True), (8160001, False)):
            y422, native = test_clock(rate, 3840), test_clock(rate, 6144)
            assert _ReferenceLine(y422, 6).compressed(12, 320, 112)[0]
            assert _ReferenceLine(native, 6).compressed(12, 512, 96)[0]
            assert path(y422, 0x88, 7, colors=0x30, selector=0x67) is fits
            assert path(native, 0xC0, 7, selector=0x67, half=True) is fits
        # VIC 219. Native support is required independently of the rate flag.
        assert path(wide, 0xC8, 2, half=True) and not path(wide, 0x88, 2, half=True)
        assert not path(wide, 0xC0, 2, half=True) and path(wide, 0xC0, 3, half=True)
        assert not path(wide, 0x80, 3, half=True)


def check_chunks():
    # drm_dsc_compute_rc_parameters, slice_chunk_size. Synthetic 3840 pixels,
    # four slices at 8 + 7/16 bpp. Each slice costs 1012.5 bytes before
    # rounding. Native 4:2:0 uses half width with the doubled PPS rate.
    assert chunk_bytes(4, 960, 135) == 4052
    assert chunk_bytes(4, 480, 270) == 4052
    assert chunk_bytes(1, 3840, 135) == 4050
    for prefix in (VSDB, SCDB):
        short = sink(prefix, DSC)
        absent = short.cta.hf_vsdb
        assert absent.dsc_max_chunk_code is None and absent.dsc_max_chunk_kib is None
        assert "DSC Chunk Code" not in format_hf_vsdb(short)
        warning = "DSC chunk code 0"
        assert not any(warning in s for s in observations(short))
        assert not any(warning in s for s in observations(sink(prefix, HIGH + bytes(6))))
        assert hdmi.set_dsc_max_chunk_bytes(short, 0).raw == short.raw
        inactive = sink(prefix, HIGH + bytes(6)).cta.hf_vsdb
        assert inactive.dsc_max_chunk_code == 0 and not inactive.dsc_max_chunk_bytes
        for code in range(64):
            explicit = sink(prefix, DSC + bytes([code]))
            decoded = explicit.cta.hf_vsdb
            expect = (code, code + 1, 1024 * (code + 1))
            actual = (decoded.dsc_max_chunk_code, decoded.dsc_max_chunk_kib, decoded.dsc_max_chunk_bytes)
            assert actual == expect, (prefix.hex(), code, actual, expect)
            notes = [s for s in observations(explicit) if warning in s]
            assert bool(notes) == (code == 0)
            if not code:
                assert "1 KiB per line" in notes[0] and "620.85.02 records zero" in notes[0]
            assert link_limits(explicit).dsc_kib == code + 1
            assert format_hf_vsdb(explicit)["DSC Max Chunk (KiB)"] == str(code + 1)
            assert hdmi.set_dsc_max_chunk_bytes(short, code + 1).raw == explicit.raw
        reserved = sink(prefix, DSC + hexbytes("c5 3e"))
        for n in (1, 16, 64):
            adjusted = hdmi.set_dsc_max_chunk_bytes(reserved, n)
            assert adjusted.cta.hf_vsdb.raw_payload[-2:] == bytes([191+n, 62])
        rejects("DSC capacity >64 KiB", hdmi.set_dsc_max_chunk_bytes, short, 65)


def check_420():
    for khz, interlaced, fits in ((589999, False, False), (590000, False, True), (590000, True, False)):
        signal = Signal(3840, 2160, 60, interlaced, khz)
        assert _hdmi_420_timing(signal) == fits, (khz, interlaced)
    assert all(t.pixel_clock_khz < 590000 for t in CTA_MODES.values() if t.pixel_repetition > 1)

    # An empty capability bitmap covers eligible entries only. VIC 92
    # exceeds full-rate TMDS but does not meet the 4:2:0 minimum.
    for prefix in (VSDB, SCDB):
        ext = cta(record(bytes([48, 92, 97]), 2), record(bytes([15]), 7),
                  record(LEGACY), forum(prefix, hexbytes("00 00 00 00 28 90")))
        display = parse_edid(document(ext))
        usable = hdmi_vrr_signals(display, inventory(display), link_limits(display))
        assert not any(s.width == 2560 for s in usable)
        assert {s.pixel_clock_khz for s in usable if s.width == 3840} == {593407, 594000}
        assert {s.pixel_clock_khz for s in usable if s.width == 720} == {54000, 54054}


def check_link():
    # NVIDIA #1537, SCDC 31h and 40h read back on the same LG OLED65G4.
    # The same configured rate produced both states. A synthetic 40 Gbit/s
    # advertisement cannot tell them apart, even if the ready bit is set.
    advertised = sink(VSDB, hexbytes("78 80 50"))
    for config, status, locked in ((0x35, 0x5E, 4), (0x35, 0x40, 0)):
        assert config & 15 == advertised.cta.hf_vsdb.max_frl_rate == 5
        assert config >> 4 == 3 and status & 0x40
        assert (status & 0x1E).bit_count() == locked
        assert format_hf_vsdb(advertised)["Max FRL (Gbit/s)"] == "40"

    # Separate M42h examples on slides 14 and 16. Only the SCDC write is raw.
    # Model the displayed clock and FRL fields in a synthetic VSDB. A decoded
    # maximum does not override the editor's supported clock range.
    config = hexbytes("a8 31 09")[2]
    example = sink(VSDB, hexbytes("f0 80 90"))
    hf = example.cta.hf_vsdb
    assert hf.raw_payload == VSDB + hexbytes("f0 80 90")
    assert hf.max_tmds_character_rate_mhz == 1200 and hf.max_frl_rate == config & 15
    assert format_hf_vsdb(example)["Max TMDS Char Rate (MHz)"] == "1200"
    assert format_hf_vsdb(example)["Max FRL (Gbit/s)"] == "96"
    assert any("1200 MHz outside" in note for note in hf.issues)
    load = _table_signal(CTA_MODES[199])
    assert not _fits_link(load, link_limits(example))
    assert not _fits_link(load, link_limits(example), only_420=True)
    fast = link_limits(sink(VSDB, hexbytes("78 80 90")))
    # VIC 199 fits at half sampling on the original ladder. Full sampling
    # would need a rate beyond the line model even with this 96 Gbit/s field.
    assert not _fits_link(load, fast)
    assert _fits_link(load, fast, only_420=True)

    # Only the matching sampling and exact timing can
    # justify a rate above the nominal 16b18b pixel-clock estimate.
    for vic, half, minimum in (
        (118, False, 4), (219, False, 4), (194, False, 4), (199, True, 4),
        (193, False, 5), (212, False, 5), (215, True, 5),
    ):
        mode = _table_signal(CTA_MODES[vic])
        link = LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=600, scdc=True, frl=minimum)
        assert _fits_link(mode, link, only_420=half)
        # Require the matching format in the original display.
        wire = replace(mode, nominal_hz=None)
        assert _fits_link(mode, link, frozenset({(wire, half)}), only_420=half)
        assert not _fits_link(mode, link, frozenset(), only_420=half)
        assert not _fits_link(mode, link, frozenset({(wire, not half)}), only_420=half)
        assert not _fits_link(mode, replace(link, frl=minimum - 1), only_420=half)
        assert not _fits_link(mode, replace(link, scdc=False), only_420=half)
        other = replace(mode, sync=(mode.sync[0] + 1, *mode.sync[1:]))
        assert not _fits_link(other, link, only_420=half)
        original = frozenset({(replace(other, nominal_hz=None), half)})
        assert _fits_link(other, link, original, only_420=half)
        if half:
            assert not _fits_link(mode, link)
        if vic == 118:
            partner = replace(mode, hz=1186813000 / (4400 * 2250), pixel_clock_khz=1186813)
            assert _fits_link(partner, link)

    # The higher selectors still use the 24 or 12 bits/pixel estimate.
    for code, full, half in ((7, 2370370, 4740740), (8, 2962962, 5925925), (9, 3555555, 7111111)):
        link = LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=600, scdc=True, frl=code)
        for only_420, limit in ((False, full), (True, half)):
            mode = Signal(7680, 4320, 60, pixel_clock_khz=limit)
            assert _fits_link(mode, link, only_420=only_420)
            assert not _fits_link(replace(mode, pixel_clock_khz=limit + 1), link, only_420=only_420)
            assert not _fits_link(mode, replace(link, scdc=False), only_420=only_420)
    for row in read("link"):
        legacy, high, scdc, frl, half, khz, fits = map(int, row.values())
        link = LinkLimits(hdmi=True, tmds_mhz=legacy, forum_mhz=high, scdc=bool(scdc), frl=frl)
        mode = Signal(1920, 1080, 60, pixel_clock_khz=khz)
        if _fits_link(mode, link, only_420=bool(half)) != bool(fits):
            failures.append(f"link {legacy}/{high} SCDC={scdc} FRL={frl} 420={half} at {khz} kHz expected {fits}")
    for prefix in (VSDB, SCDB):
        body = hexbytes("78 80 00")
        lower = LEGACY[:6] + b"\x2d"  # 225 MHz
        old = sink(prefix, body, legacy=lower)
        gap = sink(prefix, body, legacy=lower, vic=63)  # 297 MHz
        high = sink(prefix, body, legacy=lower, vic=97)  # 594 MHz
        before = sink(prefix, body, vic=63)
        for fn in (validate_export, validate_candidate):
            # Keep the same raster ceiling so DRM does not infer new display modes.
            fn(sink(prefix, body, legacy=lower, vic=96).raw, high.raw)
            fn(gap.raw, gap.raw)  # Existing firmware declaration can be inspected and retained.
            rejects(f"{fn.__name__} adds timing inside TMDS gap", fn, old.raw, gap.raw)
            rejects(f"{fn.__name__} lowers legacy clock below retained timing", fn, before.raw, gap.raw)


def check_placement():
    empty = cta()
    with_legacy = cta(record(LEGACY))
    scdb = cta(record(LEGACY), forum(SCDB, HIGH))
    full = cta(record(LEGACY), forum(VSDB, HIGH))
    proper = document(scdb, empty)
    for fn in (validate_export, validate_candidate):
        fn(proper, proper)
        rejects("new SCDB outside physical block 1", fn, proper, document(empty, scdb))
        rejects("HDMI VSDB outside the first CTA", fn, document(full, empty), document(empty, full))
        # Both declarations follow a block map here. Only the SCDB form
        # has the extra physical-block restriction in edid-decode.
        mapping = checksum(hexbytes("f0 02 02"))
        before = document(full, empty, revision=3)
        fn(before, document(mapping, full, empty, revision=3))
        rejects("SCDB after an EDID 1.3 map", fn, document(scdb, empty, revision=3),
                document(mapping, scdb, empty, revision=3))
    rejects("add SCDB to later CTA", hdmi.add_hdmi_forum,
            parse_edid(document(empty, with_legacy)).with_extension(2), scdb=True)


def check_captured_layouts():
    # Public extension bytes under a synthetic base. A valid checksum on every
    # block is insufficient when a reader truncates or repeats a transaction.
    samples = {}
    for row in read("extension-captures"):
        items = samples.setdefault(row["sample"], [])
        assert len(items) + 1 == int(row["block"])
        raw = hexbytes(row["hex"])
        assert len(raw) == 128 and sum(raw) % 256 == 0
        items.append(raw)
    for name, count, tags, checksums in (
        ("AW3425DWM", 1, "02 70", "51 90"),
        ("TCL9653", 1, "02 02 02", "60 9d 07"),
        ("C49RG90SSR", 3, "f0 02 70", "9e 7f 90"),
    ):
        items = samples.pop(name)
        assert bytes(b[0] for b in items) == hexbytes(tags)
        assert bytes(b[-1] for b in items) == hexbytes(checksums)
        raw = document(*items, count=count)
        validate_complete_edid(raw)
        assert layout.extension_count(raw) == len(items)
        assert layout.extension_override(raw) == (len(items) if count == 1 else None)
        assert parse_edid(raw).effective_extension_count == len(items)
        for item in items:
            if item[0] == 2:
                assert layout.pack_cta(item, [r.wire for r in layout.cta_records(item)]) == item
            elif item[0] == 0x70:
                assert layout.pack_displayid(item, [r.wire for r in layout.displayid_records(item)]) == item
        if name == "AW3425DWM":
            assert layout.extension_count(raw[:256]) == 2
            rejects("truncated after one CTA", validate_complete_edid, raw[:256])
        if name == "C49RG90SSR":
            assert items[0][:3] == hexbytes("f0 02 70")
            rejects("reversed mapped order", validate_complete_edid, document(items[0], items[2], items[1]))
    block, = samples.pop("XG27UCDMG")
    assert not samples and block[-1] == 0x28 and block[4:7] == hexbytes("e2 78 02")
    half = document(block)
    rejects("duplicated base and CTA", validate_complete_edid, half + half)
    rejects("repeated base instead of the final block", validate_complete_edid, half + half[:128])


def check_override():
    empty = cta()
    # CTA-861-I Tables 64 and 123. Check multiplicity independently of block placement.
    # SBTM bytes are opaque here. No assertion about validity of the SBTM body.
    for control, name in (
        (hexbytes("e2 78 02"), "extension override"),
        (forum(SCDB, HIGH), "sink capability"),
        (hexbytes("e2 7a 00"), "source-based tone mapping"),
    ):
        before = cta(control, record(LEGACY)) if control[1] == 120 else cta(record(LEGACY), control)
        count = 1 if control[1] == 120 else 2
        problem = f"Duplicate CTA HDMI Forum {name} data block"
        for extra, expected in ((empty, 0), (cta(control), 1)):
            issues = declaration_issues(parse_edid(document(before, extra, count=count)))
            assert issues.count(problem) == expected, (name, issues)
    # Compare NVIDIA 615.71.09 Edid::getBlockCount with the reader after the first two blocks.
    # For this fixed revision 3 CTA, only a base count of one selects the override in NVIDIA.
    first = cta(hexbytes("e2 78 03"), record(LEGACY))
    for revision in (3, 4):
        for base, total, extensions in ((0, 1, 0), (1, 4, 3), (2, 3, 3), (3, 4, 3)):
            raw = document(first, empty, empty, count=base, revision=revision)
            prefix = raw[:256]
            nvidia = 1 + (prefix[134] if prefix[126] == 1 else prefix[126])
            assert (nvidia, layout.extension_count(prefix)) == (total, extensions), (revision, base)
            if base == 1:
                validate_complete_edid(raw)
            else:
                rejects(f"override with base count {base}", validate_complete_edid, raw)
    for n in (2, 3, 126, 127, 128, 254, 255):
        control = cta(bytes([226, 120, n]), record(LEGACY))
        raw = document(control, *([empty] * (n - 1)), count=1)
        assert layout.extension_override(raw) == n
        assert parse_edid(raw).effective_extension_count == n
        validate_complete_edid(raw)
    conventional = document(cta(record(LEGACY)), empty)
    override = blocks.set_extension_override(parse_edid(conventional), True)
    assert override.raw == document(cta(hexbytes("e2 78 02"), record(LEGACY)), empty, count=1)
    assert blocks.set_extension_override(override, False).raw == conventional
    assert blocks.remove_extension(override, 2).raw == document(cta(record(LEGACY)))
    rejects("author a redundant one-extension override", blocks.set_extension_override,
            parse_edid(document(empty)), True)
    one = document(cta(hexbytes("e2 78 01")))
    zero = document(cta(hexbytes("e2 78 00")))
    oversized = document(cta(hexbytes("e3 78 02 00")), empty, count=1)
    assert layout.extension_override(zero) == 0 and layout.extension_count(zero) == 1
    assert layout.extension_override(oversized) is None and layout.extension_count(oversized) == 1
    assert layout.extension_override(one) == 1 and layout.extension_count(one) == 1
    normal = document(empty)
    correct = document(cta(hexbytes("e2 78 02")), empty, count=1)
    newer = document(checksum(hexbytes("02 04 07 00 e2 78 02")), empty, count=1)
    assert layout.extension_override(newer) == 2
    for validate in (validate_export, validate_candidate):
        validate(newer, newer)
        validate(newer, correct)
        try:
            validate(correct, newer)
        except ValueError as exc:
            assert "Use CTA revision 3" in str(exc), exc
        else:
            raise AssertionError("Raw edit introduced an override outside CTA revision 3")
        validate(one, one)
        validate(one, normal)
        try:
            validate(normal, one)
        except ValueError as exc:
            assert "Redundant HF-EEODB" in str(exc), exc
        else:
            raise AssertionError("Raw edit introduced a one-extension override")
    for raw in (zero, oversized,
                document(cta(hexbytes("e2 78 02")), empty),
                document(cta(hexbytes("e2 78 03")), empty, count=1),
                document(cta(hexbytes("e2 78 02 e2 78 02")), empty, count=1),
                document(cta(record(LEGACY), hexbytes("e2 78 02")), empty),
                document(empty, cta(hexbytes("e2 78 02"))),
                document(cta(hexbytes("e3 78 02 00")), empty)):
        rejects("malformed or misplaced HF-EEODB", validate_complete_edid, raw)
    # A DTD clock at offset four must never become a control record.
    assert layout.extension_override(document(checksum(hexbytes("02 03 04 00 e2 78 02")))) is None


def check_locale():
    # This mixed document exercises the generic editor, outside the HDMI sink profile.
    # The low country bit borders the language field. Use adjacent country
    # codes so the two words differ in exactly that bit.
    assert {"alpha3": "ENG", "wire": "15c7"} in read("../identity/languages")
    assert {"numeric3": "833", "alpha2": "IM", "alpha3": "IMN"} in read("../identity/countries")
    inherited = document(cta(hexbytes("e2 78 01")))
    for country, packed in ((832, "01 a0 15 c7"), (833, "01 a0 95 c7")):
        edited = add_localized_table(parse_edid(inherited), language="eng", country=country, model="A")
        assert edited.raw[132:135] == hexbytes("e2 78 02")
        assert edited.raw[263:267] == hexbytes(packed)
        entry, = edited.extension(2).decoded.tables
        assert (entry.country, entry.language) == (country, "ENG")
        assert blocks.remove_extension(edited, 2).raw == document(cta())


checks = (check_legacy, check_video, check_forum, check_vrr, check_selectors, check_dsc_paths, check_chunks,
          check_420, check_link, check_frl_examples, check_frl_formats, check_placement,
          check_captured_layouts, check_override, check_locale)
for check in checks:
    try:
        check()
    except (AssertionError, ValueError) as exc:
        frame = exc.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        failures.append(f"{check.__name__} line {frame.tb_lineno}: {type(exc).__name__} {exc}")
if failures:
    raise SystemExit("\n".join(failures))
print("HDMI checks passed. Both Forum records, 28 flags, 10 FRL codes, 8 slice codes, "
      "64 chunk codes, legacy timing and 3D, VRR, link budgets and extension counts.")
