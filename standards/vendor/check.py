"""Offline vendor block probes. Use python3 -I -B check.py SOURCE_DIR."""

import csv
import math
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
hx = bytes.fromhex
VIDEO = hx("41 10")
AMD = hx("6f 1a0000 03 41 28 90 42 c4 10 20 30 40 68 f1")
VISION = hx("eb 01 46d000 4b 1e 83 49 5a ac 6b")
HDR = hx("e5 01 8b8490 6d")
AUDIO = hx("e6 11 46d000 70 01")


def rows(name):
    with (HERE / (name + ".csv")).open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, strict=True):
            assert None not in row and None not in row.values(), row
            wire = hx(row["wire"])
            assert (wire[0] & 31) == len(wire) - 1, row
            yield wire, row


def rejected(reason, function, *args, **kwargs):
    try:
        function(*args, **kwargs)
    except ValueError as exc:
        assert reason.lower() in str(exc).lower(), (reason, str(exc))
    else:
        raise AssertionError(f"{function.__name__} accepted {reason}")


def checksum(data):
    assert len(data) <= 127
    return data.ljust(127, b"\0") + bytes([-sum(data) & 255])


def displayid(payload, *, use=2, version=0x20):
    section = bytes([version, len(payload), use, 0]) + payload
    return checksum(b"\x70" + section + bytes([-sum(section) & 255]))


def document(*records, embedded=False, flags=64):
    # Independent EDID 1.4 with an explicit 1080p timing. Both CTA and
    # DisplayID wrappers are assembled without using application encoders.
    base = bytearray(127)
    base[:10] = hx("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = hx("01 21 01 04 80")
    base[24] = 3
    base[35] = 32
    base[38:54] = hx("01 01") * 8
    base[54:72] = hx("02 3a 80 18 71 38 2d 40 58 2c 45 00 28 96 21 00 00 1e")
    base[72:90] = hx("00 00 00 fd 00 18 90 0f aa 41 00 0a") + b" " * 6
    base[90:126] = hx("00 00 00 10").ljust(18, b"\0") * 2
    base[126] = 1
    body = b"".join(records)
    if embedded:
        child = bytes([0x81, 0, len(body)]) + body
        return checksum(base) + displayid(child)
    extension = bytes([2, 3, len(body) + 4, flags]) + body
    return checksum(base) + checksum(extension)


def sink(*records):
    return parse_edid(document(*records))


def check_identifiers():
    vendors = list(rows("vendors"))
    assert len(vendors) == 12
    for wire, row in vendors:
        tag, body = wire[0] >> 5, wire[1:]
        prefix = 1 if tag == 7 else 0
        assert body[prefix:prefix + 3] == int(row["id"], 16).to_bytes(3, "little")
        name = "capabilities" if tag == 3 else {1: "video", 17: "audio"}[body[0]]
        doc = sink(wire)
        item = inspect_document(doc)["extensions"][0]["records"][0]
        assert item["name"] == row["name"] + " " + name
        assert hx(item["wire"]) == wire
        if row["id"] == "CA125C":
            assert row["registry"] == "CID" and len(body) == 21
            assert body[3:5] == hx("03 44") and len(body[5:]) == 16
        if row["id"] not in ("00001A", "00D046", "90848B"):
            assert doc.cta.records[0].decoded is None
            validate_candidate(doc.raw, doc.raw)
            changed = wire[:-1] + bytes([wire[-1] ^ 1])
            rejected("vendor-specific", validate_candidate, doc.raw, document(changed))
    # The same identifier under a different tag cannot imply the known service.
    mixed = sink(hx("64 46d000 23 e5 11 8b8490 01 e5 01 1a0000 42"))
    assert all(record.decoded is None for record in mixed.cta.records)


def check_cids():
    examples = {row["id"]: wire for wire, row in rows("vendors") if row["registry"] == "CID"}
    assert set(examples) == {"CA125C", "1ABBFB"}
    assert examples["CA125C"][:4] == hx("75 5c12ca")
    assert examples["1ABBFB"] == hx("65 fbbb1a 01 02")
    for wire in (examples["1ABBFB"], hx("65 fbbb1a a5 5a")):
        doc = sink(wire, VIDEO)
        first, second = doc.cta.records
        assert first.decoded is None and first.payload[3:] == wire[4:]
        assert second.decoded[0].vic == 16
        entry = inspect_document(doc)["extensions"][0]["records"][0]
        assert entry["name"] == "UHD Alliance capabilities" and "summary" not in entry
        assert hx(entry["wire"]) == wire

    # ETSI Table E.3 supplies just the prefix here. Complete its declared
    # length with opaque filler, without assigning the misnumbered flags.
    prefix = hx("e5 01 b19fea")
    for filler in (b"\0", b"\xff"):
        wire = prefix + filler
        first, second = sink(wire, VIDEO).cta.records
        assert first.tag == 7 and first.payload[0] == 1 and first.decoded is None
        assert int.from_bytes(first.payload[1:4], "little") == 0xEA9FB1
        assert encode_cta(first.tag, first.payload) == wire and second.decoded[0].vic == 16


def check_microsoft():
    identifier = hx("00 11 22 33 44 55 66 77 88 99 aa bb cc dd ee ff")
    for version, flags, expected in (
        (1, 0x07, "Virtual reality (0x07)"),
        (2, 0x08, "Augmented reality (0x08)"),
        (3, 0x44, "Desktop productivity (0x04) · Desktop · Requests Windows compositor only"),
        (3, 0x30, "Video wall (0x10) · Outside desktop · Allows other compositors on Windows"),
    ):
        wire = hx("75 5c12ca") + bytes([version, flags]) + identifier
        doc = sink(wire)
        item = inspect_document(doc)["extensions"][0]["records"][0]
        assert item["name"] == "Microsoft capabilities"
        assert item["summary"] == f"Microsoft v{version} · {expected}"
        assert hx(item["wire"]) == wire and doc.cta.records[0].payload[5:] == identifier
    # An unfamiliar version or truncated ID cannot establish display usage.
    for wire in (hx("75 5c12ca 04 44") + identifier, hx("74 5c12ca 03 44") + identifier[:-1]):
        item = inspect_document(sink(wire))["extensions"][0]["records"][0]
        assert "summary" not in item and hx(item["wire"]) == wire


def check_framing():
    for tag, ext in ((3, b""), (7, b"\x01"), (7, b"\x11")):
        for count in (0, 1, 2, 3, 31 - len(ext)):
            body = ext + hx("56 34 12").ljust(count, b"\xa5")[:count]
            wire = bytes([tag * 32 + len(body)]) + body
            for embedded in (False, True):
                data = document(wire, VIDEO, embedded=embedded)
                doc = parse_edid(data)
                first, second = doc.displayid.nested_cta_records if embedded else doc.cta.records
                assert first.payload == body and second.decoded[0].vic == 16
                if count < 3:
                    assert first.error and first.decoded is None
                    rejected("Truncated", validate_draft, data)
                    rejected("Truncated", validate_export, document(), data)
                else:
                    assert not first.error
                    assert encode_cta(tag, body) == wire
                    validate_draft(data)
        rejected("31 payload", encode_cta, tag, bytes(32))
    # Repetition is permitted. No implicit concatenation of private bytes.
    repeated = document(hx("63 563412 64 563412 aa e4 01 563412 e4 11 563412"))
    validate_export(document(), repeated)
    assert len(parse_edid(repeated).cta.records) == 4
    assert len(parse_edid(repeated).cta.other_vsdbs) == 2
    rejected("Basic Audio", validate_draft, document(AUDIO, flags=0))


def check_amd():
    vectors = list(rows("amd"))
    assert len(vectors) == 10
    for wire, row in vectors:
        doc = sink(wire)
        amd = doc.cta.amd_vsdb
        assert amd and amd.raw_payload == wire[1:], row
        assert amd.version == int(row["version"])
        assert amd.feature_caps == int(row["features"], 16)
        assert amd.freesync_supported is bool(int(row["enabled"]))
        assert amd.freesync_vcp_code == int(row["vcp"], 16)
        assert amd.replay_supported is bool(int(row["replay"]))
        assert amd.panel_type == (int(row["panel"]) if row["panel"] else None)
        assert bytes(amd.luminance_codes) == hx(row["luminance"])
        low, legacy, high = (int(row[key]) for key in ("min_hz", "legacy_hz", "max_hz"))
        assert (amd.min_refresh_rate_hz, amd.legacy_max_refresh_rate_hz, amd.max_refresh_rate_hz) == (low, legacy, high)
        link = link_limits(doc)
        assert (link.amd_min, link.amd_max) == ((low, high) if amd.freesync_supported else (0, 0))
        if amd.version > 3:
            assert amd.issues and "version 3" in amd.issues[0]
            rejected("explicitly", set_freesync_range, doc, low, high)
        else:
            assert set_freesync_range(doc, low, high, enabled=amd.freesync_supported).raw == doc.raw
            muted = set_freesync_range(doc, low, high, enabled=False)
            assert muted.raw == document(wire[:5] + bytes([wire[5] & 254]) + wire[6:])
            validate_candidate(doc.raw, muted.raw)
    for version, size in ((1, 8), (2, 13), (3, 15), (4, 15)):
        short = bytes([95 + size]) + hx("1a0000") + bytes([version]) + bytes(size - 5)
        rejected("too short", validate_draft, document(short))
    rejected("version 0", validate_draft, document(hx("68 1a0000 00 01 30 78 00")))
    for maximum in (255, 256, 1023, 1024, 2048, 4095):
        made = set_freesync_range(sink(), 40, maximum)
        wire = hx("1a0000") + bytes([1 if maximum < 256 else 3, 1, 40, 255, 0])
        if maximum >= 256:
            wire += bytes(5) + (maximum % 1024).to_bytes(2, "little")
        if maximum >= 1024:
            wire += bytes(5) + bytes([maximum // 1024])
        assert made.raw == document(bytes([96 + len(wire)]) + wire)
    rejected("4095", set_freesync_range, sink(), 40, 4096)
    rejected("version 3", set_freesync_range, sink(), 40, 256, version=2)


def check_amd_lengths():
    for size in range(15, 32):
        wire = bytes([96 + size]) + AMD[1:] + bytes([3] * (size - 15))
        doc = sink(wire)
        amd = doc.cta.amd_vsdb
        assert amd.raw_payload == wire[1:]
        # CRU FreeSyncRangeClass reads only these ten bits even on longer records.
        cru_max = wire[14] + 256 * (wire[15] & 3)
        assert cru_max == 360 and amd.legacy_max_refresh_rate_hz == 144
        assert amd.max_refresh_rate_hz == cru_max + (3072 if size >= 21 else 0)
        if size <= 21:
            assert link_limits(doc).amd_max == (360 if size < 21 else 3432)
        else:
            assert "Linux DRM ignores" in doc.cta.amd_vsdb.issues[0]
            assert (link_limits(doc).amd_min, link_limits(doc).amd_max) == (0, 0)
            validate_candidate(doc.raw, doc.raw)
            validate_candidate(doc.raw, document())
            edit = set_freesync_range(doc, 48, 120)
            assert edit.cta.amd_vsdb.raw_payload[21:] == wire[22:]
            validate_export(doc.raw, edit.raw)
            rejected("AMD display", validate_candidate, doc.raw, edit.raw)
            rejected("ignored by Linux", set_vrr_goal, doc, 48, 120)
    old = sink(AMD)
    narrow = set_freesync_range(old, 48, 300)
    assert narrow.raw == document(hx("6f 1a0000 03 41 30 90 42 c4 10 20 30 40 2c f1"))
    validate_candidate(old.raw, narrow.raw)
    fields = dict(format_all_fields(narrow))
    assert fields["AMD Legacy Max (Hz)"] == "144" and fields["AMD FreeSync Max (Hz)"] == "300"
    assert fields["AMD Luminance Codes"] == "16, 32, 48, 64"
    reduced = set_freesync_range(narrow, 48, 120)
    assert reduced.cta.amd_vsdb.legacy_max_refresh_rate_hz == 120
    validate_candidate(narrow.raw, reduced.raw)
    higher_legacy = hx("6f 1a0000 03 41 30 91 42 c4 10 20 30 40 2c f1")
    rejected("AMD display", validate_candidate, old.raw, document(higher_legacy))
    rejected("legacy fallback", set_freesync_range, old, 150, 300)
    rejected("FreeSync", validate_export, old.raw, set_freesync_range(old, 40, 361).raw)
    for position, value in ((7, 255), (8, 3), (9, 0), (10, 99), (15, 5)):
        changed = AMD[:position] + bytes([value]) + AMD[position + 1:]
        rejected("AMD display", validate_candidate, old.raw, document(changed))


def check_amd_vcp():
    # This probe concerns the declaration. The active driver can still apply a filter.
    for vcp in (0, 0x42):
        doc = sink(AMD[:8] + bytes([vcp]) + AMD[9:])
        amd = doc.cta.amd_vsdb
        assert amd.freesync_supported and amd.freesync_vcp_code == vcp
        assert dict(format_all_fields(doc))["AMD FreeSync VCP Code"] == f"0x{vcp:02X}"
        assert (link_limits(doc).amd_min, link_limits(doc).amd_max) == (40, 360)

    # October connector fixture with the control code varied alone.
    # This record provides the parsed inputs to the Linux decision check.
    example = hx("6f 1a0000 03 01 18 00 00 00 00 00 00 00 3c 00")
    for code in (0, 0xe3):
        doc = sink(example[:8] + bytes([code]) + example[9:])
        amd = doc.cta.amd_vsdb
        assert (amd.version, amd.freesync_supported, amd.freesync_vcp_code) == (3, True, code)
        assert (link_limits(doc).amd_min, link_limits(doc).amd_max) == (24, 60)

    # AMD/Xilinx HDMI PassThrough SampleEdid_2 at offsets 180–193.
    sample = hx("6d 1a0000 02 1b 1e 90 00 04 64 32 14 00")
    example = parse_edid(document(sample, embedded=False, flags=0))
    (record,) = example.cta.records
    assert encode_cta(record.tag, record.payload) == sample
    declared = record.decoded
    assert (declared.version, declared.feature_caps) == (2, 0x1B)
    assert declared.freesync_supported and declared.freesync_vcp_code == 0
    assert bytes(declared.luminance_codes) == hx("64 32 14 00")
    advertised = link_limits(example)
    assert (advertised.amd_min, advertised.amd_max) == (30, 144)

    # Isolate SDC4197 and LG in DisplayID CTA collections and Innolux and Samsung in CTA extensions.
    for wire, embedded, version, low, high, luminance in (
        (hx("73 1a0000 03 03 30 78 00 a0 74 02 60 02 78 00 00 00 00 8d"), True, 3, 48, 120, hx("74 02 60 02")),
        (hx("6f 1a0000 03 01 28 3c 00 00 53 51 53 51 3c 00"), True, 3, 40, 60, hx("53 51 53 51")),
        (hx("68 1a0000 01 01 28 3c 00"), False, 1, 40, 60, b""),  # N140JCA-ELK, 84h–8Ch
        (hx("68 1a0000 01 01 30 4b 00"), False, 1, 48, 75, b""),  # Samsung S22C31x HDMI, offset 147
        (hx("72 1a0000 03 01 30 78 00 00 00 00 00 00 78 00 00 00 00"), False, 3, 48, 120, bytes(4)),  # N160JME-GL2
        (hx("72 1a0000 03 01 3c a5 00 00 00 00 00 00 a5 00 00 00 00"), False, 3, 60, 165, bytes(4)),  # N160JME-GE2
    ):
        doc = parse_edid(document(wire, embedded=embedded, flags=0))
        (record,) = doc.displayid.nested_cta_records if embedded else doc.cta.records
        assert encode_cta(record.tag, record.payload) == wire
        amd = record.decoded
        assert amd.version == version and amd.feature_caps == wire[5] and amd.freesync_supported
        assert amd.freesync_vcp_code == 0 and bytes(amd.luminance_codes) == luminance
        assert (amd.min_refresh_rate_hz, amd.legacy_max_refresh_rate_hz, amd.max_refresh_rate_hz) == (low, high, high)
        link = link_limits(doc)
        assert (link.amd_min, link.amd_max) == (low, high)


def check_vision():
    vectors = list(rows("vision"))
    assert len(vectors) == 7
    for wire, row in vectors:
        doc = sink(wire)
        dv = doc.cta.dolby_vision_vsdb
        assert dv and dv.profile and dv.raw_payload == wire[2:] and not dv.issues, row
        p = dv.profile
        for key, value in (
            ("version", p.version), ("dm", p.dm_version), ("minor", p.dm_minor_version),
            ("y422", p.supports_yuv422_12bit), ("p60", p.supports_2160p60), ("dimming", p.supports_global_dimming),
            ("backlight", p.supports_backlight_control), ("backlight_min", p.backlight_min),
            ("p3", p.p3_d65), ("low_latency", p.low_latency), ("interface", p.interface), ("depth", p.rgb_444_depth),
            ("min_pq", p.target_min_pq), ("max_pq", p.target_max_pq),
        ):
            assert value == (int(row[key]) if row[key] else None), (wire, key, value, row[key])
        for key, value in zip(
            ("rx", "ry", "gx", "gy", "bx", "by", "wx", "wy"),
            (p.red_x, p.red_y, p.green_x, p.green_y, p.blue_x, p.blue_y, p.white_x, p.white_y), strict=True,
        ):
            assert value == (int(row[key]) / int(row["grid"]) if row[key] else None), (wire, key, value)
        assert math.isclose(p.target_min_nits, float(row["min_nits"]), rel_tol=2e-12)
        assert math.isclose(p.target_max_nits, float(row["max_nits"]), rel_tol=2e-12)
        assert set_dolby_vision(sink(), payload=wire[2:]).raw == doc.raw
        if p.version == 1:
            rejected("without PQ", set_dolby_vision, doc, target_min_pq=0)
        else:
            assert set_dolby_vision(doc, target_min_pq=p.target_min_pq, target_max_pq=p.target_max_pq).raw == doc.raw
        dim = bytearray(wire)
        dim[5 if p.version == 0 else 6] ^= 1 if p.version == 1 else 4
        assert set_dolby_vision(doc, global_dimming=not p.supports_global_dimming).raw == document(dim)
    zero = vectors[0][0]
    assert set_dolby_vision(sink(zero), target_min_pq=0xABC, target_max_pq=0xDEF).raw == document(
        zero[:-4] + hx("cf ab de 41"))
    inverted = document(zero[:-4] + hx("f0 ff 01 41"))
    rejected("minimum PQ", validate_export, document(zero), inverted)
    validate_export(inverted, document(zero))


def check_vision_v2():
    base = sink(VISION)
    for i in range(32):
        wire = VISION[:6] + bytes([8 * i + 6, 8 * (31 - i) + 3]) + VISION[8:]
        low, high = i * 20, 4070 - i * 65
        record = set_dolby_vision(base, target_min_pq=low, target_max_pq=high)
        assert record.raw == document(wire)
        profile = record.cta.dolby_vision_vsdb.profile
        assert (profile.target_min_pq, profile.target_max_pq) == (low, high)
    for depth, bits in enumerate((0, 10, 12, None)):
        for interface in range(4):
            wire = VISION[:7] + bytes([128 + interface, 72 + depth // 2, 90 + depth % 2]) + VISION[10:]
            dv = sink(wire).cta.dolby_vision_vsdb
            assert dv.profile.interface == interface and dv.profile.rgb_444_depth == bits
            assert bool(dv.issues) == (depth == 3)
    rejected("exactly", set_dolby_vision, base, target_min_pq=1)
    rejected("exactly", set_dolby_vision, base, target_max_pq=4095)


def check_vision_sizes():
    # Subtract the extended tag and the three identifier bytes from the 31-byte limit.
    for version, supported in ((0, (17,)), (1, (7, 10)), (2, range(7, 28)), (3, ())):
        for size in range(1, 28):
            raw = bytes([228 + size]) + hx("01 46d000") + bytes([32 * version]) + bytes(size - 1)
            if version == 0 and size == 21:
                raw = raw[:-4] + hx("a5 5a 12 34")
            doc = sink(raw)
            dv = doc.cta.dolby_vision_vsdb
            assert dv.version == version and dv.raw_payload == raw[2:]
            if size in supported:
                assert dv.profile and dv.profile.version == version
                dim = bytearray(raw)
                dim[5 if version == 0 else 6] |= 1 if version == 1 else 4
                assert set_dolby_vision(doc, global_dimming=True).raw == document(dim)
            else:
                assert dv.issues and dv.profile is None
                rejected("Unsupported", set_dolby_vision, doc, global_dimming=True)
                validate_candidate(doc.raw, doc.raw)


def check_vendor_readers():
    # Control 6Dh occurs both directly and through the Pioneer in the U7N report.
    for code, version, full, peak in ((0x6D, 1, 3, 6), (0x05, 1, 1, 0), (0x01, 1, 0, 0)):
        record = HDR[:-1] + bytes([code])
        fields = inspect_document(sink(record))["extensions"][0]["records"][0]
        assert fields["summary"] == (f"HDR10+ · Control byte 0x{code:02X} · Application version {version}"
                                     f" · Full-frame index {full} · Peak index {peak}")
    short = hx("eb 01 46d000 20 00 00 03 00 00 04")
    long = hx("ee 01 46d000 20 00 00 01 00 00 00 00 00 00")
    for wire, note in ((short, "latency selector 3 and red y"), (long, "skips the latency byte")):
        doc = sink(wire)
        view = inspect_document(doc)["extensions"][0]
        summary = view["records"][0]["summary"]
        assert note in summary
        assert view["decoded"]["dolby_vision_vsdb"]["profile"]["reader_note"] == summary
        assert dict(format_all_fields(doc))["Dolby Vision Reader Note"] == summary
        validate_candidate(doc.raw, doc.raw)
    # Clearing the second selector bit could enable low latency on one reader.
    other = short[:8] + hx("01") + short[9:]
    latency_only = cta_record_summary(7, short[1:-1] + hx("00"))
    coordinate_only = cta_record_summary(7, other[1:])
    assert "latency selector 3" in latency_only and "red y" not in latency_only
    assert "red y" in coordinate_only and "latency selector" not in coordinate_only
    rejected("Dolby Vision", validate_candidate, document(short), document(other))
    # Removing or replacing a later duplicate can change the effective
    # compact-v1 selector without introducing any new bits in the first.
    duplicates = document(other, short)
    validate_candidate(duplicates, duplicates)
    validate_candidate(duplicates, document())
    for rows in ((other,), (other, other)):
        candidate = document(*rows)
        validate_export(duplicates, candidate)
        rejected("Dolby Vision low latency", validate_candidate, duplicates, candidate)
        validate_candidate(document(other, short, embedded=True), document(*rows, embedded=True))
    # The physical reader skips offset 127 and uses the base count.
    padded = document(other, bytes(111))
    visible = document(other, bytes(110))
    assert padded[130] == 127 and visible[130] == 126
    hidden = document(hx("e2 78 02")) + document(other)[128:]
    counted = checksum(hidden[:126] + bytes([2])) + document()[128:] + document(other)[128:]
    for before, after in ((padded, visible), (hidden, counted)):
        validate_export(before, after)
        rejected("Dolby Vision low latency", validate_candidate, before, after)
        validate_candidate(after, before)
    # Older CEA revisions have no standard data block collection. Preserve
    # unknown pre-DTD bytes, even where a physical receiver walks that area.
    base = document()[:128]
    for revision in (1, 2):
        prefix = bytes([2, revision, 16, 64])
        old = base + checksum(prefix + short)
        new = base + checksum(prefix + other)
        assert not parse_edid(old).cta.records
        validate_candidate(old, old)
        validate_export(old, new)
        rejected("legacy CTA", validate_candidate, old, new)
        empty = base + checksum(prefix)
        validate_candidate(old, empty)
        rejected("legacy CTA", validate_candidate, empty, new)
        if revision == 1:
            # A second block takes the receiver out of its single-v1 path.
            exposed = checksum(base[:126] + bytes([2])) + old[128:] + document(flags=0)[128:]
            validate_export(old, exposed)
            rejected("legacy CTA", validate_candidate, old, exposed)
            # Returning to the single-v1 path selects the receiver defaults.
            rejected("legacy CTA", validate_candidate, exposed, old)
    # The last four bytes of a physical record can also be timing bytes.
    # Removing only the first timing changes the two-bit selector from 2
    # to 1. Removing only the later timing leaves the record untouched.
    prefix = hx("02 02 0c 40 eb 01 46 d0 00 20 00 00")
    first_dtd = base[54:72]
    next_dtd = hx("01 1d 00 72 51 d0 1e 20 6e 28 55 00 28 96 21 00 00 1e")
    both = base + checksum(prefix + first_dtd + next_dtd)
    shifted = base + checksum(prefix + next_dtd)
    assert both[140] & 3 == 2 and shifted[140] & 3 == 1
    validate_candidate(both, both)
    validate_candidate(both, base + checksum(prefix + first_dtd))
    validate_export(both, shifted)
    rejected("legacy CTA", validate_candidate, both, shifted)
    # Keeping the same legacy bytes does not prove they remain hidden.
    # A later physical profile can overwrite them, or be overwritten by them.
    base2 = checksum(document()[:126] + bytes([2]))
    legacy_one = checksum(hx("02 02 10 40") + other)
    legacy_three = checksum(hx("02 02 10 40") + short)
    empty_cta = document()[128:]
    first = document(other)[128:]
    last = document(short)[128:]
    for left, right, after, reason in (
        (legacy_one, last, legacy_one + empty_cta, "legacy CTA"),
        (first, legacy_three, first + empty_cta, "Dolby Vision low latency"),
        (legacy_one, legacy_three, legacy_one + empty_cta, "legacy CTA"),
    ):
        original, edited = base2 + left + right, base2 + after
        validate_candidate(original, original)
        validate_export(original, edited)
        rejected(reason, validate_candidate, original, edited)
        validate_candidate(original, base2 + empty_cta + empty_cta)
    validate_candidate(base2 + legacy_one + legacy_three, base2 + empty_cta + legacy_three)
    rejected("change to legacy CTA data", validate_candidate,
             base2 + legacy_one + legacy_three, base2 + empty_cta + legacy_one)
    clear = sink(short[:8] + hx("01 00 00 00"))
    profile = inspect_document(clear)["extensions"][0]["decoded"]["dolby_vision_vsdb"]["profile"]
    assert "reader_note" not in profile and "Dolby Vision Reader Note" not in dict(format_all_fields(clear))


def check_vivid():
    # GQ65S95F record reconstructed from the 10 bytes after the OUI,
    # the 108 unused bytes and the reported checksum. This is not a full EDID.
    short = hx("ee 01 03 75 04 01 10 00 00 00 00 00 00 40 00")
    assert checksum(hx("02 03 13 f0") + short)[127] == 0x3C
    prefix = hx("fb 01 03 75 04 01 10")
    # 1000.0001 and 0.0258, little-endian. Both mode bits independently exercised.
    levels = hx("81 96 98 00 02 01")
    for flags in (0, 0x40, 0x80, 0xC0):
        wire = prefix + levels + bytes([flags]) + bytes(14)
        for nested in (True, False):
            before = document(wire, VIDEO, embedded=nested)
            doc = parse_edid(before)
            records = inspect_document(doc)["extensions"][0]["records"]
            item = records[0]["children"][0] if nested else records[0]
            assert item["name"] == "UWA video" and hx(item["wire"]) == wire
            note = item["summary"]
            assert "Start code 1 · Version 1" in note
            assert f"Monitor adaptation {bool(flags & 128)}" in note
            assert f"Receiver adaptation {bool(flags & 64)}" in note
            assert "minimum 0.0258, maximum 1000.0001 cd/m²" in note
            assert ("without monitor" in note) == (flags < 128)
            assert "reserved" not in note
            validate_candidate(before, before)
            changed = wire[:-1] + hx("01")
            after = edit_record(doc, 1, "replace", position=0, wire=changed,
                                collection_index=0 if nested else None).raw
            assert after == document(changed, VIDEO, embedded=nested)
            validate_export(before, after)
            rejected("vendor-specific", validate_candidate, before, after)
    # Both unsigned fields use the high byte. Exercise each reserved location.
    wide = prefix + hx("81 96 98 80 02 81 80") + bytes(14)
    assert "minimum 3.3026, maximum 215748.3649 cd/m²" in cta_record_summary(7, wide[1:])
    for pos in (6, 13, *range(14, 28)):
        dirty = bytearray(wire)
        dirty[pos] |= 1
        assert "Nonzero reserved" in cta_record_summary(7, bytes(dirty[1:]))
    short_note = cta_record_summary(7, short[1:])
    assert "Short record" in short_note
    assert "Receiver adaptation True" in short_note and "Monitor adaptation False" in short_note
    assert "Short record" not in cta_record_summary(7, wire[1:])
    opaque = short[:-1] + hx("ff")
    assert cta_record_summary(7, opaque[1:]) == short_note
    assert hx(inspect_document(sink(opaque))["extensions"][0]["records"][0]["wire"]) == opaque
    for pos, code in ((5, 2), (6, 0x20)):
        unknown = wire[:pos] + bytes([code]) + wire[pos + 1:]
        item = inspect_document(sink(unknown))["extensions"][0]["records"][0]
        assert hx(item["wire"]) == unknown and "Unrecognized profile" in item["summary"]
        assert "adaptation" not in item["summary"] and "D65" not in item["summary"]
    assert "Minimum above maximum" in cta_record_summary(7, prefix[1:] + bytes(4) + hx("01 00 80") + bytes(14))
    for size in range(4, 32):
        if size in (14, 27):
            continue
        raw = short[1:].ljust(31, b"\0")[:size]
        assert "Unrecognized length" in cta_record_summary(7, raw)
    assert cta_record_summary(7, hx("11 03 75 04") + bytes(10)) is None
    assert cta_record_summary(3, short[2:]) is None
    assert cta_record_summary(7, hx("01 04 75 03") + bytes(10)) is None


def check_hdr10():
    # Construct the three fields separately, including values only preserved
    # as numeric indices by the more permissive decoder.
    src = sink(hx("e7 01 8b8490 6d aa bb"))
    for version in range(4):
        for full in range(4):
            for peak in range(16):
                wire = hx("e7 01 8b8490") + bytes([version + 4 * full + 16 * peak]) + hx("aa bb")
                obj = sink(wire).cta.records[0].decoded
                assert (obj.application_version, obj.full_frame_peak_luminance_index, obj.peak_luminance_index,
                        obj.extra) == (version, full, peak, hx("aa bb"))
                assert set_hdr10_plus(src, version, full_frame_peak_luminance_index=full,
                                      peak_luminance_index=peak).raw == document(wire)
    # Synthetic version 1 with peak 7 and full-frame 1 from the libdisplay-info conversion functions.
    # Samsung LS49AG95 and QCQ95S keep the same application version at two different peak indices.
    for code, version, full, peak in ((0x75, 1, 1, 7), (0x01, 1, 0, 0), (0x81, 1, 0, 8), (0x76, 2, 1, 7)):
        fields = dict(format_all_fields(sink(HDR[:-1] + bytes([code]))))
        assert fields["HDR10+ (CTA record 0)"] == (
            f"Application version {version}, full-frame peak index {full}, peak index {peak}"
        )
    rejected("requires", validate_draft, document(hx("e4 01 8b8490")))
    rejected("application_version", set_hdr10_plus, src, 4)
    rejected("peak_luminance_index", set_hdr10_plus, src, 1, peak_luminance_index=16)
    rejected("full_frame_peak", set_hdr10_plus, src, 1, full_frame_peak_luminance_index=4)


def check_audio():
    names = ("center_zone", "surround_zone", "height_zone", "headphone_only", "mat_pcm_48_only")
    src = sink(hx("e7 11 46d000 08 a0 5a"))
    for flags in range(32):
        wanted = {name: bool(flags & (1 << shift)) for shift, name in enumerate(names)}
        wire = hx("e7 11 46d000") + bytes([8 + 16 * (flags % 16), 160 + flags // 16, 90])
        decoder = sink(wire).cta.records[0].decoded
        assert decoder.version == 1 and decoder.extra == b"\x5a"
        assert all(getattr(decoder, name) is value for name, value in wanted.items())
        assert set_dolby_audio(src, **wanted).raw == document(wire)
    all_set = hx("e8 11 46d000 f8 ff 5a a5")
    bits = ((5, 16), (5, 32), (5, 64), (5, 128), (6, 1))
    for name, (index, mask) in zip(names, bits, strict=True):
        wire = bytearray(all_set)
        wire[index] ^= mask
        assert set_dolby_audio(sink(all_set), **{name: False}).raw == document(wire)
    for code in range(1, 8):
        doc = sink(hx("e7 11 46d000") + bytes([0x88 | code, 0xFE, 0x5A]))
        audio = doc.cta.records[0].decoded
        assert audio.version == code + 1 and audio.extra == b"\x5a"
        assert f"Version {code + 1}," in dict(format_all_fields(doc))["Dolby Audio (CTA record 0)"]
        rejected("version 1", set_dolby_audio, doc, center_zone=True)
    rejected("requires", validate_draft, document(hx("e5 11 46d000 70")))
    mute = parse_edid(document(flags=0))
    assert set_dolby_audio(mute, center_zone=True).raw == document(hx("e6 11 46d000 10 00"))


def check_mixed():
    for copies in (1, 2):
        items = (HDR, AUDIO, VISION, AMD) * copies
        fields = dict(format_all_fields(sink(*items)))
        for start in range(0, len(items), 4):
            assert "peak index 3, peak index 6" in fields[f"HDR10+ (CTA record {start})"]
            assert "MAT PCM 48 kHz only" in fields[f"Dolby Audio (CTA record {start + 1})"]
    original = (HDR, AUDIO, VISION, AMD, hx("e5 01 8b8490 61"))
    for embedded in (False, True):
        src = parse_edid(document(*original, embedded=embedded))
        if embedded:
            src = src.with_cta_collection(1, 0)
        rejected("Ambiguous", set_hdr10_plus, src, 1)
        edited = set_hdr10_plus(src, 1, peak_luminance_index=7, record_index=4)
        assert edited.raw == document(*original[:-1], hx("e5 01 8b8490 71"), embedded=embedded)
        edit = set_dolby_audio(edited, center_zone=False, record_index=1)
        expected = (HDR, hx("e6 11 46d000 60 01"), VISION, AMD, hx("e5 01 8b8490 71"))
        assert edit.raw == document(*expected, embedded=embedded)


def check_opaque_counts():
    """Count each exact payload, including unchanged repeats in the source."""
    def compare(one, two, different, reason):
        validate_candidate(two, two)
        validate_candidate(two, one)
        for original in (one, different):
            if reason == "vendor-specific":
                rejected("Duplicate CTA vendor-specific", validate_export, original, two)
            else:
                validate_export(original, two)
            rejected(reason, validate_candidate, original, two)

    for header in ("64", "e5 01", "e5 11"):
        a, b = hx(header + " 563412 ab"), hx(header + " 563412 cd")
        for embedded in (False, True):
            single, distinct = document(a, embedded=embedded), document(a, b, embedded=embedded)
            validate_export(single, distinct)
            compare(single, document(a, a, embedded=embedded), distinct, "vendor-specific")
            # A private format can concatenate parts. Activation must not silently
            # replace AB CD with CD AB, even though the byte counts agree.
            reversed_parts = document(b, a, embedded=embedded)
            validate_export(distinct, reversed_parts)
            rejected("vendor-specific", validate_candidate, distinct, reversed_parts)
            validate_candidate(distinct, document(b, embedded=embedded))
            other = hx(header + " 563411 ef")
            validate_candidate(document(a, other, b, embedded=embedded), document(other, a, b, embedded=embedded))
            # Equal identifiers in different CTA vendor classes are independent.
            unrelated = hx(("e5 11" if header == "64" else "64") + " 563412 ef")
            validate_candidate(document(a, unrelated, b, embedded=embedded),
                               document(unrelated, a, b, embedded=embedded))
        # A change may cross a collection boundary in either direction.
        for nested_first in (False, True):
            def mixed(left, right, *, first_nested=nested_first):
                base = checksum(document()[:126] + bytes([2]))
                first = document(left, embedded=first_nested)[128:]
                second = document(right, embedded=not first_nested)[128:]
                return base + first + second

            validate_candidate(mixed(a, b), mixed(a, b))
            validate_export(mixed(a, b), mixed(b, a))
            rejected("vendor-specific", validate_candidate, mixed(a, b), mixed(b, a))
    # An unknown version or an overlength AMD declaration also carries
    # opaque bytes even when the parser recognizes its common prefix.
    body = hx("01 28 90 42 c4 10 20 30 40 68 01")
    oversized = hx("76 1a0000 03") + body + bytes(7)
    future = hx("6f 1a0000 04") + body
    second = oversized[:-1] + bytes([1])
    assert len(oversized) == 23 and len(future) == 16
    for first in (oversized, future):
        for nested in (False, True):
            original = document(first, second, embedded=nested)
            swapped = document(second, first, embedded=nested)
            validate_candidate(original, original)
            validate_export(original, swapped)
            rejected("vendor-specific", validate_candidate, original, swapped)
    a, b = hx("7e 00 04 123456 ab"), hx("7e 00 04 123456 cd")
    base = document()[:128]
    compare(base + displayid(a), base + displayid(a + a), base + displayid(a + b), "DisplayID record")


def check_non_desktop():
    """Linux DRM uses the combined designation before driver quirks."""
    def usage(version, flags):
        return hx("75 5c12ca") + bytes([version, flags]) + bytes(range(16))

    for embedded in (False, True):
        ordinary = document(VIDEO, embedded=embedded)
        desktop = document(VIDEO, usage(3, 0x44), embedded=embedded)
        validate_candidate(desktop, ordinary)
        for version, flags in ((1, 7), (2, 8), (3, 4), (3, 0x24)):
            special = document(VIDEO, usage(version, flags), embedded=embedded)
            validate_export(special, ordinary)
            rejected("non-desktop", validate_candidate, special, ordinary)
            rejected("non-desktop", validate_candidate, ordinary, special)

    base = document()[:128]
    # Linux can iterate a zero-filled record header, but an empty section has none.
    validate_candidate(base + displayid(b""), base + displayid(b"", use=7))
    ordinary = base + displayid(bytes(121))
    for use in (7, 8):
        special = base + displayid(bytes(121), use=use)
        validate_export(ordinary, special)
        rejected("non-desktop", validate_candidate, ordinary, special)
        rejected("non-desktop", validate_candidate, special, ordinary)
    validate_candidate(base + displayid(bytes(121), version=0x21),
                       base + displayid(bytes(121), version=0x21, use=7))


def check_activation():
    src = document(HDR, AUDIO, VISION, AMD)
    validate_candidate(src, src)
    validate_candidate(src, document())
    for altered in ((HDR[:-1] + b"\x7d", AUDIO), (HDR, AUDIO[:-1] + b"\x00")):
        edited = document(*altered, VISION, AMD)
        validate_export(src, edited)
        rejected("vendor-specific", validate_candidate, src, edited)
    # Each record can be removed. Editing it offline does not establish device support.
    for embedded in (False, True):
        for wire in (HDR, AUDIO, hx("64 563412 a5"), hx("e5 01 563412 a5"), hx("e5 11 563412 a5")):
            original = document(VIDEO, wire, embedded=embedded)
            changed = document(VIDEO, wire[:-1] + bytes([wire[-1] ^ 0x10]), embedded=embedded)
            validate_candidate(original, original)
            validate_candidate(original, document(VIDEO, embedded=embedded))
            validate_export(original, changed)
            rejected("vendor-specific", validate_candidate, original, changed)
    for pos, mask in ((5, 1), (5, 2), (6, 4), (7, 1), (7, 2)):
        reduced = VISION[:pos] + bytes([VISION[pos] & ~mask]) + VISION[pos + 1:]
        validate_candidate(document(VISION), document(reduced))
        rejected("Dolby Vision", validate_candidate, document(reduced), document(VISION))
    for interface in (1, 3):
        prefix = VISION[:7] + bytes([0x80 | interface])
        off, ten, twelve = (document(prefix + hx(pair) + VISION[10:]) for pair in ("485a", "485b", "495a"))
        for original, other in ((ten, twelve), (twelve, ten)):
            validate_candidate(original, off)
            validate_export(original, other)
            rejected("Dolby Vision", validate_candidate, original, other)
    shorter = set_dolby_vision(sink(VISION), target_min_pq=80, target_max_pq=2835)
    validate_candidate(document(VISION), shorter.raw)
    rejected("Dolby Vision", validate_candidate, shorter.raw, document(VISION))
    tail = document(hx("ec") + VISION[1:] + b"\x01")
    rejected("Dolby Vision", validate_candidate, document(VISION), tail)
    replaced = document(hx("ec") + VISION[1:] + b"\x02")
    rejected("Dolby Vision", validate_candidate, tail, replaced)

    # One profile supplies low latency and the other standard mode.
    # No single original supplies both, even in a later repeated declaration.
    def modes(bits):
        return VISION[:7] + bytes([0x80 | bits]) + VISION[8:]

    source = document(modes(1), modes(2))
    validate_candidate(source, source)
    validate_candidate(source, document(modes(1)))
    for combined in (document(modes(2)), document(modes(1), modes(3))):
        validate_export(source, combined)
        rejected("Dolby Vision", validate_candidate, source, combined)


if __name__ == "__main__":
    if len(sys.argv) != 2 or not __debug__:
        raise SystemExit("Use python3 -I -B check.py SOURCE_DIR without optimization")
    source = Path(sys.argv[1]).resolve()
    if not (source / "edid_wizard" / "parser" / "cta.py").is_file():
        raise SystemExit("SOURCE_DIR must contain edid_wizard")
    sys.path.insert(0, str(source))

    from edid_wizard.editor import inspect_document
    from edid_wizard.format import cta_record_summary, format_all_fields
    from edid_wizard.layout import encode_cta
    from edid_wizard.modifier.blocks import edit_record
    from edid_wizard.modifier.cta import set_dolby_audio, set_hdr10_plus
    from edid_wizard.modifier.goals import set_vrr_goal
    from edid_wizard.modifier.hdmi import set_dolby_vision, set_freesync_range
    from edid_wizard.parser import parse_edid
    from edid_wizard.validation import link_limits, validate_candidate, validate_draft, validate_export

    check_identifiers()
    check_cids()
    check_microsoft()
    check_framing()
    check_amd()
    check_amd_lengths()
    check_amd_vcp()
    check_vision()
    check_vision_v2()
    check_vision_sizes()
    check_vendor_readers()
    check_vivid()
    check_hdr10()
    check_audio()
    check_mixed()
    check_opaque_counts()
    check_non_desktop()
    check_activation()
    print("CTA vendor blocks passed. 12 identifier examples, 10 AMD vectors, 7 Vision profiles, "
          "256 HDR10+ bytes and 32 Dolby Audio flag combinations, including framing and delivery checks.")
