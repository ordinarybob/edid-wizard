"""Independent wire vectors from CTA-861-I §§7.5–7.6 and HDMI 1.4b §8.3.2."""

import pytest

from edid_wizard._capabilities import _Claims
from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_issues, drm_mode_omission
from edid_wizard.layout import (
    checksum_block,
    cta_descriptors,
    cta_records,
    displayid_records,
    encode_displayid,
    pack_displayid,
)
from edid_wizard.modifier import cap_refresh
from edid_wizard.modifier.cta import (
    add_audio_format,
    add_video_mode,
    check_reference,
    move_audio_format,
    move_cta_timing,
    move_video_mode,
    remove_audio_format,
    remove_cta_timing,
    remove_video_mode,
    set_audio_format,
    set_colorimetry,
    set_cta_type7,
    set_cta_type8,
    set_cta_type10,
    set_hdmi_audio,
    set_hdr_dynamic,
    set_hdr_static,
    set_native_video_resolution,
    set_room_configuration,
    set_speaker_allocation,
    set_speaker_locations,
    set_video_capability,
    set_video_mode,
    set_video_preferences,
    set_y420_capability_map,
    set_y420_video_modes,
    validate_audio_links,
)
from edid_wizard.parser import parse_cta_block, parse_edid
from edid_wizard.signals import hdmi_codes, inventory
from edid_wizard.validation import validate_candidate, validate_draft, validate_export

_TEXT = b"\0\0\0\xfe\0" + b"Test monitor\n"


def _cta(records="", flags=0, tail=b""):
    data = bytes.fromhex(records)
    return checksum_block((bytes([2, 3, 4 + len(data), flags]) + data + tail).ljust(128, b"\0"))


def _doc(lg_g4, *blocks):
    header = bytearray(lg_g4.base.raw)
    header[19] = 4
    header[126] = len(blocks)
    return parse_edid(checksum_block(header) + b"".join(blocks))


def _nested(data):
    return pack_displayid(b"\x70\x20\0\x02" + bytes(124), [encode_displayid(0x81, 0, bytes.fromhex(data))])


def _synthetic(*blocks, interface=0x80):
    base = bytearray(128)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = bytes([1, 33, 1, 4, interface])
    base[35] = 0x20  # 640x480 at 60 Hz
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = (b"\0\0\0\x10" + bytes(14)) * 4
    base[126] = len(blocks)
    return parse_edid(checksum_block(base) + b"".join(blocks))


def _db(edid):
    return b"".join(r.wire for r in cta_records(edid.cta.raw))


def test_header_flags_are_independent_of_explicit_audio(lg_g4):
    for flags in (0, 64, 0xF1):
        c = parse_cta_block(_cta(flags=flags))
        assert (c.underscan, c.basic_audio, c.ycbcr444, c.ycbcr422, c.native_dtds) == (
            bool(flags & 128), bool(flags & 64), bool(flags & 32), bool(flags & 16), flags & 15,
        )
        assert c.audio_data_block == []
    assert lg_g4.cta.native_dtds == 1
    assert lg_g4.cta.basic_audio and lg_g4.cta.underscan and lg_g4.cta.ycbcr444 and lg_g4.cta.ycbcr422


@pytest.mark.parametrize("offset", [0, 4])
def test_empty_collection_accepts_first_record_without_phantom_dtd(lg_g4, offset):
    edid = _doc(lg_g4, checksum_block(bytes([2, 3, offset]) + bytes(125)))
    assert not edid.cta.detailed_timings
    result = add_audio_format(edid, 1, 2, [32, 44.1, 48], bit_depths=[16])
    assert result.cta.raw[:8] == bytes.fromhex("02 03 08 40 23 09 07 01")
    assert not result.cta.detailed_timings
    assert not sum(result.cta.raw) % 256


@pytest.mark.parametrize("offset", [1, 2, 3, 128, 255])
def test_reject_invalid_collection_offsets(offset):
    with pytest.raises(ValueError, match="dtd_offset"):
        parse_cta_block(checksum_block(bytes([2, 3, offset]) + bytes(125)))


def test_a_record_never_consumes_a_timing_or_checksum():
    with pytest.raises(ValueError, match="boundary"):
        parse_cta_block(_cta("41", tail=bytes(range(1, 19))))
    raw = bytearray(128)
    raw[:3] = bytes([2, 3, 127])
    raw[126] = 0x41
    with pytest.raises(ValueError, match="boundary"):
        parse_cta_block(checksum_block(raw))


def test_audio_order_survives_repeated_blocks_and_override(lg_g4):
    source = _doc(lg_g4, _cta("e2 78 02 23 09 07 01 41 10 23 15 07 50", 64), _cta(flags=64))
    assert [(s.record_index, s.index, s.format_code) for s in source.cta.audio_data_block] == [(1, 0, 1), (3, 0, 2)]
    assert source.cta.audio_data_block[1].max_bitrate_kbps == 640
    moved = move_audio_format(source, 1, 0)
    assert _db(moved) == bytes.fromhex("e2 78 02 23 15 07 50 41 10 23 09 07 01")
    removed = remove_audio_format(source, 1)
    assert _db(removed) == bytes.fromhex("e2 78 02 23 09 07 01 41 10")
    explicit = remove_audio_format(source, 0, record_index=3)
    assert explicit.raw == removed.raw
    empty = remove_audio_format(removed, 0)
    restored = add_audio_format(empty, 2, 6, [32, 44.1, 48], max_bitrate_kbps=640)
    assert _db(restored) == bytes.fromhex("e2 78 02 41 10 23 15 07 50")
    assert restored.effective_extension_count == 2
    with pytest.raises(ValueError, match="record_index"):
        remove_audio_format(source, 0, record_index=2)


def test_malformed_singleton_is_local_and_duplicate_requires_an_exact_selector(lg_g4):
    edid = _doc(lg_g4, _cta("e2 05 01 41 10 e3 05 aa 00 83 01 00 00 83 07 00 00", 64))
    assert edid.cta.records[0].error
    assert edid.cta.records[1].offset == 7
    assert edid.cta.colorimetry.raw_payload == bytes.fromhex("aa 00")
    assert edid.cta.speaker_allocation.raw_payload == b"\x01\0\0"
    with pytest.raises(ValueError, match="Ambiguous"):
        set_speaker_allocation(edid, fc=False)
    with pytest.raises(ValueError, match="too short"):
        set_colorimetry(edid, record_index=0, dci_p3=True)
    result = set_colorimetry(edid, record_index=2, dci_p3=True)
    result = set_speaker_allocation(result, record_index=4, fc=False)
    assert _db(result) == bytes.fromhex("e2 05 01 41 10 e3 05 aa 80 83 01 00 00 83 03 00 00")


def test_header_sync_preserves_opaque_blocks_and_text(lg_g4):
    a = _cta("e2 00 ce", tail=_TEXT)
    b = _cta("e3 77 11 22", tail=_TEXT)
    doc = _doc(lg_g4, a, b).with_extension(2)
    result = add_audio_format(doc, 1, 2, [48], bit_depths=[16])
    assert result.cta_index == 2
    assert result.extension(1).raw[3] == result.extension(2).raw[3] == 64
    assert result.extension(1).raw[4:127] == a[4:127]
    assert _db(result) == bytes.fromhex("e3 77 11 22 23 09 04 01")
    assert cta_descriptors(result.cta.raw) == (_TEXT,)


def test_svd_and_y420_indices_span_vdbs_and_extensions(lg_g4):
    first = _cta("42 90 04 41 7f")
    second = _cta("42 c1 db e2 0f 16 e2 0e 61")
    edid = _doc(lg_g4, first, second)
    assert [(s.vic, s.native, s.record_index, s.index) for s in edid.cta.video_data_block] == [
        (16, True, 0, 0), (4, False, 0, 1), (127, False, 1, 0),
    ]
    assert [s.y420_capable for s in edid.cta.video_data_block] == [False, True, True]
    other = edid.with_extension(2)
    assert [(s.vic, s.svd_index, s.y420_capable) for s in other.cta.video_data_block] == [
        (193, 3, False), (219, 4, True),
    ]
    assert other.cta.y420_video_data_block[0].vic == 97
    moved = move_video_mode(edid, 2, 0)
    assert _db(moved) == bytes.fromhex("42 7f 90 41 04")
    assert _db(moved.with_extension(2)) == bytes.fromhex("42 c1 db e2 0f 15 e2 0e 61")
    removed = remove_video_mode(moved, 4, record_index=1)
    assert _db(removed.with_extension(2)) == bytes.fromhex("42 c1 db e2 0f 09 e2 0e 61")
    with pytest.raises(ValueError, match="already present"):
        add_video_mode(edid, 219)


def test_all_modes_is_materialized_only_when_coverage_changes(lg_g4):
    source = _doc(lg_g4, _cta("41 10 e1 0f"))
    assert source.cta.y420_capability_map.all_modes
    assert source.cta.y420_capability_map.svd_indices == [0]
    added = add_video_mode(source, 4)
    assert _db(added) == bytes.fromhex("42 10 04 e2 0f 01")
    changed = set_video_mode(added, 0, vic=5)
    assert _db(changed) == bytes.fromhex("42 05 04")
    all_modes = set_y420_capability_map(changed, [], all_modes=True)
    assert _db(all_modes) == bytes.fromhex("42 05 04 e1 0f")
    assert _db(remove_video_mode(all_modes, 5)) == bytes.fromhex("41 04 e1 0f")
    assert _db(set_y420_capability_map(all_modes, [1])) == bytes.fromhex("42 05 04 e2 0f 02")
    with pytest.raises(ValueError):
        set_y420_capability_map(added, [2])


def test_nested_displayid_map_keeps_the_same_vics(lg_g4):
    source = _doc(lg_g4, _cta("41 10"), _nested("41 04 e2 0f 02"))
    added = add_video_mode(source, 31)
    child = displayid_records(added.extension(2).raw)[0]
    assert child.payload == bytes.fromhex("41 04 e2 0f 04")
    assert remove_video_mode(added, 31).raw == source.raw


def test_420_duplicate_cannot_authorize_a_new_mode():
    source = _synthetic(_cta("42 01 04 e2 0f 01 e2 0f 02"))
    assert [v.y420_capable for v in source.cta.video_data_block] == [True, False]
    assert source.cta.records[-1].decoded.svd_indices == [1]
    repaired = _synthetic(_cta("42 01 04 e2 0f 01"))
    validate_candidate(source.raw, repaired.raw)
    promoted = _synthetic(_cta("42 01 04 e2 0f 02"))
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(source.raw, promoted.raw)


@pytest.mark.parametrize("nested_first", [True, False])
def test_first_420_map_spans_both_direct_and_nested_collections(nested_first):
    direct = _cta("41 01 e2 0f 02")
    nested = _nested("41 04 e1 0f")
    source = _synthetic(nested, direct) if nested_first else _synthetic(direct, nested)
    assert source.cta.video_data_block[0].y420_capable == nested_first
    assert source.displayid.nested_cta_records[0].decoded[0].y420_capable


@pytest.mark.parametrize(("revision", "video_input", "indexed"), [
    (2, 0x80, False), (4, 0x08, False), (3, 0x80, True), (4, 0x80, True),
])
def test_linux_vdb_gate(revision, video_input, indexed):
    # VIC 6 has an alternate DRM clock. Both the map and 3D entry refer to it.
    doc = _synthetic(_cta("41 06 e2 0f 01 6b 03 0c 00 10 00 00 44 20 80 01 00"), _nested("41 10"))
    base = bytearray(doc.base.raw)
    base[19:21] = bytes([revision, video_input])
    source = checksum_block(base) + doc.raw[128:]
    validate_candidate(source, source)
    base[35] = 0  # Remove the only established timing, leaving just the two regular CTA entries.
    candidate = checksum_block(base) + doc.raw[128:]
    validate_export(source, candidate)
    changed = parse_edid(candidate)
    claims = _Claims.read(changed)
    assert claims.half == {6} and set(claims.stereo) == {(6, 0, 0)}
    assert claims.drm_half == ({6} if indexed else set())
    assert claims.drm_stereo == ({(6, 0, 0)} if indexed else set())
    modes = inventory(changed)
    assert [m.code for m, _ in drm_mode_aliases(changed, modes)] == ([6] if indexed else [])
    if indexed:
        validate_candidate(source, candidate)
    else:
        with pytest.raises(ValueError, match="No advertised video mode"):
            validate_candidate(source, candidate)


def test_linux_nonindexed_video_survives_vdb_gate():
    # HDMI VIC 1 requires the ordinary CTA VIC 95 in the file. Linux reads the HDMI list separately.
    doc = _synthetic(_cta("41 5f 6b 03 0c 00 10 00 00 44 20 00 20 01"), _nested("e2 0e 10"))
    base = bytearray(doc.base.raw)
    base[19] = 2
    base[35] = 0
    changed = parse_edid(checksum_block(base) + doc.raw[128:])
    modes = inventory(changed)
    assert [m.source for m in modes.modes if not drm_mode_omission(changed, m)] == [
        "HDMI VIC", "Nested 0 4:2:0 only",
    ]
    errors, warnings = drm_mode_issues(changed, modes)
    assert not errors and any("4:2:0-only restriction" in message for message in warnings)
    validate_candidate(changed.raw, changed.raw)


def test_420_map_cannot_promote_another_vic_in_linux_collection_order():
    original = _synthetic(_cta("41 61 e2 0f 01"), _nested("41 60"))
    reordered = _synthetic(_nested("41 60"), _cta("41 61 e2 0f 02"))
    # Both EDID-order maps select VIC 97. DRM always reads direct CTA first.
    for doc in (original, reordered):
        assert doc.cta.video_data_block[0].y420_capable
        assert not doc.displayid.nested_cta_records[0].decoded[0].y420_capable
    assert _Claims.read(original).drm_half == {97}
    assert _Claims.read(reordered).drm_half == {96}
    with pytest.raises(ValueError, match="Linux DRM.*4:2:0"):
        validate_candidate(original.raw, reordered.raw)
    validate_candidate(reordered.raw, reordered.raw)
    validate_candidate(reordered.raw, original.raw)
    validate_candidate(reordered.raw, _synthetic(_nested("41 60"), _cta("41 61")).raw)


def test_linux_uses_last_420_map_and_only_the_first_64_regular_video_slots():
    direct = _cta("42 90 01 41 04 e2 0f 01")
    nested = _nested("41 60 e2 0f 08")
    for blocks in ((direct, nested), (nested, direct)):
        doc = _synthetic(*blocks)
        assert _Claims.read(doc).drm_half == {96}
    assert not _Claims.read(_synthetic(direct, _nested("41 60 e2 0f 00"))).drm_half
    assert not _Claims.read(_synthetic(_cta("41 61"), _nested("41 60"))).drm_half
    assert _Claims.read(_synthetic(direct, _nested("41 60 e1 0f"))).drm_half == {16, 1, 4, 96}
    first = _cta("5f " + bytes(range(1, 32)).hex())
    second = _cta("5f " + bytes(range(32, 63)).hex())
    # The third collection straddles the Linux 64-bit boundary.
    for mask, expected in (("e1 0f", set(range(1, 65))), ("e2 0f 01", {1}),
                           ("ea 0f 00 00 00 00 00 00 00 80 01", {64})):
        doc = _synthetic(first, second, _nested("43 3f 40 41 " + mask))
        assert _Claims.read(doc).drm_half == expected


def _hdmi_3d_modes(prefix, data):
    return _cta(prefix + " 03 0c 00 10 00 00 44 20 " + data)


@pytest.mark.parametrize(("wire", "data"), [("6c", "c0 02 00 40"), ("6d", "c0 03 00 40 00")])
def test_truncated_hdmi_3d_mask_cannot_consume_the_next_video_block(wire, data):
    # Both lengths are correct. Structure_ALL is complete but the two-byte mask is not.
    def panel(header, stereo):
        return _synthetic(_hdmi_3d_modes("41 10 " + header, stereo + " 41 1f"))

    valid = panel("6e", "c0 04 00 40 00 01")
    validate_draft(valid.raw)
    assert valid.cta.cta_3d_structures[0].vic_index == 0
    malformed = panel(wire, data)
    cta = malformed.cta
    assert "HDMI VSDB 3D video mode mask is truncated (need 2 bytes)" in cta.parse_warnings
    assert cta.hdmi_vsdb.three_d_structures_all == 0x40 and cta.hdmi_vsdb.three_d_mask is None
    assert not cta.cta_3d_structures and [v.vic for v in cta.video_data_block] == [16, 31]
    with pytest.raises(ValueError, match="3D video mode mask is truncated"):
        validate_draft(malformed.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="3D video mode mask is truncated"):
            check(valid.raw, malformed.raw)


def test_hdmi_3d_reorder_must_keep_cta_before_displayid():
    # Both maps count DisplayID and the side-by-side entry stays on VIC 16.
    # HDMI 2.1b A2 §10.3.11 still requires the physical CTA to come first.
    other = _nested("41 1f")
    original = _synthetic(
        checksum_block(b"\xf0\x02\x70" + bytes(125)), _hdmi_3d_modes("41 10 6c", "80 02 08 60"), other,
    )
    reordered = _synthetic(
        checksum_block(b"\xf0\x70\x02" + bytes(125)), other, _hdmi_3d_modes("41 10 6c", "80 02 18 60"),
    )
    validate_draft(reordered.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="must follow all CTA"):
            check(original.raw, reordered.raw)


def test_linux_3d_indices_follow_physical_then_embedded_video():
    # A DisplayPort input can expose the same numbered HDMI VSDB entries.
    # Linux visits physical CTA slots before the embedded video list.
    def panel(*blocks):
        return _synthetic(*blocks, interface=0x85)

    other = _nested("41 1f")
    for wire, moved in (
        ("6b", ("80 01 00", "80 01 10")),  # frame packing
        ("6b", ("80 01 06", "80 01 16")),  # top and bottom
        ("6c", ("80 02 08 10", "80 02 18 10")),  # side by side, individual
        ("6e", ("c0 04 01 00 00 01", "c0 04 01 00 00 02")),  # side by side, masked
    ):
        original = panel(_hdmi_3d_modes("41 10 " + wire, moved[0]), other)
        direct = panel(_hdmi_3d_modes("42 1f 10 " + wire, moved[1]))
        reordered = panel(other, _hdmi_3d_modes("41 10 " + wire, moved[1]))
        assert _Claims.read(original).stereo == _Claims.read(reordered).stereo
        validate_candidate(original.raw, direct.raw)
        with pytest.raises(ValueError, match="Linux DRM.*HDMI 3D"):
            validate_candidate(original.raw, reordered.raw)
        validate_candidate(reordered.raw, reordered.raw)
        validate_candidate(reordered.raw, original.raw)
    # Linux skips individual side-by-side entries with this detail.
    original = panel(_hdmi_3d_modes("41 10 6c", "80 02 08 60"), other)
    reordered = panel(other, _hdmi_3d_modes("41 10 6c", "80 02 18 60"))
    assert not _Claims.read(reordered).drm_stereo
    validate_candidate(original.raw, reordered.raw)


@pytest.mark.parametrize(("wire", "data", "all_slots"), [
    ("6b", "80 01 f6", False),           # Individual top-and-bottom entry at index 15.
    ("6e", "c0 04 00 40 80 00", False),  # Structure_ALL with only mask bit 15.
    ("6c", "a0 02 00 40", True),         # An unmasked structure still stops at index 15.
])
def test_linux_hdmi_3d_stops_at_slot_15_in_physical_cta_order(wire, data, all_slots):
    # drm_edid.c:do_hdmi_vsdb_modes walks 16 slots, physical CTA before embedded CTA.
    # In file order the leading embedded VIC 31 puts both swapped entries beyond the limit.
    def panel(tail):
        video = "51 " + bytes(range(1, 16)).hex() + " " + tail
        direct = _hdmi_3d_modes(video + " " + wire, data)
        return _synthetic(_nested("41 1f"), direct, interface=0x85)

    original, swapped = panel("10 11"), panel("11 10")
    before, after = _Claims.read(original), _Claims.read(swapped)
    assert before.stereo == after.stereo
    common = {(vic, 6, 0) for vic in range(1, 16)} if all_slots else set()
    assert before.drm_stereo == common | {(16, 6, 0)}
    assert after.drm_stereo == common | {(17, 6, 0)}
    validate_export(original.raw, swapped.raw)
    with pytest.raises(ValueError, match="Linux DRM.*HDMI 3D"):
        validate_candidate(original.raw, swapped.raw)


@pytest.mark.parametrize("link", ["e2 0f 02", "6b 03 0c 00 10 00 00 44 20 80 01 10"], ids=["420", "3d"])
def test_create_video_list_cannot_redirect_linux_links(link):
    # Slot 1 is VIC 96 on the wire, but VIC 97 in Linux. Appending to the
    # physical extension would transfer the Linux link to the new VIC 118.
    source = _synthetic(_nested("41 61"), _cta("41 60 " + link))
    original = source.raw
    with pytest.raises(ValueError, match="redirect"):
        add_video_mode(source, 118, create=True)
    assert source.raw == original


@pytest.mark.parametrize("link", ["e2 0f 03", "6b 03 0c 00 10 00 00 44 20 80 01 00"], ids=["420", "3d"])
def test_move_video_mode_cannot_redirect_linux_links(link):
    # The map still selects VICs 97 and 96 in EDID order (03 -> 05).
    # In Linux, 96 and 118 would turn into 118 and 97. The 3D case
    # leaves the actual link byte untouched but changes its Linux target.
    source = _synthetic(_nested("41 61"), _cta("42 60 76 " + link))
    with pytest.raises(ValueError, match="redirect"):
        move_video_mode(source, 0, 1, record_index=0)


@pytest.mark.parametrize("replace", [False, True])
@pytest.mark.parametrize("link", ["e2 0f 02", "6b 03 0c 00 10 00 00 44 20 80 01 10"], ids=["420", "3d"])
def test_video_edit_cannot_drop_another_linux_link(link, replace):
    # Removing the EDID link to 96 would also strip support from the
    # unrelated 118 in Linux. Removing 96's own link is allowed.
    source = _synthetic(_nested("41 61"), _cta("42 60 76 " + link))

    def change(doc):
        return set_video_mode(doc, 0, vic=119) if replace else remove_video_mode(doc, 96)

    with pytest.raises(ValueError, match="redirect"):
        change(source)
    direct = _synthetic(_cta("42 76 60 " + link))
    result = set_video_mode(direct, 1, vic=119) if replace else remove_video_mode(direct, 96)
    claims = _Claims.read(result)
    assert not (claims.half or claims.drm_half or claims.stereo or claims.drm_stereo)
    assert claims.full == ({118, 119} if replace else {118})


def test_video_edit_cannot_promote_ignored_420_map():
    # Dropping the first map preserves Linux's last map but changes the
    # first effective map on the wire for a surviving resolution.
    source = _synthetic(_cta("42 60 61 e2 0f 01 e2 0f 02"))
    with pytest.raises(ValueError, match="redirect"):
        remove_video_mode(source, 96)


def test_video_links_preserve_independent_edits_beside_malformed_speaker():
    # The two orders can disagree before an edit. Leave both alone, even
    # when an unrelated zero-length speaker allocation needs repair.
    def doc(video):
        return _synthetic(_nested("41 61"), _cta("80 " + video + " e2 0f 01"))

    source = doc("43 60 76 77")
    assert source.cta.records[0].error
    swapped = move_video_mode(source, 1, 2, record_index=1)
    assert swapped.raw == doc("43 60 77 76").raw
    added = add_video_mode(swapped, 117, create=True)
    assert _db(added) == bytes.fromhex("80 43 60 77 76 e2 0f 01 41 75")
    changed = set_video_mode(added, 0, vic=116, record_index=3)
    assert remove_video_mode(changed, 116, record_index=3).raw == swapped.raw


@pytest.mark.parametrize("kind", ["record", "extension"])
@pytest.mark.parametrize("link, reason", [
    ("e2 0f 03", "4:2:0"),
    ("6b 03 0c 00 10 00 00 44 20 80 01 00", "HDMI 3D"),
])
def test_record_and_extension_moves_keep_linux_video_links(kind, link, reason):
    from edid_wizard.modifier import edit_record, move_extension

    # The 4:2:0 map keeps VICs 97 and 96 in EDID order, but Linux would
    # switch from 96 and 118 to 97 and 118. The 3D selector stays at 0
    # on the wire while moving from 96 to 118 in Linux.
    sections = (_cta("41 60 41 76 " + link),) if kind == "record" else (_cta("41 60"), _cta("41 76"), _cta(link))
    source = _synthetic(_nested("41 61"), *sections)
    original = source.raw
    with pytest.raises(ValueError, match=reason):
        if kind == "record":
            edit_record(source, 2, "move", position=0, destination=1)
        else:
            move_extension(source, 2, 3)
    assert source.raw == original


@pytest.mark.parametrize("change", [
    {"action": "add", "wire": bytes.fromhex("41 76")},
    {"action": "copy", "position": 0},
    {"action": "replace", "position": 0, "wire": bytes.fromhex("41 76")},
    {"action": "remove", "position": 0},
])
def test_raw_record_edit_never_reassigns_the_sibling_map(change):
    from edid_wizard.modifier import edit_record

    # EDID index 1 names the only physical mode. Linux uses it for the
    # embedded VIC 97. Neither a new target nor a silent loss is allowed.
    source = _synthetic(_nested("41 61 e2 0f 02"), _cta("41 60"))
    with pytest.raises(ValueError, match="4:2:0"):
        edit_record(source, 2, **change)


def test_explicit_collection_can_replace_its_own_map_but_not_linux_stereo():
    from edid_wizard.modifier import edit_record

    # A supplied collection owns its bitmap, even if its bits did not
    # change. The HDMI 3D declaration in the other extension stays bound.
    original = _nested("42 60 61 e2 0f 01")
    revised = "42 61 60 e2 0f 01"
    wire = encode_displayid(0x81, 0, bytes.fromhex(revised))
    direct = _cta("41 76")
    change = dict(index=2, action="replace", position=0, wire=wire)
    assert edit_record(_synthetic(direct, original), **change).raw == _synthetic(direct, _nested(revised)).raw
    stereo = _cta("41 76 6b 03 0c 00 10 00 00 44 20 80 01 00")
    with pytest.raises(ValueError, match="HDMI 3D"):
        edit_record(_synthetic(original, stereo), 1, "replace", position=0, wire=wire)


@pytest.mark.parametrize("group", ["records", "extension"])
@pytest.mark.parametrize("block", [1, 2])
def test_partial_reset_cannot_redirect_unchanged_or_restored_linux_map(group, block):
    from edid_wizard.modifier import edit_list

    # A partial reset must preserve the links owned by the untouched
    # sibling as well as those restored from a saved map.
    original = _synthetic(_nested("41 61 e2 0f 03"), _cta("42 60 76"))
    if block == 1:
        working = _synthetic(_nested("41 61"), _cta("42 76 60"))
    else:
        working = _synthetic(_nested("41 61 e2 0f 05"), _cta("42 76 60"))
    with pytest.raises(ValueError, match="4:2:0"):
        edit_list(working, group, "reset", block=block, source=original.raw)
    assert edit_list(working, "extensions", "reset", source=original.raw).raw == original.raw


def test_clearing_records_cannot_drop_another_linux_link():
    from edid_wizard.modifier import edit_list

    source = _synthetic(_nested("41 61 e2 0f 02"), _cta("41 60"))
    with pytest.raises(ValueError, match="4:2:0"):
        edit_list(source, "records", "clear", block=2)
    # The owner may still clear the map explicitly.
    assert edit_list(source, "records", "clear", block=1).extension(2).raw == source.extension(2).raw


@pytest.mark.parametrize(("bitmap", "linux_vic"), [("02", 97), ("01", 118)], ids=["loss", "gain"])
def test_refresh_cap_cannot_redirect_linux_420_map(bitmap, linux_vic):
    # EDID lists 97 then 118. Linux reads the physical CTA first, reversing the slots.
    source = _synthetic(_nested("41 61 e2 0f " + bitmap), _cta("41 76"))
    assert _Claims.read(source).drm_half == {linux_vic}
    with pytest.raises(ValueError, match="redirect the 4:2:0 capability map"):
        cap_refresh(source, 60)


@pytest.mark.parametrize(("records", "expected"), [
    ("42 76 61 e2 0f 02", "41 61 e2 0f 01"),  # Retain the link to 97 in its new slot.
    ("42 75 76 e2 0f 03", ""),  # Both mapped VICs exceed the cap. The base timing remains.
])
def test_refresh_cap_preserves_only_surviving_420_links(records, expected):
    source = _synthetic(_cta(records))
    assert cap_refresh(source, 60).raw == _synthetic(_cta(expected)).raw


def test_video_move_cannot_lose_linux_slot_64():
    source = _synthetic(_cta("5f " + bytes(range(1, 32)).hex()), _cta("5f " + bytes(range(32, 63)).hex()),
                        _cta("43 3f 40 41 e1 0f")).with_extension(3)
    assert _Claims.read(source).drm_half == set(range(1, 65))
    with pytest.raises(ValueError, match="redirect"):
        move_video_mode(source, 1, 2)
    assert _Claims.read(move_video_mode(source, 0, 1)).drm_half == set(range(1, 65))


def test_3d_support_and_hdmi_lists_follow_the_selected_svd(lg_g4):
    # 3D_Present, two per-VIC entries for SVD index 1 (frame packing) and 2 (SBS half).
    data = "43 10 5f 61 6e 03 0c 00 10 00 00 00 20 80 23 01 10 28 40"
    edid = _doc(lg_g4, _cta(data))
    moved = move_video_mode(edid, 1, 0)
    assert moved.cta.hdmi_vsdb.raw_payload[-3:] == bytes.fromhex("00 28 40")
    assert hdmi_codes(moved.cta.hdmi_vsdb.raw_payload) == b"\x01"
    removed = remove_video_mode(moved, 95)
    assert removed.cta.hdmi_vsdb.raw_payload[8:] == bytes.fromhex("80 02 18 40")
    assert hdmi_codes(removed.cta.hdmi_vsdb.raw_payload) == b""
    assert removed.cta.cta_3d_structures[0].vic_index == 1


@pytest.mark.parametrize("vic,alias", [(95, 1), (94, 2), (93, 3), (98, 4), (99, None)])
def test_legacy_alias_removal_is_by_identity(lg_g4, vic, alias):
    result = remove_video_mode(lg_g4, vic)
    assert hdmi_codes(result.cta.hdmi_vsdb.raw_payload) == bytes(v for v in [1, 2, 3, 4] if v != alias)
    assert [v.vic for v in result.cta.video_data_block if v.y420_capable] == [
        v.vic for v in lg_g4.cta.video_data_block if v.y420_capable and v.vic != vic
    ]


@pytest.mark.parametrize("nested", [False, True])
def test_y420_slot_create_does_not_replace_or_merge_a_previous_list(nested):
    def make(extra):
        rows = "e2 0e 84 41 10 e2 0f 01 e2 0e 61 e4 0d 61 04 10" + extra
        doc = _synthetic(_nested(rows) if nested else _cta(rows))
        return doc.with_cta_collection(1, 0) if nested else doc

    source = make("")
    updated = set_y420_video_modes(source, [96, 1], native_vics=[1], create=True)
    assert updated.raw == make(" e3 0e 60 81").raw
    assert set_y420_video_modes(updated, [], record_index=5).raw == source.raw
    with pytest.raises(ValueError, match="Ambiguous"):
        set_y420_video_modes(source, [96])
    with pytest.raises(ValueError, match="record_index"):
        set_y420_video_modes(source, [96], record_index=0, create=True)
    with pytest.raises(ValueError, match="at least one VIC"):
        set_y420_video_modes(source, [], create=True)
    with pytest.raises(ValueError, match="boolean"):
        set_y420_video_modes(source, [96], create=1)
    with pytest.raises(ValueError, match="record_index"):
        set_y420_video_modes(source, [96], record_index=1)
    for vic in (4, 16, 97):
        with pytest.raises(ValueError, match="unique"):
            set_y420_video_modes(source, [vic], create=True)
    assert source.raw == make("").raw


@pytest.mark.parametrize("nested", [False, True])
def test_edit_y420_slots_keep_map_positions_and_drop_removed_names(nested):
    def rows(video, preference="e4 0d 10 61 04"):
        data = "41 10 e2 0f 01 " + video + " " + preference
        original = _synthetic(_nested(data) if nested else _cta(data))
        return original.with_cta_collection(1, 0) if nested else original

    def check(doc, video, preference="e4 0d 10 61 04"):
        assert doc.raw == rows(video, preference).raw
        if nested:
            assert doc.cta_collection_index == 0

    kw = dict(record_index=2, y420_only=True)
    before = rows("e3 0e 61 84")
    extra = add_video_mode(before, 219, position=1, **kw)
    check(extra, "e4 0e 61 db 84")
    check(move_video_mode(extra, 2, 0, **kw), "e4 0e 84 61 db")
    assert move_video_mode(extra, 0, 0, **kw).raw == extra.raw
    check(set_video_mode(extra, 2, native=False, **kw), "e4 0e 61 db 04")
    check(set_video_mode(extra, 0, vic=96, **kw), "e4 0e 60 db 84", "e3 0d 10 04")
    check(remove_video_mode(extra, 97, index=0, **kw), "e3 0e db 84", "e3 0d 10 04")
    check(remove_video_mode(extra, 219, index=1, **kw), "e3 0e 61 84")
    with pytest.raises(ValueError, match="already present"):
        add_video_mode(before, 16, **kw)
    with pytest.raises(ValueError, match="already present"):
        set_video_mode(before, 1, vic=97, native=False, **kw)
    with pytest.raises(ValueError, match="native flag"):
        set_video_mode(before, 0, native=True, **kw)
    with pytest.raises(ValueError, match="not found"):
        remove_video_mode(before, 97, index=1, **kw)
    for bad in (0, 1, True):
        with pytest.raises(ValueError, match="record_index"):
            add_video_mode(before, 219, record_index=bad, y420_only=True)
    with pytest.raises(ValueError, match="record_index"):
        set_video_mode(before, 0, record_index=2, vic=96)
    with pytest.raises(ValueError, match="boolean"):
        move_video_mode(before, 0, 1, record_index=2, y420_only=1)
    check(before, "e3 0e 61 84")


def test_y420_slot_preserves_opaque_neighbors_and_removes_empty_record():
    source = _synthetic(_cta("e4 0e fe 61 00 41 10 e2 0e 84 e4 0d 10 61 04"))
    with pytest.raises(ValueError, match="defined"):
        remove_video_mode(source, 254, record_index=0, y420_only=True)
    with pytest.raises(ValueError, match="defined"):
        remove_video_mode(source, 254, index=0, y420_only=True)
    clean = remove_video_mode(source, 254, record_index=0, index=0, y420_only=True)
    assert _db(clean) == bytes.fromhex("e3 0e 61 00 41 10 e2 0e 84 e4 0d 10 61 04")
    moved = move_video_mode(clean, 2, 0, y420_only=True)
    assert _db(moved) == bytes.fromhex("e3 0e 84 61 41 10 e2 0e 00 e4 0d 10 61 04")
    removed = remove_video_mode(clean, 4, record_index=2, index=0, y420_only=True)
    assert _db(removed) == bytes.fromhex("e3 0e 61 00 41 10 e3 0d 10 61")


def test_y420_slot_split_counts_extended_tag_and_preserves_other_extended_blocks():
    first = bytes(range(1, 31))
    wire = b"\xff\x0e" + first + b"\xe3\x05\x01\x00"
    source = _synthetic(_cta(wire.hex()))
    with pytest.raises(ValueError, match="31-byte"):
        add_video_mode(source, 31, y420_only=True, record_index=0)
    added = add_video_mode(source, 31, y420_only=True, native=True)
    assert _db(added) == wire + b"\xe2\x0e\x9f"
    assert remove_video_mode(added, 31, y420_only=True).raw == source.raw
    single = add_video_mode(_synthetic(_cta("e3 05 01 00")), 97, y420_only=True)
    assert _db(single) == bytes.fromhex("e3 05 01 00 e2 0e 61")


def test_preferences_and_native_dimensions(lg_g4):
    edid = _doc(lg_g4, _cta("42 10 db"))
    edid = set_y420_video_modes(edid, [97, 4], native_vics=[4])
    edid = set_video_preferences(edid, [219, 97, 129])
    edid = set_native_video_resolution(edid, 219, width_mm=3010.1, height_mm=1500.2)
    assert _db(edid) == bytes.fromhex("42 10 db e3 0e 61 84 e4 0d db 61 81 e7 08 db 01 95 75 9a 3a")
    assert edid.cta.native_video_resolution.width_mm == 3010.1
    assert set_y420_video_modes(edid, [97, 4]).raw == edid.raw
    removed = remove_video_mode(edid, 219)
    assert removed.cta.native_video_resolution is None
    assert removed.cta.video_preferences == [97, 129]
    assert set_y420_video_modes(removed, [4]).cta.video_preferences == [129]
    with pytest.raises(ValueError):
        set_y420_video_modes(edid, [16])
    for reserved in (0, 128, 144, 145, 160, 176, 192, 220, 254, 255):
        with pytest.raises(ValueError):
            check_reference(edid, reserved)


def test_vdb_split_and_selector_limit(lg_g4):
    source = _doc(lg_g4, _cta("5f " + bytes(range(1, 32)).hex()))
    with pytest.raises(ValueError, match="31-byte"):
        add_video_mode(source, 32, record_index=0)
    split = add_video_mode(source, 32)
    assert _db(split) == b"\x5f" + bytes(range(1, 32)) + b"\x41\x20"
    assert remove_video_mode(split, 32).raw == source.raw


@pytest.mark.parametrize("code,channels,rates,extra,wire", [
    (1, 2, [32, 44.1, 48], {"bit_depths": [16]}, "09 07 01"),
    (2, 6, [32, 44.1, 48], {"max_bitrate_kbps": 640}, "15 07 50"),
    (10, 8, [32, 44.1, 48], {"format_flags": 3}, "57 07 03"),
    (11, 8, [44.1, 48, 88.2, 96, 176.4, 192], {"format_flags": 7}, "5f 7e 07"),
    (12, 8, [48], {"format_flags": 1}, "67 04 01"),
    (14, 2, [48], {"profile": 5}, "71 04 05"),
    (15, 2, [48], {"format_code_extension": 4, "profile": 2}, "79 04 22"),
    (15, None, [48], {"format_code_extension": 11, "level": 5, "format_flags": 3}, "7d 04 5b"),
    (15, None, [48], {"format_code_extension": 12, "format_flags": 5}, "78 04 65"),
    (15, 16, [32, 44.1, 48, 88.2, 96, 176.4, 192], {"format_code_extension": 13, "bit_depths": [16, 20, 24]},
     "ff 7f 6f"),
    (15, 32, [48], {"format_code_extension": 13, "bit_depths": [16]}, "ff 84 69"),
    (15, None, [48], {"format_code_extension": 14}, "78 04 70"),
])
def test_sad_vectors(lg_g4, code, channels, rates, extra, wire):
    source = _doc(lg_g4, _cta("83 4f 00 00", 64))
    result = add_audio_format(source, code, channels, rates, **extra)
    sad = result.cta.audio_data_block[0]
    assert sad.raw == bytes.fromhex(wire)
    assert (sad.format_code, sad.max_channels, sad.sample_rates_khz) == (code, channels, rates)
    assert sad.bit_depths == extra.get("bit_depths", [])
    assert sad.max_bitrate_kbps == extra.get("max_bitrate_kbps")
    assert sad.format_code_extension == extra.get("format_code_extension")
    assert sad.level == extra.get("level")
    assert set_audio_format(result, 0, sample_rates_khz=rates).raw == result.raw


@pytest.mark.parametrize("code,channels,rates,options", [
    (1, 2, [44], {}), (1, 2, [88], {}), (1, 2, [176], {}), (2, 6, [48], {"max_bitrate_kbps": 641}),
    (10, 8, [48], {"max_bitrate_kbps": 3}), (14, 2, [48], {"profile": 8}),
    (15, 8, [48], {}), (15, 8, [48], {"format_code_extension": 4, "profile": 1}),
    (15, 8, [192], {"format_code_extension": 5}), (15, None, [32], {"format_code_extension": 12}),
    (15, None, [48], {"format_code_extension": 11, "level": 6}),
    (15, 2, [48], {"format_code_extension": 14}), (15, 33, [48], {"format_code_extension": 13}),
])
def test_reject_ambiguous_or_unsupported_audio_fields(lg_g4, code, channels, rates, options):
    with pytest.raises(ValueError):
        add_audio_format(_doc(lg_g4, _cta()), code, channels, rates, **options)


def test_multichannel_links_and_room_configuration(lg_g4):
    source = _doc(lg_g4, _cta())
    with pytest.raises(ValueError, match="Speaker Allocation"):
        add_audio_format(source, 1, 8, [48], bit_depths=[16])
    with pytest.raises(ValueError, match="Speaker Allocation"):
        validate_audio_links(_doc(lg_g4, _cta("23 ff 7f 6f", flags=64)))
    edid = set_speaker_allocation(source, fl_fr=True, tpfl_tpfr=True, tpbl_tpbr=True)
    assert _db(edid) == bytes.fromhex("83 01 01 01")
    edid = add_audio_format(edid, 1, 6, [48], bit_depths=[16, 24])
    edid = set_room_configuration(
        edid, 1, speaker_count=2, has_locations=True, maximum_dm=(16, 16, 8),
        display_position=(-1.25, 0.5, 0),
    )
    assert edid.cta.records[-1].payload == bytes.fromhex("13 e1 01 00 00 10 10 08 b0 20 00")
    assert edid.cta.room_configuration.display_position == (-1.25, 0.5, 0)
    with pytest.raises(ValueError, match="Speaker Location Data"):
        validate_audio_links(edid)
    edid = set_speaker_locations(edid, [(0, 0, True, None), (1, 1, True, (-0.5, 1, 0.25))])
    assert edid.cta.records[-1].payload == bytes.fromhex("14 20 00 61 01 e0 40 10")
    assert edid.cta.speaker_locations[-1].position == (-0.5, 1, 0.25)
    validate_audio_links(edid)
    with pytest.raises(ValueError, match="unique"):
        validate_audio_links(set_speaker_locations(edid, [(0, 0, True, None)]))


def test_hdmi_audio_3d_descriptor_and_layout(lg_g4):
    source = _doc(lg_g4, _cta())
    edid = set_hdmi_audio(source, 4, non_mixed=True, descriptors=[(1, 12, [48, 96], 5)], speaker_mask=15, layout=1)
    assert _db(edid) == bytes.fromhex("eb 12 07 01 01 0b 14 05 0f 00 00 10")
    audio = edid.cta.hdmi_audio
    assert audio.max_streams == 4 and audio.non_mixed
    assert (audio.speaker_mask, audio.layout) == (15, 1)
    assert audio.descriptors[0].bit_depths == [16, 24]
    validate_audio_links(edid)


def test_hdr_physical_quantization_and_unspecified_codes(lg_g4):
    source = _doc(lg_g4, _cta("e3 06 05 01"))
    joint = set_hdr_static(
        source, max_luminance_cd_m2=1000, max_frame_avg_luminance_cd_m2=50, min_luminance_cd_m2=0.7,
    )
    first = set_hdr_static(source, max_luminance_cd_m2=1000)
    second = set_hdr_static(first, max_frame_avg_luminance_cd_m2=50)
    assert set_hdr_static(second, min_luminance_cd_m2=0.7).raw == joint.raw
    assert _db(joint) == bytes.fromhex("e6 06 05 01 8a 01 44")
    assert joint.cta.hdr_static.min_luminance_cd_m2 == pytest.approx(50 * 2 ** (138 / 32) * (68 / 255) ** 2 / 100)
    unspecified = set_hdr_static(source, luminance_codes=[0, 1])
    assert unspecified.cta.hdr_static.max_luminance_cd_m2 is None
    with pytest.raises(ValueError, match="requires"):
        set_hdr_static(unspecified, min_luminance_cd_m2=0.7)
    assert set_hdr_static(joint, luminance_codes=[]).raw == source.raw


def test_dynamic_hdr_is_a_list_across_multiple_records(lg_g4):
    source = _doc(lg_g4, _cta("e5 07 03 01 00 01 e4 07 02 03 00"))
    assert source.cta.hdr_dynamic.supported_types == [1, 3]
    with pytest.raises(ValueError, match="Ambiguous"):
        set_hdr_dynamic(source, [(4, b"\x01")])
    changed = set_hdr_dynamic(source, [(4, b"\x01")], record_index=0)
    assert _db(changed) == bytes.fromhex("e5 07 03 04 00 01 e4 07 02 03 00")
    assert changed.cta.hdr_dynamic.entries == [(4, b"\x01"), (3, b"")]
    assert set_hdr_dynamic(source, [], record_index=1).cta.hdr_dynamic.supported_types == [1]


@pytest.mark.parametrize("code,flags", [
    (0, ""), (1, "10"), (2, "00"), (2, "70"), (2, "81"), (4, "ff"), (0x100, "10"),
    (1, "0100"), (2, "0100"), (4, "0100"), (0x100, "0100"), (0xFF, "01"),
])
def test_dynamic_hdr_flags_are_checked_on_typed_and_raw_edits(code, flags):
    options = bytes.fromhex(flags)
    entry = code.to_bytes(2, "little") + options
    payload = bytes([0xE2 + len(entry), 7, len(entry)]) + entry
    for build in (_cta, _nested):
        original = _synthetic(build("41 01"))
        selected = original.with_cta_collection(1, 0) if build is _nested else original
        with pytest.raises(ValueError, match="dynamic HDR"):
            set_hdr_dynamic(selected, [(code, options)])
        proposed = _synthetic(build("41 01 " + payload.hex()))
        assert any("dynamic HDR" in warning for warning in proposed.parse_warnings)
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="dynamic HDR"):
                check(original.raw, proposed.raw)


def test_dynamic_hdr_keeps_unchanged_firmware_entries_but_rejects_new_quirks():
    source = _synthetic(_cta("e9 07 03 02 00 10 03 fe 00 01"))
    entries = source.cta.hdr_dynamic.entries
    assert set_hdr_dynamic(source, entries).raw == source.raw
    validate_candidate(source.raw, source.raw)
    repaired = set_hdr_dynamic(source, [(2, b"\x71"), (0xFE, b"\x01")])
    validate_export(source.raw, repaired.raw)
    with pytest.raises(ValueError, match="version"):
        set_hdr_dynamic(source, [(2, b"\x20")])
    with pytest.raises(ValueError, match="reserved"):
        set_hdr_dynamic(source, [entries[1], entries[1]])
    with pytest.raises(ValueError, match="version"):
        validate_export(source.raw, _synthetic(_cta("e5 07 03 02 00 20")).raw)
    with pytest.raises(ValueError, match="reserved"):
        validate_export(source.raw, _synthetic(_cta("e9 07 03 fe 00 01 03 fe 00 01")).raw)


def test_color_and_video_capability_flags_preserve_reserved_bits(lg_g4):
    source = _doc(lg_g4, _cta("e3 05 00 0f"))
    color = set_colorimetry(source, xvycc601=True, bt2020_cycc=True, default_rgb=True, srgb=True, ictcp=True)
    assert _db(color) == bytes.fromhex("e3 05 21 7f")
    c = color.cta.colorimetry
    assert c.xvycc601 and c.bt2020_cycc and c.default_rgb and c.srgb and c.ictcp and c.metadata_profiles == 15
    result = set_video_capability(color, qs=True, qy=True, ce_overunderscan=1, it_overunderscan=2, pt_overunderscan=3)
    assert result.cta.video_capability.raw_byte == 0xF9
    assert _db(result) == bytes.fromhex("e3 05 21 7f e2 00 f9")


# Wire bytes from edid-decode 1.32, cta-timings.edid. Resolve the RB3
# clock with VESA CVT 2.1 §4, including the 350 ppm adjustment.
_VTDB = "f6 22020f940a00ff134f0007801f006f083d002f000700 e3 230148 e8 2a0003ff139f0531"


def test_cta_embedded_timing_vectors(lg_g4):
    source = _doc(lg_g4, _cta())
    result = set_cta_type7(
        source, pixel_clock_khz=693264, h_active=5120, h_blank=80, h_front_porch=8,
        h_sync_width=32, h_sync_positive=True, v_active=2160, v_blank=62, v_front_porch=48,
        v_sync_width=8, v_sync_positive=False, aspect_code=0,
    )
    result = set_cta_type8(result, [72])
    result = set_cta_type10(result, width=5120, height=1440, refresh_hz=50)
    assert _db(result) == bytes.fromhex(_VTDB)
    detailed = result.cta.displayid_timings[0]
    dmt, formula = result.cta.displayid_enumerated_timings
    assert (detailed.record_index, detailed.offset, detailed.pixel_clock_khz) == (0, 7, 693264)
    assert (dmt.record_index, dmt.offset, dmt.code, dmt.pixel_clock_khz) == (1, 30, 72, 317000)
    assert (formula.record_index, formula.offset, formula.pixel_clock_khz) == (2, 34, 383375)
    assert set_cta_type7(result, h_active=5120).raw == result.raw
    assert set_cta_type8(result, [72]).raw == result.raw
    assert set_cta_type10(result, index=0, method="cvt-rb3").raw == result.raw
    updated = set_cta_type7(result, ycbcr420=True, dsc_passthrough=True, pixel_clock_khz=693265, allow_unassigned=True)
    assert _db(updated)[:7] == bytes.fromhex("f6 22 0a 10 94 0a 80")
    assert updated.cta.displayid_timings[0].dsc_passthrough
    assert updated.cta.displayid_timings[0].ycbcr420
    with pytest.raises(ValueError, match="progressive"):
        set_cta_type7(result, interlaced=True)


def test_type8_first_dmt_only_can_be_referenced(lg_g4):
    # DMT 3Ah, 49h and 4Ah have Standard Timing pairs (VESA DMT Table 2-1).
    # DMT 48h is 1920×1200 at 120 Hz reduced blanking and has no pair.
    source = _doc(lg_g4, _cta("e4 23 01 3a 49 e2 0d fe e2 08 fe"))
    with pytest.raises(ValueError, match="no two-byte"):
        set_cta_type8(source, [72, 73, 74], wide=True)
    result = set_cta_type8(source, [58, 73, 74], ycbcr420=True, wide=True)
    assert _db(result) == bytes.fromhex("e8 23 29 b3 00 d1 40 d1 4f e2 0d fe e2 08 fe")
    assert all(s.ycbcr420 for s in result.cta.displayid_enumerated_timings)
    moved = move_cta_timing(result, 0, 2, 0)
    assert _db(moved) == bytes.fromhex("e8 23 29 d1 4f b3 00 d1 40")
    assert moved.cta.native_video_resolution is None
    cleared = set_cta_type8(moved, [])
    assert not _db(cleared)
    with pytest.raises(ValueError, match="missing"):
        check_reference(cleared, 254)


def test_type10_promotes_descriptor_size_and_repairs_mixed_references(lg_g4):
    source = _doc(lg_g4, _cta("e8 2a0003ff139f0531 e4 0d 91 92 93 e2 08 92"), _cta(_VTDB))
    result = set_cta_type10(
        source, width=2560, height=1440, refresh_hz=144, method="cvt-rb3", h_blank=200,
        min_vblank_us=705, early_vsync=True,
    )
    assert _db(result) == bytes.fromhex("f0 2a10 03ff139f053100 1bff099f058ff4 e4 0d 91 93 94 e2 08 93")
    assert result.cta.displayid_enumerated_timings[-1].pixel_clock_khz == 634934
    moved = move_cta_timing(result, 0, 0, 1)
    assert moved.cta.video_preferences == [146, 147, 148]
    copied = move_cta_timing(moved, 0, 1, 0, copy=True)
    assert copied.cta.video_preferences == [147, 148, 149]
    assert copied.cta.native_video_resolution.reference == 148
    removed = remove_cta_timing(copied, 0, 2)
    assert removed.cta.video_preferences == [147, 148]
    assert removed.cta.native_video_resolution.reference == 147
    removed = remove_cta_timing(removed.with_extension(2), 0)
    assert removed.with_extension(1).cta.video_preferences == [147]
    assert removed.with_extension(1).cta.native_video_resolution is None


def test_type10_rb2_uses_cvt_2_rounding_on_exact_line_boundary(lg_g4):
    from edid_wizard.timing import calculate_cvt_rb2

    # CTA-861-I Table 118 and CVT 2.0 section 4.2. At 1000 Hz the
    # 460 us blank is exactly 920 lines. CVT 1.2 adds a further line.
    edid = set_cta_type10(_doc(lg_g4, _cta()), width=1920, height=1080, refresh_hz=1000, method="cvt-rb2")
    row, = edid.cta.displayid_enumerated_timings
    assert (row.nominal_hz, row.v_total, row.pixel_clock_khz) == (1000, 2000, 4000000)
    assert calculate_cvt_rb2(1920, 1080, 1000).v_total == 2001


@pytest.mark.parametrize("blank,option,delta", [
    (80, 0, 0), (136, 0, 7), (144, 16, 7), (152, 16, 6), (160, 16, 0), (200, 16, 5),
])
def test_type10_delta_horizontal_and_high_refresh_bits(lg_g4, blank, option, delta):
    edid = set_cta_type10(_doc(lg_g4, _cta()), width=1920, height=1080, refresh_hz=300, h_blank=blank)
    assert _db(edid) == bytes([0xE9, 42, 16, 3 | option, 127, 7, 55, 4, 43, delta * 4 + 1])
    assert edid.cta.displayid_enumerated_timings[0].h_total == 1920 + blank
    assert edid.cta.displayid_enumerated_timings[0].nominal_hz == 300
    rb2 = set_cta_type10(edid, index=0, method="cvt-rb2", video_optimized=True)
    assert _db(rb2)[3] == 0x12 and _db(rb2)[-1] == 1
    assert rb2.cta.displayid_enumerated_timings[0].alternate_rate


@pytest.mark.parametrize("kwargs", [
    {"width": True}, {"width": 1921}, {"refresh_hz": 1025}, {"h_blank": 81}, {"min_vblank_us": 300},
    {"min_vblank_us": 704}, {"method": "gtf"}, {"method": "cvt-rb2", "early_vsync": True},
    {"method": "cvt-rb2", "min_vblank_us": 300},
    {"video_optimized": True}, {"stereo": 3},
])
def test_type10_rejects_unrepresentable_fields(lg_g4, kwargs):
    source = _doc(lg_g4, _cta(_VTDB))
    with pytest.raises(ValueError):
        set_cta_type10(source, index=0, **kwargs)


def test_registered_cta_timing_edits_share_the_wire_contract(lg_g4):
    from edid_wizard.editor import edit_document

    plan = [
        {"type": "set_cta_type7", "extension": 1, "params": {
            "pixel_clock_khz": 693264, "h_active": 5120, "h_blank": 80, "h_front_porch": 8,
            "h_sync_width": 32, "h_sync_positive": True, "v_active": 2160, "v_blank": 62,
            "v_front_porch": 48, "v_sync_width": 8, "v_sync_positive": False, "aspect_code": 0,
        }},
        {"type": "set_cta_type8", "extension": 1, "params": {"codes": [72, 73]}},
        {"type": "set_cta_type10", "extension": 1, "params": {"width": 5120, "height": 1440, "refresh_hz": 50}},
        {"type": "move_cta_timing", "extension": 1, "params": {"record_index": 1, "index": 0, "destination": 1}},
        {"type": "remove_cta_timing", "extension": 1, "params": {"record_index": 1, "index": 0}},
    ]
    result = edit_document(_doc(lg_g4, _cta()).raw, plan)
    assert _db(result) == bytes.fromhex(_VTDB)


@pytest.mark.parametrize("embedded", [False, True], ids=["physical", "embedded"])
def test_new_or_selected_tv_list_keeps_global_map_stereo_and_named_references(embedded):
    from edid_wizard.editor import edit_document
    from tests.test_displayid_records import _record, _section

    def panel(rows, mask, stereo):
        # The first and last SVD are in other collections. The map covers
        # VIC 4 and 31, and the individual HDMI 3D entry selects VIC 31.
        first = _cta(f"41 01 6b 03 0c 00 10 00 00 44 20 80 01 {stereo} "
                     f"e2 0f {mask} e3 0d 10 1f e2 08 10")
        if embedded:
            return _synthetic(first, _section(_record(0x81, bytes.fromhex(rows)), _record(0x81, b"\x41\x1f")))
        return _synthetic(first, _cta(rows), _cta("41 1f"))

    rows = "41 90 e3 05 00 00 41 04"
    source = panel(rows, "0c", "36")
    route = {"type": "add_video_mode", "extension": 2}
    if embedded:
        route["collection"] = 0
    for params, expected, mask in [
        ({}, "41 90 e3 05 00 00 42 04 13", "14"),
        ({"record_index": 0}, "42 90 13 e3 05 00 00 41 04", "18"),
        ({"record_index": 2, "position": 0}, "41 90 e3 05 00 00 42 13 04", "18"),
        ({"create": True}, rows + " 41 13", "14"),
    ]:
        revised = edit_document(source.raw, [{**route, "params": {"vic": 19, **params}}])
        assert revised.raw == panel(expected, mask, "46").raw
        validate_draft(revised.raw)
        before, after = _Claims.read(source), _Claims.read(revised)
        assert before.half == after.half and before.drm_half == after.drm_half
        assert before.stereo == after.stereo and before.drm_stereo == after.drm_stereo
    assert source.raw == panel(rows, "0c", "36").raw


@pytest.mark.parametrize("embedded", [False, True], ids=["physical", "embedded"])
def test_new_and_selected_audio_lists_preserve_unrelated_rows_and_collection_order(embedded):
    from edid_wizard.editor import edit_document
    from tests.test_displayid_records import _record, _section

    def panel(rows):
        first = _cta("41 01", 64)
        if embedded:
            return _synthetic(first, _section(_record(0x81, b"\x41\x04"), _record(0x81, bytes.fromhex(rows))))
        return _synthetic(first, _cta(rows, 64))

    rows = "23 11 04 10 41 10 23 39 04 20"
    source = panel(rows)
    route = {"type": "add_audio_format", "extension": 2}
    if embedded:
        route["collection"] = 1
    audio = {"format_code": 1, "channels": 2, "sample_rates_khz": [48], "bit_depths": [16]}
    for params, expected in [
        ({}, "23 11 04 10 41 10 26 39 04 20 09 04 01"),
        ({"record_index": 0}, "26 11 04 10 09 04 01 41 10 23 39 04 20"),
        ({"record_index": 2, "position": 0}, "23 11 04 10 41 10 26 09 04 01 39 04 20"),
        ({"create": True, "position": 0}, rows + " 23 09 04 01"),
    ]:
        revised = edit_document(source.raw, [{**route, "params": {**audio, **params}}])
        assert revised.raw == panel(expected).raw
    assert source.raw == panel(rows).raw


def test_new_embedded_audio_list_enables_basic_audio_on_all_physical_headers():
    source = _synthetic(_cta("41 10"), _cta("41 04"), _nested("41 1f"))
    changed = add_audio_format(source.with_cta_collection(3, 0), 1, 2, [48], bit_depths=[16], create=True)
    expected = _synthetic(_cta("41 10", 64), _cta("41 04", 64), _nested("41 1f 23 09 04 01"))
    assert changed.raw == expected.raw


@pytest.mark.parametrize("options", [
    {"create": 1}, {"create": True, "record_index": 0}, {"create": True, "position": 1},
    {"record_index": 1}, {"record_index": 3}, {"record_index": False},
])
def test_cta_list_creation_rejects_conflicting_or_stale_selectors_without_fallback(options):
    for wire, insert in [
        ("41 10 e3 05 00 00 41 04", lambda doc: add_video_mode(doc, 19, **options)),
        ("23 11 04 10 41 10 23 39 04 20", lambda doc: add_audio_format(doc, 1, 2, [48], bit_depths=[16], **options)),
    ]:
        source = _synthetic(_cta(wire, 64))
        with pytest.raises(ValueError):
            insert(source)
        assert source.raw == _synthetic(_cta(wire, 64)).raw


def test_creating_a_separate_tv_list_reserves_its_header_and_never_falls_back():
    # 118 VICs in four VDBs leave one byte, enough to append but not to create.
    rows = b"".join(bytes([0x40 | len(group)]) + group for group in (
        bytes(range(1, 32)), bytes(range(32, 63)), bytes(range(63, 94)), bytes(range(94, 119)),
    ))
    source = _synthetic(_cta(rows.hex()))
    with pytest.raises(ValueError, match="space"):
        add_video_mode(source, 119, create=True)
    assert _db(source) == rows
    assert _db(add_video_mode(source, 119, record_index=3)) == rows[:96] + b"\x5a" + rows[97:] + b"\x77"


def test_selected_full_audio_list_does_not_spill_into_another_record():
    rows = "3e " + "09 07 01 " * 10 + "41 10 23 11 04 10"
    source = _synthetic(_cta(rows, 64))
    with pytest.raises(ValueError, match="31-byte"):
        add_audio_format(source, 1, 2, [48], bit_depths=[24], record_index=0)
    revised = add_audio_format(source, 1, 2, [48], bit_depths=[24], create=True)
    assert _db(revised) == bytes.fromhex(rows + " 23 09 04 04")
