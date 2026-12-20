"""Independent wire vectors and interactions with physical CTA records."""

import pytest

from edid_wizard.editor import OperationError, edit_document
from edid_wizard.layout import checksum_block, cta_records, encode_cta, pack_cta
from edid_wizard.modifier import hdmi
from edid_wizard.modifier._cta_video import add_video_mode, remove_video_mode
from edid_wizard.parser import parse_edid
from edid_wizard.parser.cta import HF_FLAGS, _parse_amd_vsdb, _parse_hf_vsdb
from tests.hdmi_lab import room_for_latency

_HDMI = bytes.fromhex("03 0c 00 10 00")
_HF = bytes.fromhex("d8 5d c4 01 78 80 60")
_SCDB = bytes.fromhex("79 00 00 01 78 80 60")
_VIDEO = encode_cta(2, bytes([16, 95, 98]))
_TAIL = encode_cta(3, bytes.fromhex("ab cd ef 56 78"))
_V0 = bytes.fromhex("46 d0 00 07 12 34 56 34 67 89 56 ab cd 78 10 20 9a 01 f0 42")
_V1 = bytes.fromhex("46 d0 00 28 15 06 01 80 70 88")
_V2 = bytes.fromhex("46 d0 00 4b 05 92 48 5a a8 6b")


def cta(*records):
    return pack_cta(checksum_block(bytes([2, 3, 4]).ljust(128, b"\0")), records)


def document(lg, *extensions):
    base = bytearray(lg.raw[:128])
    base[126] = len(extensions)
    return parse_edid(checksum_block(base) + b"".join(extensions))


@pytest.fixture
def simple(lg_g4):
    return document(lg_g4, cta(_VIDEO, encode_cta(3, _HDMI), _TAIL))


def test_content_changes_only_flag_and_checksum(lg_g4):
    assert lg_g4.cta.hdmi_vsdb.content_type_game
    assert hdmi.set_hdmi_content_types(lg_g4, game=True).raw == lg_g4.raw
    updated = hdmi.set_hdmi_content_types(lg_g4, game=False)
    assert [i for i, (a, b) in enumerate(zip(lg_g4.raw, updated.raw, strict=True)) if a != b] == [321, 383]
    assert updated.raw[321] == 0x24
    assert updated.cta.hdmi_vsdb.hdmi_vics == [1, 2, 3, 4]
    assert not sum(updated.cta.raw) % 256


def test_latency_roundtrip_preserves_real_video_tail(lg_g4):
    original = room_for_latency(lg_g4)
    raw = original.cta.hdmi_vsdb.raw_payload
    result = hdmi.set_hdmi_latency(
        original,
        video_ms=20,
        audio_ms=30,
        interlaced_video_ms=40,
        interlaced_audio_ms=50,
    )
    assert result.cta.hdmi_vsdb.raw_payload == raw[:7] + bytes([0xEC, 11, 16, 21, 26]) + raw[8:]
    progressive = hdmi.set_hdmi_latency(result, include_interlaced=False)
    assert progressive.cta.hdmi_vsdb.raw_payload == raw[:7] + bytes([0xAC, 11, 16]) + raw[8:]
    assert hdmi.set_hdmi_latency(progressive, include=False).raw == original.raw


def test_latency_sentinels_and_duration(simple):
    result = hdmi.set_hdmi_latency(simple, video_supported=False, audio_ms=500)
    parsed = result.cta.hdmi_vsdb
    assert parsed.raw_payload == _HDMI + bytes([0, 0, 128, 255, 251])
    assert parsed.video_supported is False and parsed.video_latency_ms is None
    assert parsed.audio_supported is True and parsed.audio_latency_ms == 500
    cleared = hdmi.set_hdmi_latency(result, video_supported=True)
    assert cleared.cta.hdmi_vsdb.video_supported is None
    assert cleared.cta.hdmi_vsdb.raw_payload[-2:] == bytes([0, 251])
    with pytest.raises(ValueError, match="unsupported"):
        hdmi.set_hdmi_latency(simple, audio_ms=4, audio_supported=False)


@pytest.mark.parametrize(("unknown", "expected"), [
    (["video", "interlaced_audio"], "00 fb ff 00"),
    (["interlaced_video"], "01 fb 00 1a"),
    (["audio"], "01 00 ff 1a"),
    (["video", "audio", "interlaced_video", "interlaced_audio"], "00 00 00 00"),
])
def test_unknown_latency_changes_only_named_slots(lg_g4, unknown, expected):
    def panel(codes):
        # Keep content flags, a two-entry HDMI VIC list, opaque bytes and a neighboring record.
        payload = _HDMI + bytes.fromhex("00 44 ec " + codes + " 10 40 04 01 ca fe")
        return document(lg_g4, cta(_VIDEO, encode_cta(3, payload), _TAIL))

    source = panel("01 fb ff 1a")  # 0 ms, 500 ms, unsupported, 50 ms
    assert hdmi.set_hdmi_latency(source, video_supported=True, audio_supported=True).raw == source.raw
    result = hdmi.set_hdmi_latency(source, unknown=unknown)
    assert result.raw == panel(expected).raw
    for name in unknown:
        assert getattr(result.cta.hdmi_vsdb, name + "_supported") is None
        assert getattr(result.cta.hdmi_vsdb, name + "_latency_ms") is None
    assert hdmi.set_hdmi_latency(result, unknown=unknown).raw == result.raw


def test_unknown_latency_plan_creates_only_required_pairs(simple):
    def planned(source, params):
        plan = [{"type": "set_hdmi_latency", "extension": 1, "params": {"record_index": 1, **params}}]
        return edit_document(source.raw, plan)

    def expected(suffix):
        return cta(_VIDEO, encode_cta(3, _HDMI + bytes.fromhex("00 00 " + suffix)), _TAIL)

    progressive = planned(simple, {"unknown": ["video"]})
    assert progressive.cta.raw == expected("80 00 00")
    both = planned(simple, {"unknown": ["interlaced_video"]})
    assert both.cta.raw == expected("c0 00 00 00 00")
    mixed = planned(both, {
        "unknown": ["video", "interlaced_audio"], "audio_ms": 0, "interlaced_video_supported": False,
    })
    assert mixed.cta.raw == expected("c0 00 01 ff 00")
    shorter = planned(mixed, {"unknown": ["audio"], "include_interlaced": False})
    assert shorter.raw == progressive.raw


@pytest.mark.parametrize("params", [
    {"unknown": "video"}, {"unknown": [1]}, {"unknown": ["video_ms"]},
    {"unknown": ["audio", "video", "audio"]},
    {"unknown": ["video"], "video_ms": 0},
    {"unknown": ["interlaced_audio"], "interlaced_audio_supported": True},
    {"unknown": ["audio"], "audio_supported": False},
    {"unknown": ["audio"], "include": False},
    {"unknown": ["interlaced_video"], "include_interlaced": False},
])
def test_unknown_latency_rejects_invalid_names_conflicts_and_removed_pairs(simple, params):
    with pytest.raises(ValueError):
        hdmi.set_hdmi_latency(simple, **params)
    with pytest.raises(OperationError) as error:
        edit_document(simple.raw, [
            {"type": "set_hdmi_latency", "params": {"video_ms": 20}},
            {"type": "set_hdmi_latency", "params": params},
        ])
    assert error.value.index == 2


@pytest.mark.parametrize("bad", ["00 00 40", "00 00 80 01", "00 00 20 00", "00 00 20 00 40 01"])
def test_malformed_sections_cannot_consume_adjacent_bytes(lg_g4, bad):
    raw = _HDMI + bytes.fromhex(bad)
    source = document(lg_g4, cta(encode_cta(3, raw), _TAIL))
    assert source.cta.parse_warnings
    with pytest.raises(ValueError):
        hdmi.set_hdmi_latency(source, video_ms=2)
    assert cta_records(source.cta.raw)[-1].wire == _TAIL


@pytest.mark.parametrize(("tag", "prefix"), [(3, _HF), (7, _SCDB)])
@pytest.mark.parametrize("suffix", [b"", b"\x03", b"\x03\x28"])
def test_forum_short_lengths_do_not_require_vrr_or_dsc(lg_g4, tag, prefix, suffix):
    raw = prefix + suffix
    source = document(lg_g4, cta(encode_cta(3, _HDMI), encode_cta(tag, raw), _TAIL))
    info = source.cta.hf_vsdb
    assert info.is_scdb is (tag == 7)
    assert info.vrr_min_present is (len(suffix) == 2)
    assert not info.vrr_max_present and info.dsc_max_chunk_code is None
    assert info.vrr_enabled is (len(suffix) == 2)
    assert hdmi.set_dsc_max_chunk_bytes(source, 0).raw == source.raw
    assert hdmi.set_allm(source, info.allm).raw == source.raw
    result = hdmi.set_vrr_range(source, 48, 512)
    assert result.cta.hf_vsdb.raw_payload == prefix + bytes([suffix[0] if suffix else 0, 0xB0, 0])
    assert cta_records(result.cta.raw)[-1].wire == _TAIL


@pytest.mark.parametrize("scdb", [True, False])
def test_forum_constructor_and_all_individual_flags(simple, scdb):
    source = hdmi.add_hdmi_forum(simple, scdb=scdb)
    rows = cta_records(source.cta.raw)
    assert [x.wire for x in rows[:2]] == [_VIDEO, encode_cta(3, _HDMI)]
    assert rows[2].tag == (7 if scdb else 3)
    assert rows[2].payload == (_SCDB if scdb else _HF)[:4] + bytes(3)
    assert rows[3].wire == _TAIL
    for name, (offset, mask) in HF_FLAGS.items():
        result = hdmi.set_hdmi_forum_features(source, **{name: True})
        parsed = result.cta.hf_vsdb
        expected = bytearray(rows[2].payload.ljust(offset + 1, b"\0"))
        expected[offset] = mask
        assert parsed.raw_payload == expected
        assert getattr(parsed, name) is True
        assert not any(getattr(parsed, flag) for flag in HF_FLAGS if flag != name)
    all_flags = hdmi.set_hdmi_forum_features(source, **dict.fromkeys(HF_FLAGS, True))
    assert all_flags.cta.hf_vsdb.raw_payload[4:] == bytes.fromhex("00 ff 0f ff 00 00 ff")
    with pytest.raises(ValueError, match="already"):
        hdmi.add_hdmi_forum(source)


def test_forum_dsc_selectors_have_physical_units(lg_g4):
    source = document(lg_g4, cta(encode_cta(3, _HDMI), encode_cta(3, _HF + bytes.fromhex("00 28 78 80 54 c5"))))
    info = source.cta.hf_vsdb
    assert (info.dsc_max_slices, info.dsc_clock_per_slice_mhz) == (8, 340)
    assert (info.dsc_max_chunk_code, info.dsc_max_chunk_kib, info.dsc_max_chunk_bytes) == (5, 6, 6144)
    switched = hdmi.set_dsc_max_slices(source, 5).cta.hf_vsdb
    assert (switched.dsc_max_slices, switched.dsc_clock_per_slice_mhz) == (8, 400)
    assert switched.raw_payload[-2:] == bytes.fromhex("55 c5")
    cleared = hdmi.set_dsc_max_chunk_bytes(source, 0).cta.hf_vsdb
    assert cleared.raw_payload[-1] == 0xC0
    assert (cleared.dsc_max_chunk_code, cleared.dsc_max_chunk_kib, cleared.dsc_max_chunk_bytes) == (0, 1, 1024)
    assert hdmi.set_dsc_max_chunk_bytes(source, 64).cta.hf_vsdb.raw_payload[-1] == 0xFF
    linux = hdmi.set_dsc_max_slices(source, 7).cta.hf_vsdb
    assert (linux.dsc_max_slices, linux.dsc_clock_per_slice_mhz) == (16, 400)
    assert not linux.issues


def test_preserve_untouched_nonstandard_tmds_bytes(lg_g4):
    legacy = _HDMI + bytes([0, 69])
    hf = _HF[:4] + bytes([68]) + _HF[5:]
    source = document(lg_g4, cta(encode_cta(3, legacy), encode_cta(3, hf)))
    assert source.cta.hdmi_vsdb.issues and source.cta.hf_vsdb.issues
    assert hdmi.set_allm(source, True).cta.hf_vsdb.raw_payload == hf + bytes([2])
    assert hdmi.set_hdmi_content_types(source, cinema=True).cta.hdmi_vsdb.raw_payload == legacy + bytes([4])
    with pytest.raises(ValueError):
        hdmi.set_hdmi_tmds_clock(source, 345)
    with pytest.raises(ValueError):
        hdmi.set_max_tmds_character_rate(source, 340)


def test_forum_scdb_reserved_bytes_are_diagnosed():
    assert _parse_hf_vsdb(bytes.fromhex("79 01 01 01 78 80 60")).issues


@pytest.mark.parametrize(("tag", "prefix"), [(3, _HF), (7, _SCDB)])
def test_dsc_chunk_zero_code_is_distinct_from_omitting_the_field(lg_g4, tag, prefix):
    body = prefix + bytes.fromhex("00 00 00 80 65")
    original = document(lg_g4, cta(encode_cta(3, _HDMI), encode_cta(tag, body), _TAIL))
    assert hdmi.set_dsc_max_chunk_bytes(original, 0).raw == original.raw
    assert original.cta.hf_vsdb.dsc_max_chunk_kib is None
    explicit = hdmi.set_dsc_max_chunk_bytes(original, 1)
    assert explicit.cta.raw == cta(encode_cta(3, _HDMI), encode_cta(tag, body + b"\0"), _TAIL)
    hf = explicit.cta.hf_vsdb
    assert (hf.dsc_max_chunk_code, hf.dsc_max_chunk_kib, hf.dsc_max_chunk_bytes) == (0, 1, 1024)
    assert hdmi.set_dsc_max_chunk_bytes(explicit, 0).raw == explicit.raw
    inactive = hdmi.set_dsc_1p2(explicit, False).cta.hf_vsdb
    assert (inactive.dsc_max_chunk_code, inactive.dsc_max_chunk_kib, inactive.dsc_max_chunk_bytes) == (0, 0, 0)


@pytest.mark.parametrize("flag", [1, 16, 32, 64])
def test_legacy_deep_color_or_dual_link_requires_tmds(flag, lg_g4):
    def sink(clock):
        return document(lg_g4, cta(encode_cta(3, _HDMI + bytes([flag, clock])))).cta.hdmi_vsdb

    assert not sink(68).issues
    assert any("nonzero legacy TMDS" in message for message in sink(0).issues)


def test_target_is_absolute_record_in_selected_extension(lg_g4):
    first = cta(encode_cta(3, _HDMI), encode_cta(3, _HF))
    second = cta(_VIDEO, encode_cta(3, _HDMI), encode_cta(3, _HF), encode_cta(3, _HF), _TAIL)
    selected = document(lg_g4, first, second).with_extension(2)
    with pytest.raises(ValueError, match="record_index"):
        hdmi.set_allm(selected, True)
    with pytest.raises(ValueError):
        hdmi.set_allm(selected, True, record_index=1)
    changed = hdmi.set_allm(selected, True, record_index=3)
    assert changed.extension(1).raw == first
    rows = cta_records(changed.extension(2).raw)
    assert (rows[2].payload, rows[3].payload, rows[4].wire) == (_HF, _HF + b"\x02", _TAIL)


def test_rejected_first_cta_does_not_redirect_later_edit(lg_g4):
    first = checksum_block(bytes([2, 3, 1]).ljust(128, b"\0"))
    second = cta(_VIDEO, encode_cta(3, _HDMI))
    editable = document(lg_g4, first, second).with_extension(2)
    assert editable.extension(1).error
    changed = hdmi.set_hdmi_content_types(editable, game=True)
    assert changed.extension(1).raw == first
    assert changed.extension(2).decoded.hdmi_vsdb.content_type_game
    with pytest.raises(ValueError, match="physical extension 1"):
        hdmi.add_hdmi_forum(editable, scdb=True)


def test_3d_mask_and_entries_follow_original_modes(simple):
    result = hdmi.set_hdmi_vics(simple, [4, 1], image_size_code=1)
    result = hdmi.set_hdmi_3d(result, [(2, 8, 6)], structures_all=1, mask=2)
    assert result.cta.hdmi_vsdb.raw_payload[7:] == bytes.fromhex("20 c8 46 04 01 00 01 00 02 28 60")
    assert [(s.vic_index, s.structure_type, s.detail) for s in result.cta.cta_3d_structures] == [(1, 0, 0), (2, 8, 6)]
    inserted = add_video_mode(result, 4, position=0)
    assert inserted.cta.hdmi_vsdb.three_d_mask == 4
    assert inserted.cta.hdmi_vsdb.raw_payload[-2:] == bytes.fromhex("38 60")
    removed = remove_video_mode(inserted, 95)
    assert removed.cta.hdmi_vsdb.hdmi_vics == [4]
    assert removed.cta.hdmi_vsdb.three_d_mask is None
    assert removed.cta.hdmi_vsdb.raw_payload[-2:] == bytes.fromhex("28 60")
    assert removed.cta.hdmi_vsdb.image_size_code == 1
    assert cta_records(removed.cta.raw)[-1].wire == _TAIL


def test_unmasked_3d_never_spreads_to_inserted_svd(simple):
    common = hdmi.set_hdmi_3d(simple, [], structures_all=0x0041)
    extended = add_video_mode(common, 4, position=1)
    assert extended.cta.hdmi_vsdb.raw_payload[8:] == bytes.fromhex("c0 04 00 41 00 0d")
    assert [x.vic_index for x in extended.cta.cta_3d_structures] == [0, 0, 2, 2, 3, 3]


def test_3d_coordinates_are_global_across_collections(lg_g4):
    first = cta(encode_cta(2, bytes([16, 95])))
    second = cta(encode_cta(2, bytes([98])), encode_cta(3, _HDMI))
    selected = document(lg_g4, first, second).with_extension(2)
    selected = hdmi.set_hdmi_vics(selected, [4, 1])
    selected = hdmi.set_hdmi_3d(selected, [(2, 6, 0)])
    changed = remove_video_mode(selected.with_extension(1), 95)
    legacy = changed.extension(2).decoded.hdmi_vsdb
    assert legacy.hdmi_vics == [4]
    assert legacy.raw_payload[-1] == 0x16


def test_remap_keeps_reserved_detail_and_opaque_tail():
    raw = _HDMI + bytes.fromhex("00 00 20 80 02 18 6b ca fe")
    assert hdmi.remap_3d(raw, [1, 0]) == raw[:-4] + bytes.fromhex("08 6b ca fe")
    with pytest.raises(ValueError, match="16"):
        hdmi.remap_3d(raw, [0, 16])
    with pytest.raises(ValueError, match="missing"):
        hdmi.remap_3d(raw, [0])


@pytest.mark.parametrize("suffix", ["e0 00", "c0 02 00 01", "80 01 08", "00 01 00"])
def test_ambiguous_3d_records_cannot_be_remapped(suffix):
    with pytest.raises(ValueError):
        hdmi.remap_3d(_HDMI + bytes.fromhex("00 00 20 " + suffix), [0])


def test_3d_input_validation(simple):
    for entries in ([(3, 0, 0)], [(1, 7, 0)], [(0, 8, 4)], [(0, 6, 0)] * 2):
        with pytest.raises(ValueError):
            hdmi.set_hdmi_3d(simple, entries)
    with pytest.raises(ValueError, match="matching"):
        hdmi.set_hdmi_vics(simple, [2])
    with pytest.raises(ValueError, match="Duplicate"):
        hdmi.set_hdmi_vics(simple, [1, 1])


@pytest.mark.parametrize(("version", "length"), [(1, 8), (2, 13), (3, 15)])
def test_amd_boundaries_and_support_independent_of_range(simple, version, length):
    source = hdmi.set_freesync_range(simple, 40, 120, version=version)
    amd = source.cta.amd_vsdb
    assert amd.version == version and len(amd.raw_payload) == length
    assert amd.freesync_supported and amd.max_refresh_rate_hz == 120
    disabled = hdmi.set_freesync_range(source, 40, 120, enabled=False)
    assert disabled.cta.amd_vsdb.freesync_supported is False
    assert disabled.cta.amd_vsdb.raw_payload[5:] == amd.raw_payload[5:]
    with pytest.raises(ValueError, match="too short"):
        _parse_amd_vsdb(amd.raw_payload[:-1])
    if version < 3:
        with pytest.raises(ValueError, match="version 3"):
            hdmi.set_freesync_range(source, 48, 360)


def test_amd_v3_uses_extended_maximum_and_retains_metadata(lg_g4):
    raw = bytes.fromhex("1a 00 00 03 41 28 90 42 c0 11 22 33 44 68 f1")
    original = document(lg_g4, cta(encode_cta(3, raw)))
    amd = original.cta.amd_vsdb
    assert (amd.min_refresh_rate_hz, amd.max_refresh_rate_hz, amd.legacy_max_refresh_rate_hz) == (40, 360, 144)
    assert amd.replay_supported and amd.panel_type == 3
    assert amd.luminance_codes == [17, 34, 51, 68]
    assert hdmi.set_freesync_range(original, 40, 360).raw == original.raw
    expanded = hdmi.set_freesync_range(original, 48, 4095)
    assert expanded.cta.amd_vsdb.raw_payload == bytes.fromhex(
        "1a 00 00 03 41 30 ff 42 c0 11 22 33 44 ff f3 00 00 00 00 00 03"
    )
    assert expanded.cta.amd_vsdb.max_refresh_rate_hz == 4095
    assert hdmi.set_freesync_range(expanded, 40, 120).cta.amd_vsdb.max_refresh_rate_hz == 120


@pytest.mark.parametrize(("payload", "offset", "bit"), [(_V0, 3, 4), (_V1, 4, 1), (_V2, 4, 4)])
def test_dolby_edit_preserves_profile_specific_bytes(simple, payload, offset, bit):
    existing = hdmi.set_dolby_vision(simple, payload=payload)
    edited = hdmi.set_dolby_vision(existing, global_dimming=False)
    expected = bytearray(payload)
    expected[offset] &= ~bit
    assert edited.cta.dolby_vision_vsdb.raw_payload == expected
    assert hdmi.set_dolby_vision(edited, global_dimming=True).raw == existing.raw


def test_dolby_quantization_and_preservation(simple):
    v0 = hdmi.set_dolby_vision(simple, payload=_V0, target_min_pq=0xABC, target_max_pq=0xDEF)
    assert v0.cta.dolby_vision_vsdb.raw_payload[16:] == bytes.fromhex("cf ab de 42")
    with pytest.raises(ValueError, match="without PQ"):
        hdmi.set_dolby_vision(simple, payload=_V1, target_max_pq=2300)
    v2 = hdmi.set_dolby_vision(simple, payload=_V2 + b"\xca\xfe", target_min_pq=40, target_max_pq=2120)
    assert v2.cta.dolby_vision_vsdb.raw_payload == _V2[:4] + bytes.fromhex("15 0a") + _V2[6:] + b"\xca\xfe"
    with pytest.raises(ValueError, match="exactly"):
        hdmi.set_dolby_vision(v2, target_max_pq=2121)
    with pytest.raises(ValueError, match="Unsupported"):
        hdmi.set_dolby_vision(v2, payload=_V2[:9])
