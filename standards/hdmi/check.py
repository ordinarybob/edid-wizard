"""Offline HDMI field probes. Run python3 -I -B check.py SOURCE_DIR."""
import csv
import sys
from dataclasses import replace
from pathlib import Path

if len(sys.argv) != 2 or not __debug__:
    raise SystemExit("Use python3 -I -B check.py SOURCE_DIR without optimization")
HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[1]).resolve()
if not (ROOT / "edid_wizard" / "modifier" / "hdmi.py").is_file():
    raise SystemExit("SOURCE_DIR must contain edid_wizard/modifier/hdmi.py")
sys.path.insert(0, str(ROOT))
from edid_wizard import layout
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.diagnostics import observations
from edid_wizard.format import cta_record_summary, format_hf_vsdb
from edid_wizard.modes import CTA_MODES
from edid_wizard.modifier import add_localized_table, blocks, hdmi
from edid_wizard.parser import parse_cta_block, parse_edid
from edid_wizard.signals import HDMI_VICS, Signal
from edid_wizard.validation import (
    LinkLimits,
    _can_retain_dsc,
    _fits_link,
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
    assert len(rows) == 4
    for row in rows:
        code, alias, width, height, rate, khz, ht, vt = map(int, row.values())
        mode = CTA_MODES[alias]
        assert HDMI_VICS[code] == alias
        assert (mode.width, mode.height, mode.refresh_hz, mode.pixel_clock_khz, mode.h_total,
                mode.v_total, mode.interlaced) == (width, height, rate, khz, ht, vt, False)
        assert ht * vt * rate == khz * 1000
        source = parse_edid(document(cta(record(bytes([alias]), 2), record(LEGACY))))
        target = hdmi.set_hdmi_vics(source, [code])
        assert target.cta.hdmi_vsdb.raw_payload == LEGACY + bytes([32, 0, 32, code])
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


def check_selectors():
    rates, slices = read("frl"), read("slices")
    assert [int(r["selector"]) for r in rates] == list(range(10))
    assert [int(r["selector"]) for r in slices] == list(range(8))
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


def check_dsc_paths():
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
        assert any("615.71.09" in s and "620.85.02" in s and "340 Mpixel/s" in s for s in notes)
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
            vdb = record(b"\x0e\xdb", 7) if half else record(bytes([219, 118, 199, 212]), 2)
            params = HIGH + bytes([0, 0, 0, flags, selector, chunk])
            ext = bytearray(cta(vdb, record(LEGACY), forum(prefix, params)))
            ext[3] = colors
            link = link_limits(parse_edid(document(checksum(ext[:127]))))
            return _can_retain_dsc(signal, link, only_420=half)

        # 4096 pixels at 12 bpp take 6144 bytes. All_bpp also permits 4096 bytes.
        assert path(wide, 0x80, 5) and not path(wide, 0x83, 4)
        assert path(wide, 0x88, 3) and not path(wide, 0x88, 2)
        assert not path(replace(wide, interlaced=True), 0x88, 5)
        alternate = replace(wide, hz=1186813000 / (4400 * 2250), pixel_clock_khz=1186813)
        assert path(alternate, 0x80, 5) and not path(alternate, 0x80, 4)
        custom = replace(wide, sync=(86, 88, 8, 10, 1, 1))
        assert not path(custom, 0x80, 5) and path(custom, 0x88, 5)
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
        assert path(test_clock(4080000), 0x88, 7, selector=0x67)
        assert not path(test_clock(4080001), 0x88, 7, selector=0x67)
        assert path(test_clock(4800000), 0x88, 7, selector=0x66)
        assert not path(test_clock(4800000), 0x88, 7, selector=0x67)
        # Native pairs get twice the rate. Both lines fit the independent FRL 6 budget.
        for rate, fits in ((8160000, True), (8160001, False)):
            assert path(test_clock(rate, 6144), 0x88, 7, colors=0x30, selector=0x67) is fits
            assert path(test_clock(rate), 0xC0, 7, selector=0x67, half=True) is fits
        # Native 4:2:0 is a separate conditional minimum, not an RGB primary.
        assert path(wide, 0xC0, 2, half=True) and not path(wide, 0x80, 2, half=True)


def check_chunks():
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
            assert any(warning in s for s in observations(explicit)) == (code == 0)
            assert link_limits(explicit).dsc_kib == code + 1
            assert format_hf_vsdb(explicit)["DSC Max Chunk (KiB)"] == str(code + 1)
            assert hdmi.set_dsc_max_chunk_bytes(short, code + 1).raw == explicit.raw
        reserved = sink(prefix, DSC + hexbytes("c5 3e"))
        for n in (1, 16, 64):
            adjusted = hdmi.set_dsc_max_chunk_bytes(reserved, n)
            assert adjusted.cta.hf_vsdb.raw_payload[-2:] == bytes([191+n, 62])
        rejects("DSC capacity >64 KiB", hdmi.set_dsc_max_chunk_bytes, short, 65)


def check_420():
    from edid_wizard.signals import inventory
    from edid_wizard.validation import _hdmi_420_timing, hdmi_vrr_signals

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


def check_override():
    empty = cta()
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
    for raw in (document(cta(hexbytes("e2 78 00"))),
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
          check_420, check_link, check_placement, check_override, check_locale)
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
