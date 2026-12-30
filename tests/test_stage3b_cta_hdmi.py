"""Stage 3B Lane 2 regression tests for CTA audio, video, timings, VESA, and HDMI modifiers."""

from __future__ import annotations

import pytest

from edid_wizard.format import format_all_fields, format_speaker_allocation
from edid_wizard.layout import ExtensionSpaceError, checksum_block, cta_records, encode_cta, pack_cta
from edid_wizard.modifier import cta, hdmi
from edid_wizard.modifier._cta_video import (
    add_video_mode,
    check_reference,
    move_video_encoding,
    remove_video_mode,
    set_video_mode,
    set_y420_capability_map,
)
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.parser._common import SPEAKER_LAYOUTS
from edid_wizard.validation import validate_export

_HDMI = bytes.fromhex("03 0c 00 10 00")
_HF = bytes.fromhex("d8 5d c4 01 78 80 60")
_DV_V0 = bytes.fromhex("46 d0 00 07 12 34 56 34 67 89 56 ab cd 78 10 20 9a 01 f0 42")
_DV_V1 = bytes.fromhex("46 d0 00 28 15 06 01 80 70 88")
_DV_V2 = bytes.fromhex("46 d0 00 4b 05 92 48 5a a8 6b")


def _cta_block(*records: bytes, flags: int = 0) -> bytes:
    base = bytearray(128)
    base[:4] = bytes([2, 3, 4, flags])
    return pack_cta(checksum_block(base), records, flags=flags)


def _make_doc(base_edid: bytes, *extensions: bytes, revision: int = 4) -> EdidData:
    base = bytearray(base_edid[:128])
    base[19] = revision
    base[126] = len(extensions)
    return parse_edid(checksum_block(base) + b"".join(extensions))


def _base_bytes() -> bytes:
    base = bytearray(128)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[16:21] = bytes([1, 33, 1, 4, 0x80])
    base[35] = 0x20
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = (b"\0\0\0\x10" + bytes(14)) * 4
    return bytes(base)


def _doc(*extensions: bytes, revision: int = 4) -> EdidData:
    return _make_doc(_base_bytes(), *extensions, revision=revision)


# ---------------------------------------------------------------------------
# D2.1 / D2.8 / D2.4 / D2.32 / D2.36: CTA audio & format.py
# ---------------------------------------------------------------------------


def test_speaker_layouts_keep_wire_masks_and_support_new_presets():
    doc = _doc(_cta_block())
    for name, expected in (
        ("5.1", bytes.fromhex("07 08 00")),
        ("7.1", bytes.fromhex("0f 08 00")),
        ("legacy-5.1", bytes.fromhex("0f 00 00")),
        ("legacy-7.1", bytes.fromhex("4f 00 00")),
        ("linux-5.1", bytes.fromhex("0f 00 00")),
        ("linux-7.1", bytes.fromhex("4f 00 00")),
        ("annex-v-5.1", bytes.fromhex("07 08 00")),
        ("annex-v-7.1", bytes.fromhex("0f 08 00")),
    ):
        assert name in SPEAKER_LAYOUTS
        out = cta.set_speaker_allocation(doc, layout=name)
        assert out.cta.speaker_allocation.raw_payload == expected
        mask = int.from_bytes(expected, "little")
        formatted = format_speaker_allocation(out)["Speakers"]
        assert f"0x{mask:06X}" in formatted
        if mask in (0x0807, 0x080F):
            assert "Linux ASoC" in formatted


def test_add_audio_populates_all_zero_sadb_and_accepts_4_5_7_presets():
    zeroed = _doc(_cta_block(encode_cta(4, b"\x00\x00\x00")))
    out = cta.add_audio_format(zeroed, 1, 6, [48], bit_depths=[16], speaker_layout="linux-5.1")
    assert out.cta.speaker_allocation.raw_payload == bytes.fromhex("0f 00 00")
    cta.validate_audio_links(out)

    for channels, layout in ((4, "4.0"), (5, "5.0"), (7, "7.0")):
        added = cta.add_audio_format(_doc(_cta_block()), 1, channels, [48], bit_depths=[16], speaker_layout=layout)
        assert added.cta.speaker_allocation is not None
        cta.validate_audio_links(added)

    with pytest.raises(ValueError, match="9–32 channels|separately"):
        cta.add_audio_format(_doc(_cta_block()), 1, 3, [48], bit_depths=[16], speaker_layout="4.0")


def test_format_decodes_speaker_location_ids():
    # Room config with 1 active unnamed speaker at (0.5, 0.5, 0.5)
    room = encode_cta(7, bytes.fromhex("13 60 01 00 00 10 10 08"))
    loc = encode_cta(7, bytes.fromhex("14 60 1f 20 20 20"))
    doc = _doc(_cta_block(room, loc))
    rows = dict(format_all_fields(doc))
    assert "Speaker Location 1" in rows
    assert "Unnamed (coordinates required)" in rows["Speaker Location 1"]


def test_set_room_configuration_atomic_locations_and_clear():
    doc = _doc(_cta_block())
    locs = [(0, 0, True, None), (1, 1, True, (-0.5, 1.0, 0.25))]
    enabled = cta.set_room_configuration(
        doc, 1, maximum_dm=(16, 16, 8), display_position=(0.0, 0.0, 0.0), locations=locs,
    )
    assert enabled.cta.room_configuration.has_locations is True
    assert enabled.cta.room_configuration.speaker_count == 2
    assert len(enabled.cta.speaker_locations) == 2
    cta.validate_audio_links(enabled)

    updated = cta.set_room_configuration(
        enabled, 1, locations=[(0, 0, True, None)],
    )
    assert updated.cta.room_configuration.speaker_count == 1
    assert len(updated.cta.speaker_locations) == 1
    cta.validate_audio_links(updated)

    cleared = cta.set_room_configuration(updated, 1, clear_locations=True)
    assert cleared.cta.room_configuration.has_locations is False
    assert not cleared.cta.speaker_locations
    cta.validate_audio_links(cleared)


def test_set_hdmi_audio_clear_reserved_bits_and_neutral_errors():
    # Reserved bit 0x80 in header byte 0 and 0x80 in rates byte of descriptor.
    raw = encode_cta(7, bytes.fromhex("12 81 01 01 0b 84 05 0f 00 00 10"))
    doc = _doc(_cta_block(raw))
    with pytest.raises(ValueError) as exc_info:
        cta.set_hdmi_audio(doc, 1)
    msg = str(exc_info.value)
    assert "Record…" not in msg
    assert "byte offset" in msg
    assert "0x80" in msg
    assert "edit_record" in msg
    assert "Edit raw bytes" in msg

    cleaned = cta.set_hdmi_audio(doc, 2, clear_reserved_bits=True)
    assert cleaned.cta.hdmi_audio.max_streams == 2
    assert cleaned.cta.records[0].payload[1] == 0x01
    assert cleaned.cta.records[0].payload[5] == 0x04


def test_audio_validation_errors_avoid_hex_and_jargon():
    doc = _doc(_cta_block(encode_cta(1, bytes.fromhex("09 00 01"))))
    with pytest.raises(ValueError, match=r"slot 1 \(LPCM\)"):
        cta.validate_audio_links(doc)

    with pytest.raises(ValueError, match="MPEG-4 HE AAC"):
        cta.add_audio_format(_doc(_cta_block()), 15, 2, [48], format_code_extension=9)

    with pytest.raises(ValueError, match="AC-4.*leave channels unset/blank"):
        cta.add_audio_format(_doc(_cta_block()), 15, 2, [48], format_code_extension=12)

    room = encode_cta(7, bytes.fromhex("13 60 01 00 00"))
    with pytest.raises(ValueError, match="has_locations \\(SLD, Speaker Location Data flag\\)"):
        cta.validate_audio_links(_doc(_cta_block(room)))


# ---------------------------------------------------------------------------
# D2.7 / D2.22 / D2.23 / D2.38 / D2.45: CTA records & video
# ---------------------------------------------------------------------------


def test_insert_item_splits_full_vdb_and_adb_at_position_zero():
    vdb = encode_cta(2, bytes(range(1, 32)))
    doc = _doc(_cta_block(vdb, encode_cta(7, bytes.fromhex("0f 01"))))
    inserted = add_video_mode(doc, 97, position=0)
    assert [s.vic for s in inserted.cta.video_data_block] == [97, *range(1, 32)]
    assert inserted.cta.y420_capability_map.svd_indices == [1]

    sads = b"".join(bytes.fromhex("09 07 01") for _ in range(10))
    adb_doc = _doc(_cta_block(encode_cta(1, sads)))
    ac3 = cta.add_audio_format(adb_doc, 2, 6, [48], max_bitrate_kbps=640, position=0)
    assert len(ac3.cta.audio_data_block) == 11
    assert ac3.cta.audio_data_block[0].format_code == 2


def test_move_video_encoding_from_31_svd_vdb_preserves_vfpdb():
    vics = [*range(1, 31), 118]
    vdb = encode_cta(2, bytes(vics))
    y420_map = encode_cta(7, bytes.fromhex("0f 00 00 00 40"))  # bit 30 -> VIC 118
    vfpdb = encode_cta(7, bytes([0x0D, 118, 16]))
    doc = _doc(_cta_block(vdb, y420_map, vfpdb))
    moved = move_video_encoding(doc, 30, to_y420_only=True)
    assert 118 not in [s.vic for s in moved.cta.video_data_block]
    assert [s.vic for s in moved.cta.y420_video_data_block] == [118]
    assert moved.cta.video_preferences == [118, 16]
    assert moved.cta.y420_capability_map is None

    back = move_video_encoding(moved, 0, to_y420_only=False)
    assert 118 in [s.vic for s in back.cta.video_data_block]
    assert not back.cta.y420_video_data_block
    assert back.cta.video_preferences == [118, 16]


def test_set_y420_capability_map_ignores_partial_when_all_modes_true():
    doc = _doc(_cta_block(encode_cta(2, bytes([16, 95, 97]))))
    out = set_y420_capability_map(doc, [0, 2], all_modes=True)
    assert out.cta.y420_capability_map.all_modes is True
    assert out.cta.y420_capability_map.svd_indices == [0, 1, 2]


def test_set_video_mode_clears_inherited_native_flag_above_64():
    doc = _doc(_cta_block(encode_cta(2, bytes([0x90, 95]))))
    swapped = set_video_mode(doc, 0, vic=97)
    assert swapped.cta.video_data_block[0].vic == 97
    assert swapped.cta.video_data_block[0].native is False
    with pytest.raises(ValueError, match="native flag"):
        set_video_mode(doc, 0, vic=97, native=True)


def test_check_reference_error_includes_svr_namespace_legend():
    doc = _doc(_cta_block(encode_cta(2, bytes([16]))))
    with pytest.raises(ValueError, match="129–144.*145–160.*254"):
        check_reference(doc, 150)


# ---------------------------------------------------------------------------
# D2.5 / D2.11 / D2.21 / D2.27 / D2.28 / D2.37 / D2.44: HDR, Timings, VESA
# ---------------------------------------------------------------------------


def test_hdr_static_encoded_peak_format_and_per_field_clear():
    doc = _doc(_cta_block(encode_cta(7, bytes.fromhex("06 04 01"))))
    with pytest.raises(ValueError, match=r"9\.935 cd/m².*encoded peak of 993\.486"):
        cta.set_hdr_static(doc, max_luminance_cd_m2=1000, min_luminance_cd_m2=10)

    populated = cta.set_hdr_static(
        doc, eotf_pq=True, max_luminance_cd_m2=800, max_frame_avg_luminance_cd_m2=400, min_luminance_cd_m2=0.32,
    )
    cleared_min = cta.set_hdr_static(populated, clear_min_luminance=True)
    assert cleared_min.cta.hdr_static.max_luminance is not None
    assert cleared_min.cta.hdr_static.max_frame_avg_luminance is not None
    assert cleared_min.cta.hdr_static.min_luminance is None

    with_ictcp = cta.set_colorimetry(populated, ictcp=True)
    disabled = cta.set_hdr_static(with_ictcp, eotf_pq=False, eotf_hlg=False, clear_ictcp=True)
    assert disabled.cta.hdr_static.eotf_pq is False
    assert disabled.cta.colorimetry.ictcp is False
    validate_export(with_ictcp.raw, disabled.raw)


def test_cta_type7_dsc_passthrough_requires_allow_unassigned():
    doc = _doc(_cta_block())
    kw = dict(
        create=True, pixel_clock_khz=148500, h_active=1920, h_blank=280,
        h_front_porch=88, h_sync_width=44, v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
    )
    with pytest.raises(ValueError, match="allow_unassigned"):
        cta.set_cta_type7(doc, dsc_passthrough=True, **kw)
    draft = cta.set_cta_type7(doc, dsc_passthrough=True, allow_unassigned=True, **kw)
    assert draft.cta.records[0].payload[1] == 0x0A
    cleared = cta.set_cta_type7(draft, dsc_passthrough=False)
    assert cleared.cta.records[0].payload[1] == 0x02


def test_cta_type10_rejects_conflicting_formula_args_when_switching():
    doc = _doc(_cta_block())
    rb3 = cta.set_cta_type10(doc, width=1920, height=1080, refresh_hz=120, method="cvt-rb3", h_blank=80)
    with pytest.raises(ValueError, match="cvt-rb3"):
        cta.set_cta_type10(rb3, index=0, method="cvt-rb2", h_blank=80, early_vsync=True)
    rb2 = cta.set_cta_type10(rb3, index=0, method="cvt-rb2", video_optimized=True)
    assert rb2.cta.records[0].payload[2] & 7 == 2
    with pytest.raises(ValueError, match="cvt-rb2"):
        cta.set_cta_type10(rb2, index=0, method="cvt", video_optimized=True)
    cvt = cta.set_cta_type10(rb2, index=0, method="cvt")
    assert cvt.cta.records[0].payload[2] & 7 == 0


def test_cta_type8_reports_all_incompatible_dmts_and_type7_copy_inserts_sibling():
    doc = _doc(_cta_block())
    # DMT 1 (640x350@85, 64:35) and DMT 3 (720x400@85, 9:5) lack 2-byte Standard Timing pairs.
    with pytest.raises(ValueError, match=r"DMT 1.*DMT 3.*1-byte"):
        cta.set_cta_type8(doc, [1, 3], wide=True)

    t7_doc = cta.set_cta_type7(
        doc, create=True, pixel_clock_khz=148500, h_active=1920, h_blank=280,
        h_front_porch=88, h_sync_width=44, v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5,
    )
    copied = cta.move_cta_timing(t7_doc, 0, 0, 1, copy=True)
    assert len(cta_records(copied.cta.raw)) == 2


def test_display_transfer_updates_sole_curve_without_record_index():
    points = [6 + 30 * i for i in range(7)] + [1023]
    doc = cta.set_display_transfer(_doc(_cta_block()), 0, points)
    with pytest.raises(ValueError, match=r"only one transfer curve.*record_index=0"):
        cta.set_display_transfer(doc, 1, points)
    switched = cta.set_display_transfer(doc, 1, points, record_index=0)
    assert len(cta_records(switched.cta.raw)) == 1
    assert switched.cta.records[0].decoded.channel == 1


# ---------------------------------------------------------------------------
# D2.3 / D2.9 / D2.16 / D2.18 / D2.19 / D2.20 / D2.33 / D2.44: HDMI / FS / DV
# ---------------------------------------------------------------------------


def test_hdmi_tmds_scdb_vrr_dsc_and_3d_errors():
    doc = _doc(_cta_block(encode_cta(3, _HDMI), encode_cta(3, _HF)))
    with pytest.raises(ValueError, match=r"legacy ≤340.*345–600.*FRL 1.*FRL 2\+"):
        hdmi.set_max_tmds_character_rate(doc, 300)

    mapping = checksum_block(b"\xf0\x02\x02" + bytes(125))
    ext2 = _doc(mapping, _cta_block(encode_cta(3, _HDMI)), _cta_block(), revision=3).with_extension(2)
    with pytest.raises(ValueError, match=r"physical extension 1.*HF-EEODB.*HF-VSDB"):
        hdmi.add_hdmi_forum(ext2, scdb=True)

    with pytest.raises(ValueError, match=r"follows active mode.*\(0, 0\)"):
        hdmi.set_vrr_range(doc, 40, 75)

    with pytest.raises(ValueError, match="1=1 slices@340 MHz"):
        hdmi.set_dsc_max_slices(doc, 9)

    no_svds = _doc(_cta_block(encode_cta(3, _HDMI)))
    with pytest.raises(ValueError, match="No regular SVDs exist"):
        hdmi.set_hdmi_3d(no_svds, [(0, 0, 0)])
    with pytest.raises(ValueError, match="add_missing_tv=True"):
        hdmi.set_hdmi_vics(no_svds, [1])
    with pytest.raises(ValueError, match="HDMI 1|3840x2160p@30"):
        hdmi.set_hdmi_vics(no_svds, [5])


def test_hdmi_forum_atomic_coupled_edit():
    doc = _doc(_cta_block(encode_cta(3, _HDMI), encode_cta(3, _HF[:4] + bytes(3))))
    updated = hdmi.set_hdmi_forum_features(
        doc,
        scdc_present=True,
        max_frl_rate=6,
        max_tmds_character_rate_mhz=600,
        dsc_1p2=True,
        dsc_frl_rate=6,
        dsc_max_slices=4,
        dsc_max_chunk_kb=8,
        vrr_min_hz=48,
        vrr_max_hz=120,
    )
    hf = updated.cta.hf_vsdb
    assert (hf.max_frl_rate, hf.dsc_frl_rate, hf.dsc_max_slices_code, hf.dsc_max_chunk_kib) == (6, 6, 4, 8)
    assert (hf.vrr_min_hz, hf.vrr_max_hz, hf.dsc_1p2, hf.scdc_present) == (48, 120, True, True)

    lowered = hdmi.set_hdmi_forum_features(updated, max_frl_rate=4, dsc_frl_rate=4)
    assert (lowered.cta.hf_vsdb.max_frl_rate, lowered.cta.hf_vsdb.dsc_frl_rate) == (4, 4)


def test_hdmi_3d_mask_expansion_space_error_explains_workaround():
    # Fill CTA to 127 bytes with 17 regular SVDs + unmasked 3D common bitmap (multi=1).
    vdb = encode_cta(2, bytes(range(1, 18)))  # 18 bytes
    vsdb = encode_cta(3, _HDMI + bytes.fromhex("00 00 20 a0 02 00 01"))  # 13 bytes
    used = len(vdb) + len(vsdb)  # 31 bytes
    # Remaining 123 - 31 = 92 bytes -> pack vendor filler to hit exactly 123 bytes (127 with header).
    fill = encode_cta(3, b"\xaa\xbb\xcc" + bytes(27))
    fill_tail = encode_cta(3, b"\xaa\xbb\xcc" + bytes(26))
    assert used + 2 * len(fill) + len(fill_tail) == 123
    doc = _doc(_cta_block(vdb, vsdb, fill, fill, fill_tail))
    with pytest.raises(ExtensionSpaceError, match=r"3D_Multi_present.*2-byte 3D_MASK"):
        remove_video_mode(doc, 1)


def test_freesync_legacy_max_and_v1_to_v3_upgrade():
    v1 = hdmi.set_freesync_range(_doc(_cta_block()), 48, 144, version=1)
    v3 = hdmi.set_freesync_range(v1, 48, 280, version=3, upgrade_version=True)
    assert v3.cta.amd_vsdb.version == 3
    assert v3.cta.amd_vsdb.max_refresh_rate_hz == 280

    lower_legacy = hdmi.set_freesync_range(v3, 48, 144, legacy_max_hz=120)
    narrowed = hdmi.set_freesync_range(lower_legacy, 125, 144, legacy_max_hz=144)
    assert narrowed.cta.amd_vsdb.min_refresh_rate_hz == 125
    assert narrowed.cta.amd_vsdb.legacy_max_refresh_rate_hz == 144


def test_dolby_vision_nits_creation_and_v2_grid_error():
    v2 = hdmi.set_dolby_vision(_doc(_cta_block()), payload=_DV_V2)
    with pytest.raises(ValueError, match=r"2055–4070.*step 65.*2445.*2510"):
        hdmi.set_dolby_vision(v2, target_max_pq=2500)

    v1 = hdmi.set_dolby_vision(_doc(_cta_block()), payload=_DV_V1, target_min_nits=0.0, target_max_nits=1000.0)
    assert v1.cta.dolby_vision_vsdb.profile.target_max_nits == 1000.0

    created_v2 = hdmi.set_dolby_vision(
        _doc(_cta_block()), version=2, target_min_nits=0.005, target_max_nits=1000.0,
    )
    assert created_v2.cta.dolby_vision_vsdb.version == 2
    assert created_v2.cta.dolby_vision_vsdb.profile.target_max_pq is not None

    created_v0 = hdmi.set_dolby_vision(
        _doc(_cta_block()), version=0, target_min_nits=0.05, target_max_nits=1000.0,
    )
    assert created_v0.cta.dolby_vision_vsdb.version == 0
    assert created_v0.cta.dolby_vision_vsdb.raw_payload[:3] == _DV_V0[:3]


def test_step4b_move_video_encoding_blocks_hdmi_vic_alias():
    hdmi_with_vic1 = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44 20 00 20 01"))
    doc = _doc(_cta_block(encode_cta(2, bytes([95])), hdmi_with_vic1))
    with pytest.raises(ValueError, match="matching regular TV resolution"):
        move_video_encoding(doc, 0, to_y420_only=True)
