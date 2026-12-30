"""Synthetic CTA edits. Compare entire wire images without using the application's encoders."""

import pytest

from edid_wizard.diagnostics import _vic_wire_signals
from edid_wizard.editor import edit_document
from edid_wizard.modes import CTA_MODES, cta_avi_pr_codes, cta_timing_variants
from edid_wizard.modifier import cta, hdmi
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export


def _block(prefix):
    data = prefix.ljust(127, b"\0")
    assert len(data) == 127
    return data + bytes([-sum(data) & 255])


def _wire(records, flags=0):
    base = bytearray(127)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[16:24] = bytes.fromhex("01 21 01 04 a2 40 24 78")
    base[35] = 0x20
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = (b"\0\0\0\x10" + bytes(14)) * 4
    base[126] = 1
    db = bytes.fromhex(records)
    return _block(bytes(base)) + _block(bytes([2, 3, 4 + len(db), flags]) + db)


def _doc(records, flags=0):
    return parse_edid(_wire(records, flags))


VIDEO = "42 10 04 "
HDMI = "65 03 0c 00 10 00 "
SOUND = "23 09 07 07 "
TAIL = "65 ab cd ef 56 78 "


@pytest.mark.parametrize("vic,clocks,totals,fronts", [
    # DRM rounds at half the sample clock for double-clocked 240p.
    (8, (27000, 27028), (262, 263), (4, 5)),
    (13, (54000, 54054), (262, 263), (4, 5)),
    (23, (27000,), (312, 313, 314), (2, 3, 4)),
    (28, (54000,), (312, 313, 314), (2, 3, 4)),
])
def test_vic_porch_choices_preserve_timing_and_drm_clock_rounding(vic, clocks, totals, fronts):
    base = CTA_MODES[vic]
    alternatives = cta_timing_variants(vic)
    assert alternatives[0] == base
    assert tuple(m.v_total for m in alternatives) == totals
    assert tuple(m.v_front_porch for m in alternatives) == fronts
    assert all(m.v_back_porch == base.v_back_porch and m.pixel_clock_khz == clocks[0] for m in alternatives)
    signals = list(_vic_wire_signals(vic))
    assert [(s.pixel_clock_khz, s.v_total, s.sync[2]) for s in signals] == [
        (clock, total, front) for clock in clocks for total, front in zip(totals, fronts, strict=True)
    ]
    for signal in signals:
        assert signal.hz == signal.pixel_clock_khz * 1000 / (base.h_total * signal.v_total)
        assert signal.nominal_hz is None


@pytest.mark.parametrize("vic,width,sends", [
    (8, 1440, (2,)), (12, 2880, tuple(range(1, 11))), (14, 1440, (1, 2)),
    (16, 1920, (1,)), (27, 2880, tuple(range(1, 11))), (38, 2880, (1, 2, 4)),
])
def test_avi_repetition_choices_do_not_add_edid_modes(vic, width, sends):
    doc = cta.set_video_mode(_doc("41 01"), 0, vic=vic, native=True)
    descriptor, = doc.cta.video_data_block
    assert descriptor.vic == vic and descriptor.native
    codes = cta_avi_pr_codes(descriptor.vic)
    assert tuple(code + 1 for code in codes) == sends
    assert all(mode.width == width for mode in cta_timing_variants(descriptor.vic))
    assert doc.raw == _wire(f"41 {vic | 0x80:02x}")


@pytest.mark.parametrize("code", [0, 128, 136, 192, 220, 255])
def test_transmission_options_require_an_assigned_vic(code):
    # Decode the native flag first. Descriptor byte 136 means native VIC 8.
    with pytest.raises(KeyError):
        cta_timing_variants(code)
    with pytest.raises(KeyError):
        cta_avi_pr_codes(code)


def test_duplicate_vic_identity_and_slot_links_survive_distinct_removals():
    # Native and regular VIC 16 have the same preference target. Only slot two
    # has the 4:2:0 and side-by-side permissions. The final record is unrelated.
    vsdb = "6c 03 0c 00 10 00 00 44 20 80 02 "
    refs = "e3 0d 10 04 e2 08 10 "
    original = _wire("42 90 10 41 04 e2 0f 02 " + refs + vsdb + "18 60 " + TAIL)
    before = parse_edid(original)
    with pytest.raises(ValueError, match="occurs more than once"):
        cta.remove_video_mode(before, 16)
    first = cta.remove_video_mode(before, 16, record_index=0, index=0)
    assert first.raw == _wire("41 10 41 04 e2 0f 01 " + refs + vsdb + "08 60 " + TAIL)
    last = cta.remove_video_mode(first, 16)
    assert last.raw == _wire("41 04 e2 0d 04 6a 03 0c 00 10 00 00 44 20 00 00 " + TAIL)
    assert before.raw == original
    validate_draft(last.raw)


def test_padded_420_map_and_native_marker_survive_repeat_edits():
    src = _doc("42 90 04 e3 0f 01 00 e2 0e 61 " + TAIL)
    assert cta.set_y420_capability_map(src, [0]).raw == src.raw
    assert cta.set_video_mode(src, 0, vic=16, native=True).raw == src.raw
    assert cta.move_video_mode(src, 0, 0).raw == src.raw
    with pytest.raises(ValueError, match="already present"):
        cta.set_video_mode(src, 0, vic=97, native=False)
    with pytest.raises(ValueError, match="native VIC must be present"):
        cta.set_y420_video_modes(src, [97], native_vics=[4])
    with pytest.raises(ValueError, match="Duplicate SVD position"):
        cta.set_y420_capability_map(src, [1, 1])
    # D2.23: all_modes=True supersedes any leftover partial svd_indices list.
    assert cta.set_y420_capability_map(src, [1], all_modes=True).raw == cta.set_y420_capability_map(
        src, None, all_modes=True
    ).raw


def test_invalid_420_map_cannot_grant_a_new_mode_an_orphaned_bit():
    before = _wire(VIDEO + "e2 0f 04 " + TAIL)
    src = parse_edid(before)
    with pytest.raises(ValueError, match="outside the previous SVD list"):
        cta.add_video_mode(src, 31)
    assert src.raw == before


def test_native_dimensions_keep_their_units_until_explicitly_cleared():
    src = _doc(VIDEO + "e2 08 10 " + TAIL)
    sized = cta.set_native_video_resolution(src, 16, width_mm=620.5, height_mm=350.1)
    assert sized.raw == _wire(VIDEO + "e7 08 10 01 3d 18 ad 0d " + TAIL)
    alternate = cta.set_native_video_resolution(sized, 4)
    assert alternate.raw == _wire(VIDEO + "e7 08 04 01 3d 18 ad 0d " + TAIL)
    assert cta.set_native_video_resolution(alternate, 16, clear_size=True).raw == src.raw
    with pytest.raises(ValueError, match="separately"):
        cta.set_native_video_resolution(sized, 4, clear_size=True, width_mm=600, height_mm=320)
    with pytest.raises(ValueError, match="both native dimensions"):
        cta.set_native_video_resolution(sized, 4, width_mm=600)
    for width in (620.25, 6553.6):
        with pytest.raises(ValueError, match="16-bit"):
            cta.set_native_video_resolution(sized, 4, width_mm=width, height_mm=350)


def test_room_axes_and_signed_coordinates_round_trip():
    # Coordinate unit is 1/64. Distinguish -2 from the largest positive value.
    source = _doc(SOUND, 64)
    room = cta.set_room_configuration(
        source, 1, speaker_count=2, has_locations=True, maximum_dm=(8, 12, 18),
        display_position=(-2, 0, 127 / 64),
    )
    result = cta.set_speaker_locations(room, [(0, 0, True, (-1 / 64, 1 / 64, 1)), (1, 1, True, None)])
    assert result.raw == _wire(SOUND + "eb 13 e1 01 00 00 08 0c 12 80 00 7f e8 14 60 00 ff 01 40 21 01", 64)
    validate_draft(result.raw)
    decoded = parse_edid(result.raw).cta
    assert decoded.room_configuration.display_position == (-2, 0, 127 / 64)
    assert decoded.speaker_locations[0].position == (-1 / 64, 1 / 64, 1)
    with pytest.raises(ValueError, match="active speaker for a channel"):
        cta.set_speaker_locations(result, [(0, 0, True, None), (0, 1, True, None)])
    with pytest.raises(ValueError, match="speaker count"):
        cta.set_room_configuration(result, 1, has_locations=True)
    with pytest.raises(ValueError, match="requires coordinate maxima"):
        cta.set_room_configuration(result, 1, speaker_count=2, has_locations=True, display_position=(0, 0, 0))
    with pytest.raises(ValueError, match="three coordinate maxima"):
        cta.set_room_configuration(result, 1, maximum_dm=(8, 12))
    for coordinate in (2, -2.015625, 0.1):
        with pytest.raises(ValueError, match="multiples of 1/64"):
            cta.set_speaker_locations(result, [(0, 0, True, (0, 0, coordinate))])


@pytest.mark.parametrize(("wire", "message"), [
    ("e3 14 20 00", "single room configuration"),
    ("e5 13 40 01 00 00 e5 13 40 01 00 00", "single room configuration"),
    ("eb 13 c0 01 00 00 10 10 08 00 00 00", "display position requires speaker locations"),
    ("e5 13 60 01 00 00 e6 14 60 00 40 00 00", "three room maxima"),
])
def test_reject_incoherent_room_declarations(wire, message):
    with pytest.raises(ValueError, match=message):
        validate_draft(_wire(SOUND + wire, 64))


@pytest.mark.parametrize(("original", "repaired"), [
    ("e2 12 09", "e2 12 01"),
    ("e3 12 81 00", "e3 12 01 00"),
    ("e3 12 01 08", "e3 12 01 00"),
    ("eb 12 01 81 01 0b 04 05 0f 00 00 10", "eb 12 01 01 01 0b 04 05 0f 00 00 10"),
])
def test_hdmi_audio_reserved_header_requires_explicit_record_repair(original, repaired):
    prefix = VIDEO + HDMI + SOUND
    source = _doc(prefix + original + " " + TAIL, 64)
    assert cta.set_hdmi_audio(source, 2).raw == source.raw
    for entries in (None, []):
        with pytest.raises(ValueError, match="Reserved HDMI audio header bits.*Edit raw bytes"):
            cta.set_hdmi_audio(source, 1, descriptors=entries)
    params = {"index": 1, "action": "replace", "position": 3, "wire": repaired.replace(" ", "")}
    fixed = edit_document(source.raw, [{"type": "edit_record", "params": params}])
    assert fixed.raw == _wire(prefix + repaired + " " + TAIL, 64)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, source.raw)
        validate(source.raw, fixed.raw)


def test_hdmi_audio_maximum_record_preserves_legacy_count_until_clear():
    # Six independent four-byte descriptors fill the 31-byte CTA payload.
    src = _doc(VIDEO + HDMI + SOUND, 64)
    rows = [
        (1, 9, [48], 7), (1, 12, [96], 5), (1, 16, [192], 1),
        (1, 24, [44.1], 3), (1, 32, [88.2], 4), (9, 32, [176.4], 0),
    ]
    fields = dict(speaker_mask=0x1FFFBF, layout=3)
    full = cta.set_hdmi_audio(src, 4, non_mixed=True, descriptors=rows, **fields)
    body = "06 01 08 04 07 01 0b 10 05 01 0f 40 01 01 17 02 03 01 1f 08 04 09 1f 20 00 bf ff 1f 30"
    assert full.raw == _wire(VIDEO + HDMI + SOUND + "ff 12 07 " + body, 64)
    validate_draft(full.raw)
    fewer = cta.set_hdmi_audio(full, 2)
    assert fewer.raw == _wire(VIDEO + HDMI + SOUND + "ff 12 01 " + body, 64)
    cleared = cta.set_hdmi_audio(fewer, 2, descriptors=[])
    assert cleared.raw == _wire(VIDEO + HDMI + SOUND + "e3 12 01 00", 64)
    assert cta.set_hdmi_audio(src, 2).raw == _wire(VIDEO + HDMI + SOUND + "e2 12 01", 64)
    with pytest.raises(ValueError, match="descriptor count"):
        cta.set_hdmi_audio(full, 4, descriptors=rows + [rows[0]], **fields)
    with pytest.raises(ValueError, match="more than one stream"):
        cta.set_hdmi_audio(full, 1, non_mixed=True)
    with pytest.raises(ValueError, match="require HDMI audio descriptors"):
        cta.set_hdmi_audio(full, 2, descriptors=[], **fields)


def test_codec_change_cannot_reinterpret_the_third_sad_byte():
    # A 640 kb/s AC-3 byte must not become a sample size, profile or codec flag.
    src = _doc(VIDEO + "23 15 04 50 " + TAIL, 64)
    pcm = cta.set_audio_format(src, 0, format_code=1, channels=2, bit_depths=[16, 24])
    assert pcm.raw == _wire(VIDEO + "23 09 04 05 " + TAIL, 64)
    assert cta.set_audio_format(pcm, 0, format_code=2, channels=6, max_bitrate_kbps=640).raw == src.raw
    for params, field in (({"bit_depths": [16]}, "bit_depths"), ({"profile": 2}, "profile"),
                          ({"level": 1}, "level"), ({"format_flags": 1}, "format_flags"),
                          ({"format_code_extension": 11}, "format_code_extension")):
        with pytest.raises(ValueError, match=field):
            cta.set_audio_format(src, 0, **params)
    with pytest.raises(ValueError, match="No Audio Data Block"):
        cta.remove_audio_format(cta.remove_audio_format(src, 0), 0)


def test_hdmi_latency_endpoints_and_video_tail_survive_reversible_edit():
    src = _doc("43 10 04 5f 6b 03 0c 00 20 00 00 44 20 00 20 01 " + TAIL)
    assert hdmi.set_hdmi_latency(src, include=False).raw == src.raw
    timed = hdmi.set_hdmi_latency(
        src, video_ms=0, audio_ms=500, interlaced_video_supported=False, interlaced_audio_ms=2,
    )
    assert timed.raw == _wire("43 10 04 5f 6f 03 0c 00 20 00 00 44 e0 01 fb ff 02 00 20 01 " + TAIL)
    assert hdmi.set_hdmi_latency(timed, include=False).raw == src.raw
    with pytest.raises(ValueError, match="remove latency fields"):
        hdmi.set_hdmi_latency(timed, include=False, video_ms=10)
    with pytest.raises(ValueError, match="remove interlaced latency"):
        hdmi.set_hdmi_latency(timed, include_interlaced=False, interlaced_audio_ms=2)


def test_reordering_preserves_global_unmasked_3d_and_video_preferences():
    src = _doc("43 10 04 1f 6c 03 0c 00 10 00 00 44 20 a0 02 00 41 e3 0d 10 1f")
    moved = cta.move_video_mode(src, 2, 0)
    assert moved.raw == _wire("43 1f 10 04 6c 03 0c 00 10 00 00 44 20 a0 02 00 41 e3 0d 10 1f")
    assert cta.move_video_mode(moved, 0, 2).raw == src.raw
    assert hdmi.set_hdmi_vics(_doc(VIDEO + HDMI), []).raw == _wire(VIDEO + HDMI)


def test_3d_payload_must_fit_both_length_fields_without_truncation():
    video = "50 " + bytes(range(1, 17)).hex() + " "
    src = _doc(video + HDMI + TAIL)
    entries = [(i, 8, 6) for i in range(16)]
    limit = hdmi.set_hdmi_3d(src, entries[:10] + [(10, 6, 0)])
    body = "7f 03 0c 00 10 00 00 00 20 80 15 08 60 18 60 28 60 38 60 48 60 58 60 68 60 78 60 88 60 98 60 a6 "
    assert limit.raw == _wire(video + body + TAIL)
    with pytest.raises(ValueError, match="31 payload bytes"):
        hdmi.set_hdmi_3d(src, entries[:11])
    with pytest.raises(ValueError, match="encoded length"):
        hdmi.set_hdmi_3d(src, entries)
    with pytest.raises(ValueError, match="disabling 3D"):
        hdmi.set_hdmi_3d(src, entries[:1], enabled=False)
    with pytest.raises(ValueError, match="Reserved bit"):
        hdmi.set_hdmi_3d(src, [], structures_all=0x0080)
    with pytest.raises(ValueError, match="mask needs common structures"):
        hdmi.set_hdmi_3d(src, [], mask=1)
    assert src.raw == _wire(video + HDMI + TAIL)


def test_duplicate_or_malformed_cec_update_aborts_the_plan():
    original = _wire(VIDEO + TAIL)
    plan = [{"type": "add_hdmi_support", "params": {"address": "2.1.0.0"}}]
    after = edit_document(original, plan)
    assert after.raw == _wire(VIDEO + TAIL + "65 03 0c 00 21 00")
    with pytest.raises(ValueError, match="Operation 2: HDMI VSDB already exists"):
        edit_document(original, plan * 2)
    with pytest.raises(ValueError, match="Physical address components"):
        hdmi.set_hdmi_physical_address(after, "2.G.0.0")
    with pytest.raises(ValueError, match="VSDB not found"):
        hdmi.set_hdmi_physical_address(parse_edid(original), "2.1.0.0")
    assert original == _wire(VIDEO + TAIL)


def _type_x(*rates):
    # CTA Type X, six-byte CVT-RB2 descriptors for 1920 x 1080.
    return f"{0xe2 + len(rates) * 6:02x} 2a 00 " + "".join(f"02 7f 07 37 04 {hz - 1:02x} " for hz in rates)


def test_type_x_ordinal_16_can_move_inward_but_not_past_the_svr_limit():
    first = (_type_x(24, 25, 30, 48) + _type_x(50, 60, 72, 75)
             + _type_x(85, 90, 100, 120) + _type_x(125, 144))
    # Slots 15, 16 and 17 point to different rates. SVR A0h denotes slot 16 (165 Hz).
    original = _wire(first + _type_x(150, 165, 200) + "e2 0d a0")
    src = parse_edid(original)
    validate_draft(original)
    with pytest.raises(ValueError, match="beyond the first 16"):
        cta.move_cta_timing(src, 4, 1, 2)
    assert src.raw == original
    moved = cta.move_cta_timing(src, 4, 1, 0)
    assert moved.raw == _wire(first + _type_x(165, 150, 200) + "e2 0d 9f")
    assert cta.move_cta_timing(moved, 4, 0, 1).raw == original
    orphan = _doc(_type_x(60, 120) + "e2 0d 93")
    with pytest.raises(ValueError, match="past the old CTA timing list"):
        cta.remove_cta_timing(orphan, 0, 0)


def test_narrow_freesync_v3_keeps_legacy_ceiling_and_panel_bytes():
    # Extended maximum 360 Hz, with 144 Hz for legacy readers.
    prefix = VIDEO + "6f 1a 00 00 03 41 30 "
    metadata = "42 c0 11 22 33 44 "
    original = _wire(prefix + "90 " + metadata + "68 f1 " + TAIL)
    src = parse_edid(original)
    reduced = hdmi.set_freesync_range(src, 48, 320)
    assert reduced.raw == _wire(prefix + "90 " + metadata + "40 f1 " + TAIL)
    assert hdmi.set_freesync_range(reduced, 48, 120).raw == _wire(prefix + "78 " + metadata + "78 f0 " + TAIL)
    with pytest.raises(ValueError, match="change its version"):
        hdmi.set_freesync_range(src, 48, 120, version=2)
    assert src.raw == original


def test_dolby_v0_shared_pq_nibbles_and_inverted_range():
    # Two 12-bit PQ codes share one byte. Preserve the sibling nibble and
    # the display-management revision at the end of the profile.
    profile = VIDEO + "f5 01 46 d0 00 07 12 34 56 34 67 89 56 ab cd 78 10 20 "
    original = _wire(profile + "ce 12 cd 42 " + TAIL)
    src = parse_edid(original)
    changed = hdmi.set_dolby_vision(src, target_min_pq=0x12D)
    assert changed.raw == _wire(profile + "de 12 cd 42 " + TAIL)
    with pytest.raises(ValueError, match="minimum PQ exceeds maximum"):
        hdmi.set_dolby_vision(src, target_min_pq=0xCDF)
    with pytest.raises(ValueError, match="complete Dolby Vision payload"):
        hdmi.set_dolby_vision(_doc(VIDEO), target_max_pq=0xCDE)
    assert src.raw == original
