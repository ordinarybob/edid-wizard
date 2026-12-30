"""Lossless inspection and hardware limits for CTA vendor declarations."""

import pytest

from edid_wizard.editor import inspect_document, review_document
from edid_wizard.format import format_all_fields
from edid_wizard.layout import checksum_block, encode_displayid, pack_displayid
from edid_wizard.modifier.goals import set_vrr_goal
from edid_wizard.modifier.hdmi import set_dolby_vision, set_freesync_range
from edid_wizard.parser import parse_edid
from edid_wizard.validation import link_limits, validate_candidate, validate_draft, validate_export


def _sink(lg, wire, *, embedded=False):
    base = bytearray(lg.base.raw)
    base[126] = 1
    payload = bytes.fromhex(wire)
    if embedded:
        extension = pack_displayid(b"\x70\x20\0\x02" + bytes(124), [encode_displayid(0x81, 0, payload)])
    else:
        cta = bytes([2, 3, len(payload) + 4, 64]) + payload
        extension = checksum_block(cta.ljust(128, b"\0"))
    return parse_edid(checksum_block(base) + extension)


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("wire", ["e1 11", "e2 11 46", "e3 11 46 d0", "e3 01 46 d0"])
def test_incomplete_identifier_cannot_borrow_from_following_record(lg_g4, embedded, wire):
    malformed = _sink(lg_g4, wire + " 41 10", embedded=embedded)
    rows = malformed.displayid.nested_cta_records if embedded else malformed.cta.records
    assert "three-byte IEEE" in rows[0].error
    assert rows[1].decoded[0].vic == 16
    with pytest.raises(ValueError, match="Truncated extended CTA"):
        validate_draft(malformed.raw)
    good = _sink(lg_g4, "e4 11 56 34 12 41 10", embedded=embedded)
    validate_draft(good.raw)
    for verify in validate_export, validate_candidate:
        with pytest.raises(ValueError, match="Truncated extended CTA"):
            verify(good.raw, malformed.raw)


_AMD = "6f 1a0000 03 41 28 90 42 c0 11 22 33 44 68 f1"


def test_freesync_requires_the_complete_amd_identifier_for_inspection_and_editing(lg_g4):
    foreign = _AMD.replace("1a0000", "1a0001")
    only = _sink(lg_g4, foreign)
    assert only.cta.amd_vsdb is None and link_limits(only).amd_max == 0
    mixed = _sink(lg_g4, foreign + " " + _AMD)
    assert mixed.cta.other_vsdbs == [bytes.fromhex(foreign)[1:]]
    assert link_limits(mixed).amd_max == 360
    with pytest.raises(ValueError, match="record_index"):
        set_freesync_range(mixed, 48, 120, record_index=0)
    narrowed = set_freesync_range(mixed, 48, 120)
    assert narrowed.cta.records[0].payload == bytes.fromhex(foreign)[1:]
    assert link_limits(narrowed).amd_max == 120


def test_narrowing_freesync_preserves_lower_legacy_limit(lg_g4):
    src = _sink(lg_g4, _AMD)
    narrow = set_freesync_range(src, 48, 300)
    assert narrow.cta.amd_vsdb.raw_payload == bytes.fromhex("1a0000 03 41 30 90 42 c0 11 22 33 44 2c f1")
    validate_candidate(src.raw, narrow.raw)
    low = set_freesync_range(src, 48, 120)
    assert low.cta.amd_vsdb.legacy_max_refresh_rate_hz == 120
    validate_candidate(src.raw, low.raw)
    validate_candidate(src.raw, set_freesync_range(src, 40, 360, enabled=False).raw)
    with pytest.raises(ValueError, match="legacy fallback"):
        set_freesync_range(src, 150, 300)
    inherited = _sink(lg_g4, _AMD.replace("90", "27"))
    assert set_freesync_range(inherited, 40, 360).raw == inherited.raw


@pytest.mark.parametrize("original,replacement", [
    ("90", "ff"), ("90", "27"), ("42", "00"), ("c0", "80"), ("11", "22"), ("f1", "f5"),
])
def test_activation_checks_amd_metadata_and_fallback(lg_g4, original, replacement):
    src = _sink(lg_g4, _AMD)
    edited = _sink(lg_g4, _AMD.replace(original, replacement))
    with pytest.raises(ValueError, match="AMD display features"):
        validate_candidate(src.raw, edited.raw)


@pytest.mark.parametrize("previous,expanded", [
    ("40 08 10 00 00 00 00", "40 08 11 00 00 00 00"),  # low-latency HDMI
    ("40 08 10 00 00 00 00", "40 08 12 00 00 00 00"),  # standard
    ("40 08 10 00 00 00 00", "42 08 10 00 00 00 00"),  # backlight control
    ("40 08 10 00 00 00 00", "40 0c 10 00 00 00 00"),  # global dimming
    ("40 08 10 00 00 00 00", "40 00 18 00 00 00 00"),  # larger PQ interval
    ("40 08 11 00 00 00 00", "40 08 11 01 00 00 00"),  # add 12-bit 4:4:4
    ("20 0a 10 00 00 00 00", "22 0a 10 00 00 00 00"),  # 2160p60
    ("20 0a 10 00 00 00 00", "20 0a 10 01 00 00 00"),  # low latency
])
def test_vision_flags_depth_and_pq_are_compared_within_one_profile(lg_g4, previous, expanded):
    src = _sink(lg_g4, "eb 01 46d000 " + previous)
    extra = _sink(lg_g4, "eb 01 46d000 " + expanded)
    with pytest.raises(ValueError, match="Dolby Vision"):
        validate_candidate(src.raw, extra.raw)
    validate_candidate(extra.raw, src.raw)


@pytest.mark.parametrize("carrier", ["cta", "embedded", "mixed"])
@pytest.mark.parametrize("narrow,wide", [
    ("40 08 10 00 00 00 00", "40 08 11 00 00 00 00"),
    ("4b 1e 81 48 5a ac 6b", "4b 1e 81 48 5b ac 6b"),
    ("20 0a 10 00 00 00 00", "22 0a 10 00 00 00 00"),
])
def test_ignored_vision_duplicate_cannot_authorize_an_expanded_first_profile(lg_g4, carrier, narrow, wide):
    from tests.test_video_references import _cta, _doc, _nested

    def document(*profiles):
        records = ["eb 01 46d000 " + profile for profile in profiles]
        if carrier == "mixed":
            return _doc(lg_g4, _cta(records[0]), _nested(" ".join(records[1:]))).raw
        return _sink(lg_g4, " ".join(records), embedded=carrier == "embedded").raw

    original = document(narrow, wide)
    validate_candidate(original, original)
    validate_candidate(original, document(narrow))
    validate_candidate(document(wide, narrow), document(narrow))
    for changed in (document(wide), document(wide, narrow)):
        validate_export(original, changed)
        with pytest.raises(ValueError, match="Dolby Vision"):
            validate_candidate(original, changed)


def test_each_known_vision_version_has_its_own_effective_profile(lg_g4):
    older = "eb 01 46d000 20 0a 10 00 00 00 00"
    opaque = "e5 01 46d000 40"
    narrow = "eb 01 46d000 40 08 10 00 00 00 00"
    wide = "eb 01 46d000 40 08 11 00 00 00 00"

    def document(*records):
        return _sink(lg_g4, " ".join(records)).raw

    original = document(older, opaque, narrow, wide)
    validate_candidate(original, original)
    validate_candidate(original, document(narrow, older))
    validate_candidate(original, document(opaque, narrow))
    with pytest.raises(ValueError, match="Dolby Vision"):
        validate_candidate(original, document(older, opaque, wide))


@pytest.mark.parametrize("carrier", ["cta", "embedded", "mixed"])
@pytest.mark.parametrize("first,later,other_version", [
    ("e6 11 46d000 00 00", "e6 11 46d000 10 00", "e6 11 46d000 01 00"),
    ("e5 01 8b8490 01", "e5 01 8b8490 6d", "e5 01 8b8490 02"),
])
def test_first_vendor_profile_is_pinned_per_service_and_version(lg_g4, carrier, first, later, other_version):
    from tests.test_video_references import _cta, _doc, _nested

    def document(*records):
        if carrier == "mixed":
            return _doc(lg_g4, _cta(records[0]), _nested("41 10 " + " ".join(records[1:]))).raw
        return _sink(lg_g4, " ".join(records), embedded=carrier == "embedded").raw

    original = document(other_version, first, later)
    validate_candidate(original, original)
    validate_candidate(original, document(other_version, first))
    validate_candidate(original, document(first))
    validate_candidate(original, document(other_version))
    # Keeping the first payload of each version does not authorize reversing
    # the private parts of one service, even across CTA collections.
    swapped = document(first, other_version)
    for changed in (swapped, document(other_version, later), document(other_version, later, first)):
        validate_export(original, changed)
        with pytest.raises(ValueError, match="vendor-specific"):
            validate_candidate(original, changed)
    review = review_document(original, swapped)
    assert review["can_draft"] and review["valid_export"] and not review["can_activate"]
    assert "vendor-specific" in review["activation_errors"][0]


@pytest.mark.parametrize("embedded", [False, True])
def test_vendor_order_is_independent_for_video_and_audio_with_the_same_identifier(lg_g4, embedded):
    video, audio = "e5 01 8b8490 01", "e5 11 8b8490 01"
    original = _sink(lg_g4, f"{video} {audio}", embedded=embedded).raw
    swapped = _sink(lg_g4, f"{audio} {video}", embedded=embedded).raw
    validate_export(original, swapped)
    validate_candidate(original, swapped)


@pytest.mark.parametrize("interface", ["81", "83"])
@pytest.mark.parametrize("embedded", [False, True])
def test_vision_444_depth_is_a_single_selected_mode(lg_g4, interface, embedded):
    def profile(pair):
        return _sink(lg_g4, f"eb 01 46d000 4b 1e {interface} {pair} ac 6b", embedded=embedded).raw

    off, ten, twelve = (profile(pair) for pair in ("48 5a", "48 5b", "49 5a"))
    for original, other in ((ten, twelve), (twelve, ten)):
        validate_candidate(original, original)
        validate_candidate(original, off)
        validate_export(original, other)
        with pytest.raises(ValueError, match="Dolby Vision"):
            validate_candidate(original, other)


def test_vision_preserves_opaque_data_and_accepts_reductions(lg_g4):
    src = _sink(lg_g4, "ec 01 46d000 43 04 23 00 00 00 00 aa")
    narrow = set_dolby_vision(src, global_dimming=False, yuv422_12bit=False, target_min_pq=20, target_max_pq=2120)
    validate_candidate(src.raw, narrow.raw)
    validate_candidate(src.raw, _sink(lg_g4, "").raw)
    for wire in ("ec 01 46d000 43 04 23 00 00 00 00 bb", "eb 01 46d000 43 04 23 00 00 00 00"):
        with pytest.raises(ValueError, match="Dolby Vision"):
            validate_candidate(src.raw, _sink(lg_g4, wire).raw)


def test_raw_vision_inverted_pq_can_be_repaired_but_not_newly_delivered(lg_g4):
    prefix = "f5 01 46d000 07 00 00 00 00 00 00 00 00 00 00 00 00 1a "
    good = _sink(lg_g4, prefix + "01 f0 42")
    inverted = _sink(lg_g4, prefix + "f0 01 42")
    validate_export(inverted.raw, good.raw)
    validate_export(inverted.raw, inverted.raw)
    with pytest.raises(ValueError, match="minimum PQ"):
        validate_export(good.raw, inverted.raw)


def test_amd_oversized_blocks_are_preserved_but_do_not_establish_linux_support(lg_g4):
    wire = "76" + _AMD[2:] + " 11 22 33 44 55 00 77"
    src = _sink(lg_g4, wire)
    amd = src.cta.amd_vsdb
    assert amd.raw_payload == bytes.fromhex(wire)[1:]
    assert amd.freesync_supported and "Linux DRM ignores" in amd.issues[0]
    assert link_limits(src).amd_max == 0
    validate_candidate(src.raw, src.raw)
    validate_candidate(src.raw, _sink(lg_g4, "").raw)
    offline = set_freesync_range(src, 48, 120)
    assert offline.cta.amd_vsdb.raw_payload[-7:] == amd.raw_payload[-7:]
    validate_export(src.raw, offline.raw)
    with pytest.raises(ValueError, match="AMD display"):
        validate_candidate(src.raw, offline.raw)
    with pytest.raises(ValueError, match="ignored by Linux"):
        set_vrr_goal(src, 48, 120)


@pytest.mark.parametrize("copies", [1, 2])
def test_single_and_repeated_summaries_keep_each_vendor_record(lg_g4, copies):
    src = _sink(lg_g4, "e6 01 8b8490 6d 5a e7 11 46d000 f0 01 4d " * copies)
    fields = dict(format_all_fields(src))
    for n in range(copies):
        hdr = fields[f"HDR10+ (CTA record {2 * n})"]
        audio = fields[f"Dolby Audio (CTA record {2 * n + 1})"]
        assert "version 1, full-frame peak index 3, peak index 6, extra 5A" in hdr
        assert "center, surround, height, headphones only, MAT PCM 48 kHz only, extra 4D" in audio


def test_cid_and_oui_records_have_names_but_keep_their_payload(lg_g4):
    wire = "75 5c12ca 03 44 00 11 22 33 44 55 66 77 88 99 aa bb cc dd ee ff 65 fbbb1a 01 02 e5 01 fa1000 33"
    doc = _sink(lg_g4, wire)
    rows = inspect_document(doc)["extensions"][0]["records"]
    assert [r["name"] for r in rows] == ["Microsoft capabilities", "UHD Alliance capabilities", "Apple video"]
    assert bytes.fromhex("".join(r["wire"] for r in rows)) == bytes.fromhex(wire)
    assert all(row.decoded is None for row in doc.cta.records)


@pytest.mark.parametrize("embedded", [False, True])
def test_inspection_explains_display_usage_and_independent_sl_hdr_modes(lg_g4, embedded):
    identifier = "00112233445566778899aabbccddeeff"
    for flags, parts in [("11", "SL-HDR1"), ("21", "SL-HDR2"), ("41", "SL-HDR3"), ("71", "SL-HDR1, SL-HDR2, SL-HDR3")]:
        wire = f"75 5c12ca 03 44 {identifier} e5 07 03 02 00 {flags}"
        doc = _sink(lg_g4, wire, embedded=embedded)
        rows = inspect_document(doc)["extensions"][0]["records"]
        if embedded:
            rows = next(row["children"] for row in rows if row["tag"] == 0x81)
        usage, modes = (row["summary"] for row in rows)
        assert usage == "Microsoft v3 · Desktop productivity (0x04) · Desktop · Requests Windows compositor only"
        assert identifier not in usage and modes == f"SL-HDR version 1 · {parts}"
        assert not any("Microsoft display usage is read-only" in warning for warning in doc.parse_warnings)
        assert not any("Unrecognized VSDB" in warning for warning in doc.parse_warnings)
        fields = dict(format_all_fields(doc))
        assert usage in fields.values() and modes in fields.values()
        assert bytes.fromhex("".join(r["wire"] for r in rows)) == bytes.fromhex(wire)

    # The aggregate HDR view spans records. Individual descriptions must stay separate.
    wire = "e9 07 03 02 00 11 03 04 00 01 e5 07 03 02 00 22"
    mixed = _sink(lg_g4, wire, embedded=embedded)
    rows = inspect_document(mixed)["extensions"][0]["records"]
    if embedded:
        rows = next(row["children"] for row in rows if row["tag"] == 0x81)
    assert [row["summary"] for row in rows] == ["SL-HDR version 1 · SL-HDR1", "SL-HDR version 2 · SL-HDR2"]
    assert bytes.fromhex("".join(row["wire"] for row in rows)) == bytes.fromhex(wire)

    for record in (f"75 5c12ca 04 44 {identifier}", "65 5c12ca 03 44"):
        unknown = _sink(lg_g4, record, embedded=embedded)
        assert any("CA-12-5C" in warning and "Unrecognized VSDB" in warning for warning in unknown.parse_warnings)
        assert not any("Microsoft display usage is read-only" in warning for warning in unknown.parse_warnings)


def test_usage_flags_do_not_grant_capabilities_to_legacy_or_invalid_records():
    from edid_wizard.format import cta_record_summary

    def usage(header):
        return cta_record_summary(3, bytes.fromhex("5c12ca " + header) + bytes(16))

    assert usage("03 30") == "Microsoft v3 · Video wall (0x10) · Outside desktop · Allows other compositors on Windows"
    assert "Unknown use (0x00)" in usage("03 00")
    assert "Dedicated video monitor (0x13)" in usage("03 13")
    assert usage("02 08") == "Microsoft v2 · Augmented reality (0x08)"
    assert usage("01 07") == "Microsoft v1 · Virtual reality (0x07)"
    assert "Unexpected usage flags" in usage("02 67")
    assert "Reserved bit set" in usage("03 80")
    assert usage("00 44") is None and usage("04 44") is None
    assert cta_record_summary(3, bytes.fromhex("5c12ca 03 44")) is None
    assert cta_record_summary(7, bytes.fromhex("07 03 02 00 70")) == "SL-HDR version 0 (legacy, ignore mode bits)"
    assert cta_record_summary(7, bytes.fromhex("07 03 02 00 81")) is None
    assert cta_record_summary(7, bytes.fromhex("07 03 02 00")) is None


@pytest.mark.parametrize(("tag", "header"), [(3, "d8 5d c4"), (7, "79 00 00")])
def test_forum_summary_distinguishes_slice_limits_from_link_rates(tag, header):
    from edid_wizard.format import cta_record_summary

    def summary(rate="60", slices="67", flags="80", version="01"):
        body = f"{header} {version} 78 80 {rate} 00 00 00 {flags} {slices} 00"
        return cta_record_summary(tag, bytes.fromhex(body))

    note = summary()
    assert "16 slices at 400 MHz" in note and "12 at 600 MHz" in note and "FRL" not in note
    assert "12 slices at 900 MHz" in summary(slices="68")
    assert "FRL code 7" in summary(rate="70", slices="66")
    assert "DSC FRL code 8" in summary(rate="90", slices="86")
    assert "96 Gbit/s" in summary(rate="90", slices="86")
    assert "80 Gbit/s" in summary(rate="90", slices="86")
    assert "64 Gbit/s" in summary(rate="70", slices="66")
    assert summary(slices="66") is None and summary(flags="00") is None
    assert summary(version="02") is None and summary(slices="69") is None
    assert cta_record_summary(tag, bytes.fromhex(header + " 01")) is None
    assert cta_record_summary(7 if tag == 3 else 3, bytes.fromhex(header + " 01 78 80 70")) is None


@pytest.mark.parametrize("carrier,header", [
    *((carrier, header) for carrier in ("cta", "embedded", "mixed") for header in ("64", "e5 01", "e5 11")),
    ("displayid", None),
])
def test_opaque_vendor_occurrences_are_counted_per_payload(carrier, header):
    from tests.test_base_extensions import _declaration_source, _mutate
    from tests.test_cta_records import _cta, _nested
    from tests.test_displayid_records import _section

    def document(*values):
        # Use an unrecognized vendor and leave the timing inventory unchanged.
        if carrier == "displayid":
            records = [encode_displayid(0x7E, 0, bytes.fromhex("12 34 56 " + value)) for value in values]
            return _declaration_source(_section(*records))
        rows = [header + " 56 34 12 " + value for value in values]
        flags = 0x40 if header == "e5 11" else 0
        if carrier == "mixed":
            return _declaration_source(_cta(" ".join(rows[:1]), flags), _nested("41 10 " + " ".join(rows[1:])))
        data = "41 10 " + " ".join(rows)
        return _declaration_source(_cta(data, flags) if carrier == "cta" else _nested(data))

    single = document("ab")
    repeated = document("ab", "ab")
    distinct = document("ab", "cd")
    validate_export(single, distinct)
    if carrier != "displayid":
        for changed in (document("cd", "cd"), document("ab", "ab", "ab")):
            with pytest.raises(ValueError, match="Duplicate CTA vendor-specific"):
                validate_export(repeated, changed)
    validate_candidate(repeated, repeated)
    validate_candidate(repeated, _mutate(repeated, 16, b"\x0b"))  # Unrelated manufacture-week edit.
    validate_candidate(repeated, single)
    validate_candidate(single, document())
    validate_draft(repeated)
    for source in (single, distinct):
        # Replacing B with a second A keeps the total count and changes the claim.
        if carrier == "displayid":
            validate_export(source, repeated)
        else:
            with pytest.raises(ValueError, match="Duplicate CTA vendor-specific"):
                validate_export(source, repeated)
        with pytest.raises(ValueError, match="DisplayID record" if carrier == "displayid" else "vendor-specific"):
            validate_candidate(source, repeated)


def test_hdr_vivid_record_summaries_cover_lengths_and_flags():
    from edid_wizard.format import cta_record_summary
    from edid_wizard.parser._cta_aux import OUI_UWA

    prefix = b"\x01" + OUI_UWA
    assert "Unrecognized length (10 payload bytes)" in cta_record_summary(7, prefix + b"\x01\x10" + bytes(4))

    bad_short = prefix + b"\x02\x10" + bytes(8)
    bad_note = cta_record_summary(7, bad_short)
    assert "Short record · Common fields only" in bad_note and "Unrecognized profile · Kept raw" in bad_note

    short_levels = (10000000).to_bytes(4, "little") + (500).to_bytes(2, "little")
    short_ok = prefix + b"\x01\x10" + short_levels + bytes([0x40, 0x00])
    short_note = cta_record_summary(7, short_ok)
    assert "Monitor adaptation False" in short_note and "Receiver adaptation True" in short_note
    assert "Declared D65 minimum 0.0500, maximum 1000.0000 cd/m²" in short_note
    assert "Luminance set without monitor adaptation" in short_note

    inverted = (10000).to_bytes(4, "little") + (20000).to_bytes(2, "little")
    long_dirty = prefix + b"\x01\x11" + inverted + bytes([0x81]) + bytes(13) + b"\x01"
    dirty_note = cta_record_summary(7, long_dirty)
    assert "Minimum above maximum" in dirty_note and "Nonzero reserved data" in dirty_note

    long_clean = prefix + b"\x01\x10" + bytes(21)
    clean_note = cta_record_summary(7, long_clean)
    assert "Monitor adaptation False" in clean_note and "Receiver adaptation False" in clean_note
    assert "Declared D65" not in clean_note and "Nonzero reserved" not in clean_note


def test_legacy_pre_rev3_cta_prefix_and_vision_sequence_guards():
    raw_base = bytearray(127)
    raw_base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    raw_base[16:21] = bytes.fromhex("01 21 01 04 80")
    raw_base[24] = 3
    raw_base[35] = 32
    raw_base[38:54] = bytes.fromhex("01 01") * 8
    raw_base[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 28 96 21 00 00 1e")
    raw_base[72:90] = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 41 00 0a") + b" " * 6
    raw_base[90:126] = bytes.fromhex("00 00 00 10").ljust(18, b"\0") * 2
    raw_base[126] = 1
    base_single = checksum_block(raw_base + b"\0")
    raw_base2 = bytearray(raw_base)
    raw_base2[126] = 2
    base_two = checksum_block(raw_base2 + b"\0")

    short = bytes.fromhex("eb 01 46 d0 00 20 00 00 03 00 00 04")
    other = bytes.fromhex("eb 01 46 d0 00 20 00 00 01 00 00 04")
    empty_cta = checksum_block(bytes([2, 3, 4, 64]).ljust(128, b"\0"))
    blank_cta = checksum_block(bytes([2, 3, 4, 0]).ljust(128, b"\0"))
    first_dv = checksum_block((bytes([2, 3, len(other) + 4, 64]) + other).ljust(128, b"\0"))
    last_dv = checksum_block((bytes([2, 3, len(short) + 4, 64]) + short).ljust(128, b"\0"))

    # Legacy CTA rev 1 single-block vs two-block exposure path.
    old_v1 = base_single + checksum_block((bytes([2, 1, 16, 64]) + short).ljust(128, b"\0"))
    exposed_v1 = base_two + old_v1[128:] + blank_cta
    validate_export(old_v1, exposed_v1)
    with pytest.raises(ValueError, match="legacy CTA"):
        validate_candidate(old_v1, exposed_v1)
    with pytest.raises(ValueError, match="legacy CTA"):
        validate_candidate(exposed_v1, old_v1)

    # Legacy CTA rev 2 overlapping into the first DTD slot.
    prefix = bytes.fromhex("02 02 0c 40 eb 01 46 d0 00 20 00 00")
    first_dtd = base_single[54:72]
    next_dtd = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 28 96 21 00 00 1e")
    both = base_single + checksum_block((prefix + first_dtd + next_dtd).ljust(128, b"\0"))
    trimmed = base_single + checksum_block((prefix + first_dtd).ljust(128, b"\0"))
    shifted = base_single + checksum_block((prefix + next_dtd).ljust(128, b"\0"))
    validate_candidate(both, both)
    validate_candidate(both, trimmed)
    validate_export(both, shifted)
    with pytest.raises(ValueError, match="legacy CTA"):
        validate_candidate(both, shifted)

    # Multi-block legacy CTA and Dolby Vision low-latency exposure guards.
    legacy_one = checksum_block((bytes.fromhex("02 02 10 40") + other).ljust(128, b"\0"))
    legacy_three = checksum_block((bytes.fromhex("02 02 10 40") + short).ljust(128, b"\0"))
    for left, right, after, reason in (
        (legacy_one, last_dv, legacy_one + empty_cta, "legacy CTA"),
        (first_dv, legacy_three, first_dv + empty_cta, "Dolby Vision low latency"),
        (legacy_one, legacy_three, legacy_one + empty_cta, "legacy CTA"),
    ):
        original, edited = base_two + left + right, base_two + after
        validate_candidate(original, original)
        validate_export(original, edited)
        with pytest.raises(ValueError, match=reason):
            validate_candidate(original, edited)
        validate_candidate(original, base_two + empty_cta + empty_cta)
    validate_candidate(base_two + legacy_one + legacy_three, base_two + empty_cta + legacy_three)
    with pytest.raises(ValueError, match="change to legacy CTA data"):
        validate_candidate(base_two + legacy_one + legacy_three, base_two + empty_cta + legacy_one)
