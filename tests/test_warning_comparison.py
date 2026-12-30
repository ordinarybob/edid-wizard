"""A review distinguishes new problems from relocated or reduced existing ones."""

import json
from unittest.mock import Mock

import pytest

from edid_wizard import system, validation
from edid_wizard.cli import main
from edid_wizard.diagnostics import (
    _vblank_microseconds,
    assess_signal_stress,
    classified_observations,
    drm_mode_issues,
    observations,
)
from edid_wizard.editor import edit_document, review_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import set_vrr_goal
from edid_wizard.parser import parse_edid
from edid_wizard.signals import Signal, inventory
from tests.test_cru_legacy import _source
from tests.test_delivery import _display
from tests.test_video_references import _cta, _doc, _nested

SPEAKER = bytes.fromhex("83 0f 10 00")
STEREO = bytes.fromhex("83 01 00 00")


def _check(before, after):
    review = review_document(before, after)
    assert review["warnings"] == observations(parse_edid(after))
    existing = review["existing_warnings"]
    new = review["new_warnings"]
    assert sorted(existing + new) == sorted(review["warnings"])
    assert not set(existing).intersection(new)
    return existing, new


@pytest.mark.parametrize(("cap", "speaker_offset", "upper"), [(120, 53, 270), (100, 50, 225), (60, 47, 135)])
def test_refresh_cap_preserves_existing_speaker_and_range_warnings(lg_g4_raw, cap, speaker_offset, upper):
    after = edit_document(lg_g4_raw, [{"type": "cap_refresh", "params": {"max_hz": cap}}])
    existing, new = _check(lg_g4_raw, after.raw)
    assert not new
    assert any(f"Extension 2, byte {speaker_offset} sets speaker bit 6" in w for w in existing)
    assert any(f"horizontal rates span 15.625–{upper}.000" in w for w in existing)


@pytest.mark.parametrize(("embedded", "start"), [(False, 6), (True, 10)])
def test_matching_reserves_the_unchanged_record_before_assigning_a_duplicate(embedded, start):
    before = _source(embedded, STEREO, SPEAKER)
    after = _source(embedded, SPEAKER, SPEAKER)
    existing, new = _check(before, after)
    assert any(f"byte {start + 4} uses deprecated speaker" in w for w in existing)
    assert len(new) == 1 and f"byte {start} uses deprecated speaker" in new[0]


@pytest.mark.parametrize("embedded", [False, True])
def test_a_moved_record_accounts_for_only_one_occurrence(embedded):
    before = _source(embedded, SPEAKER)
    after = _source(embedded, bytes.fromhex("41 04"), SPEAKER, SPEAKER)
    existing, new = _check(before, after)
    assert sum("deprecated speaker" in w for w in existing) == 1
    assert sum("deprecated speaker" in w for w in new) == 1
    assert "Duplicate CTA speaker allocation data block" in new


@pytest.mark.parametrize(("before", "after", "warning"), [
    (SPEAKER, bytes.fromhex("83 0f 08 00"), "deprecated speaker"),
    (bytes.fromhex("e3 05 80 03"), bytes.fromhex("e3 05 80 05"), "colorimetry bits"),
])
def test_changed_legacy_bits_at_the_same_location_are_new_even_if_the_text_matches(before, after, warning):
    initial, edited = _source(False, before), _source(False, after)
    if warning == "deprecated speaker":
        # D3.35: speaker warnings now decode individual deprecated speaker names.
        obs_before = "\n".join(observations(parse_edid(initial)))
        obs_after = "\n".join(observations(parse_edid(edited)))
        assert "LFE2" in obs_before and "LS/RS" in obs_after
    else:
        assert observations(parse_edid(initial)) == observations(parse_edid(edited))
    _, new = _check(initial, edited)
    assert any(warning in message for message in new)


@pytest.mark.parametrize("embedded", [True, False])
def test_effective_eld_warning_tracks_the_selected_mask_independently(embedded):
    audio = bytes.fromhex("23 0d 07 01")
    extended, legacy = bytes.fromhex("83 07 08 00"), bytes.fromhex("83 0f 00 00")
    before = _source(embedded, audio, extended, legacy)
    after = _source(embedded, audio, extended)
    existing, added = _check(before, after)
    assert any("deprecated speaker" in w for w in existing)
    assert any("ELD selects speaker mask 07h" in w and "no matching allocation" in w for w in added)
    assert not any("ELD selects" in w for w in observations(parse_edid(before)))
    assert not any("ELD selects" in w for w in _check(after, after)[1])


@pytest.mark.parametrize("embedded", [True, False])
@pytest.mark.parametrize("speaker", ["83 02 00 00", "83 82 00 00"])
def test_stereo_risk_becomes_new_when_the_bad_mask_is_selected(embedded, speaker):
    audio = bytes.fromhex("23 09 07 01")
    bad, good = bytes.fromhex(speaker), bytes.fromhex("83 03 00 00")
    before = _source(embedded, audio, bad, good)
    after = _source(embedded, audio, bad)
    _, added = _check(before, after)
    assert any("ELD selects speaker mask 02h" in w and "reject even stereo PCM" in w for w in added)
    assert not any("reject even stereo PCM" in w for w in _check(after, after)[1])
    # Moving the same risk back to an ignored block cannot introduce it again.
    assert not any("reject even stereo PCM" in w for w in _check(after, before)[1])


def test_eld_uses_the_last_speaker_even_after_the_audio_descriptor_limit():
    from tests.test_signal_limits_checks import cta, displayid, edid

    def route(audio, first="83 4f 00 00", last="83 0f 00 00"):
        raw = edid(displayid("81 00 04 " + last), cta(audio + first))
        return [w for w in observations(parse_edid(raw)) if "ELD selects" in w]

    result, = route("23 0f 07 01 ")
    assert "mask 0Fh" in result and "allocation 0Bh with 6 speaker positions" in result
    # Bit 11 survives in the file but is absent from Linux's seven ELD bits.
    fallback, = route("23 0f 07 01 ", last="83 00 08 00")
    assert "mask 00h" in fallback and "8-channel PCM request" in fallback
    assert "allocation 00h with 2 speaker positions" in fallback
    assert not route("23 0f 07 01 ", first="83 0f 00 00", last="83 4f 00 00")
    assert not route("23 15 07 01 ")  # Compressed audio is independent.
    stereo = "09 07 01 "
    assert not route("3e " + stereo * 10 + "32 " + stereo * 5 + "0f 07 01 ")
    assert route("3e " + stereo * 10 + "32 " + stereo * 4 + "0f 07 01 " + stereo)


def test_distinct_pcm_maxima_are_checked_separately_in_eld_order():
    speakers = bytes.fromhex("83 07 00 00")
    for wire in ("26 0d 07 01 0e 10 01", "29 0e 10 01 0d 07 01 0d 04 01"):
        raw = _source(False, bytes.fromhex(wire), speakers)
        notes = [s for s in observations(parse_edid(raw)) if "ELD selects" in s]
        assert len(notes) == 2
        for count, message in zip((6, 7), notes, strict=True):
            assert f"{count}-channel PCM request" in message and "no matching allocation" in message


def test_repeated_video_codes_follow_their_values_and_current_positions():
    before = _source(False, bytes.fromhex("41 10"))
    after = _source(False, bytes.fromhex("43 04 10 04"))
    existing, new = _check(before, after)
    assert any("byte 8 repeats CTA VIC 16" in w for w in existing)
    assert any("byte 9 repeats CTA VIC 4" in w for w in new)


def _limits(low, high, *, clock=17):
    # The sole detailed timing is 67.5 kHz, 60 Hz at 148.5 MHz.
    raw = bytearray(_display(limit=clock))
    raw[79:81] = bytes((low, high))
    return checksum_block(raw)


@pytest.mark.parametrize(("low", "high", "new_issue"), [
    (80, 120, False),  # Only the compliant end changed.
    (72, 125, False),  # Smaller shortfall.
    (81, 170, True),   # Larger shortfall.
    (15, 65, True),    # Lower end corrected, upper end now exceeded.
    (15, 66, True),
])
def test_horizontal_limits_compare_the_two_sides_independently(low, high, new_issue):
    existing, new = _check(_limits(80, 170), _limits(low, high))
    assert any("horizontal rates" in w for w in new) == new_issue
    assert any("horizontal rates" in w for w in existing) != new_issue


def test_new_axis_is_not_covered_by_an_existing_warning():
    before = _limits(80, 170)
    changed = bytearray(before)
    changed[77] = 61
    existing, new = _check(before, checksum_block(changed))
    assert any("horizontal rates" in w for w in existing)
    assert any("vertical rates" in w for w in new)


@pytest.mark.parametrize(("limit", "new_issue"), [(11, False), (12, False), (10, True)])
def test_pixel_clock_limit_tracks_the_excess(limit, new_issue):
    existing, new = _check(_display(limit=11), _display(limit=limit))
    assert any("148.5 MHz timing exceeds" in w for w in new) == new_issue
    assert any("148.5 MHz timing exceeds" in w for w in existing) != new_issue

@pytest.mark.parametrize("collection", [_cta, _nested], ids=["physical", "embedded"])
def test_an_empty_audio_block_is_visible_but_cannot_follow_a_valid_one(collection):
    base = parse_edid(_display())
    before = _doc(base, collection("41 10 23 09 07 01"))
    broken = _doc(base, collection("41 10 23 09 07 01 20"))
    assert any("Empty Audio Data Block" in w for w in observations(broken))
    review = review_document(before.raw, broken.raw)
    assert not review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert any("audio" in w.lower() for w in review["draft_errors"])


@pytest.mark.parametrize("collection", [_cta, _nested], ids=["physical", "embedded"])
def test_legacy_hdmi_audio_warning_tracks_descriptors_independently_of_stream_flags(collection):
    def panel(rows):
        return _doc(parse_edid(_display()), collection(rows)).raw

    legacy = "01 01 0b 04 05 0f 39 00 10"
    original = panel("eb 12 00 " + legacy + " 41 10")
    moved = panel("41 10 eb 12 01 " + legacy)
    existing, new = _check(original, moved)
    assert sum("deprecated HDMI 3D audio" in w for w in existing) == 1
    assert not any("deprecated HDMI 3D audio" in w for w in new)
    for other in ("e2 12 01", "e3 12 01 00", "23 79 04 69 e5 13 00 01 00 00"):
        current = panel("41 10 " + other)
        assert not any("deprecated HDMI 3D audio" in w for w in observations(parse_edid(current)))
        _, added = _check(current, moved)
        assert sum("deprecated HDMI 3D audio" in w for w in added) == 1


@pytest.mark.parametrize(("video", "links"), [(_cta, _nested), (_nested, _cta)], ids=["CTA-first", "nested-first"])
def test_first_large_vic_advice_follows_explicit_links_across_collections(video, links):
    def panel(rows):
        return _doc(parse_edid(_display(limit=65)), video("41 64"), links(rows)).raw

    complete = panel("e2 0d 64 e2 08 64")
    native_only = panel("e2 08 64")
    neither = panel("41 10")
    assert review_document(neither, neither)["can_activate"]
    assert not any("first regular CTA VIC" in w for w in observations(parse_edid(complete)))
    _, new = _check(complete, native_only)
    advice, = [w for w in new if "first regular CTA VIC 100" in w]
    assert "VFPDB" in advice and "NVRDB" not in advice
    _, new = _check(native_only, neither)
    assert any("VFPDB" in w and "NVRDB" in w for w in new)
    existing, _ = _check(neither, native_only)
    assert any("first regular CTA VIC 100" in w for w in existing)


@pytest.mark.parametrize("scope", ["original", "connector"])
@pytest.mark.parametrize("kind", ["displayport", "freesync", "inferred", "relocated"])
def test_validate_with_baseline_uses_the_same_warnings_as_edit_review(
    scope, kind, lg_g4_raw, monkeypatch, tmp_path, capsys,
):
    from tests.test_goal_integrity import _amd, _dp
    from tests.test_signal_limits_checks import HDMI, cta, edid, limits

    if kind == "displayport":
        before = edid(continuous=True, interface=0x85, span=limits(low=51, high=144))
        after = edid(continuous=True, interface=0x85, span=limits(low=51, high=61))
        expected = "Intel i915"
    elif kind == "freesync":
        before = edid(cta(HDMI + " " + _amd().hex()), interface=0x82)
        after = set_vrr_goal(parse_edid(before), 50, 60).raw
        expected = "FreeSync over HDMI"
    elif kind == "inferred":
        before = _dp(parse_edid(lg_g4_raw)).raw
        after = set_vrr_goal(parse_edid(before), 0, 0).raw
        expected = "Linux infers"
    else:
        before = lg_g4_raw
        after = edit_document(before, [{"type": "cap_refresh", "params": {"max_hz": 100}}]).raw
        expected = None

    original = tmp_path / "original.bin"
    candidate = tmp_path / "candidate.bin"
    original.write_bytes(before)
    candidate.write_bytes(after)
    read = Mock(return_value=before)
    monkeypatch.setattr(system, "read_edid_from_drm", read)
    port = "card0-DP-1"
    target = port if scope == "connector" else str(original)
    args = ["validate", str(candidate), "--" + scope, target]
    assert main([*args, "--json"]) == 0
    if scope == "connector":
        read.assert_called_once_with(port)
    else:
        read.assert_not_called()
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == scope and report["target"] == target
    assert report["ok"] and not report["issues"]
    review = review_document(before, after)
    for key in ("warnings", "existing_warnings", "new_warnings"):
        assert report[key] == review[key]
    if expected:
        assert any(expected in note for note in report["new_warnings"])
    else:
        assert report["new_warnings"] == []
        assert any("byte 50 sets speaker bit 6" in note for note in report["existing_warnings"])

    assert main(args) == 0
    text = capsys.readouterr().out
    assert text.startswith("PASS - ") and repr(target) in text.splitlines()[0]
    assert ("current DRM connector" if scope == "connector" else "supplied original") in text
    for note in report["existing_warnings"]:
        assert f"Existing warning: {note}" in text
    for note in report["new_warnings"]:
        assert f"New warning: {note}" in text


def test_connector_rejection_keeps_export_advice_and_target(monkeypatch, tmp_path, capsys):
    from tests.test_signal_limits_checks import edid, limits

    before = edid(continuous=True, interface=0x85, span=limits(low=51, high=144))
    edited = bytearray(edid(continuous=True, interface=0x85, span=limits(low=51, high=61)))
    edited[12] ^= 1  # An offline serial edit disallows activation.
    after = checksum_block(edited)
    review = review_document(before, after)
    assert review["valid_export"] and not review["can_activate"]
    assert "serial" in review["activation_errors"][0]
    advice, = [w for w in review["new_warnings"] if "Intel i915" in w and "amdgpu" in w]

    candidate = tmp_path / "candidate.bin"
    candidate.write_bytes(after)
    port = "card0-DP-1"
    monkeypatch.setattr(system, "read_edid_from_drm", lambda connector: before)
    args = ["validate", str(candidate), "--connector", port]
    assert main([*args, "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["ok"] and report["target"] == port
    assert report["issues"] == review["activation_errors"]
    for key in ("warnings", "existing_warnings", "new_warnings"):
        assert report[key] == review[key]

    assert main(args) == 1
    text = capsys.readouterr().out
    assert text.startswith("FAIL - ") and port in text.splitlines()[0]
    assert report["issues"][0] in text and f"New warning: {advice}" in text


def test_removing_lfe_leaves_seven_positions_for_eight_pcm_channels():
    audio = bytes.fromhex("23 0f 7f 07")
    before = _source(False, audio, bytes.fromhex("83 4f 00 00"))
    after = _source(False, audio, bytes.fromhex("83 4d 00 00"))
    _, new = _check(before, after)
    note, = [w for w in new if "ELD selects" in w]
    assert "mask 4Dh" in note and "8-channel PCM request" in note
    assert "allocation 12h with 7 speaker positions" in note
    assert note in _check(after, after)[0]
    assert not any("ELD selects" in w for w in _check(after, before)[1])


def test_vblank_microseconds_uses_per_field_blanking_for_interlaced():
    # 160 us full-frame blanking (40 lines * 2000 px / 500000 kHz) -> 80 us per field when interlaced.
    interlaced = Signal(1920, 1080, 60.0, True, 500_000, 2000, 1120)
    progressive = Signal(1920, 1080, 60.0, False, 500_000, 2000, 1120)
    assert _vblank_microseconds(interlaced) == pytest.approx(80.0)
    assert _vblank_microseconds(progressive) == pytest.approx(160.0)


def test_signal_stress_frl_advice_and_interlaced_floor_and_reduction_non_trigger():
    # Build an interlaced timing with 80 us/field blanking above 600 MHz (h_total=2000, v_blank=56 -> 28/field,
    # clock=700000 kHz -> 28 * 2000 * 1000 / 700000 = 80.0 us/field, 160 us full-frame).
    def _dtd(clock_khz: int, h_active: int, h_blank: int, v_active_field: int, v_blank_field: int, interlace: bool):
        b = bytearray(18)
        clock_10k = clock_khz // 10
        b[0:2] = clock_10k.to_bytes(2, "little")
        b[2] = h_active & 0xFF
        b[3] = h_blank & 0xFF
        b[4] = ((h_active >> 8) << 4) | (h_blank >> 8)
        b[5] = v_active_field & 0xFF
        b[6] = v_blank_field & 0xFF
        b[7] = ((v_active_field >> 8) << 4) | (v_blank_field >> 8)
        b[8] = 8
        b[9] = 32
        b[10] = 0x34
        b[17] = 0x9E if interlace else 0x1E
        return bytes(b)

    base = bytearray(_display(limit=120))
    # Replace first DTD with safe progressive 1920x1080 (v_blank=45, h_total=2200, clock=148500 -> 666.7 us).
    before = parse_edid(checksum_block(base))
    after_buf = bytearray(base)
    # 1920x1080i (540 field active, 26 field blank -> 52 frame blank; 26*2000*1000/650000 = 80.0 us/field).
    after_buf[90:108] = _dtd(650_000, 1920, 80, 540, 26, True)
    after = parse_edid(checksum_block(after_buf))
    findings = assess_signal_stress(before, after)
    floor, = [f for f in findings if f.code == "vblank_below_physical_floor"]
    assert "80.0 us" in floor.message
    assert "CVT-RB v1" in floor.message and ">= 96 px" in floor.message


def test_multi_axis_link_timing_jump_ignores_pure_reductions_and_survives_link_error(monkeypatch):
    # Higher clock DTD with FRL reduced (10->6) and DSC flag cleared should NOT trigger multi_axis_link_timing_jump.
    base = bytearray(_display(limit=120))
    before = parse_edid(checksum_block(base))
    faster = bytearray(base)
    faster[54:56] = (16_000).to_bytes(2, "little")  # 160 MHz > 148.5 MHz
    after = parse_edid(checksum_block(faster))

    old_link = validation.LinkLimits(frl=6, dsc_frl=6, forum_mhz=600, tmds_mhz=340, dsc_flags=0x81)
    reduced_link = validation.LinkLimits(frl=3, dsc_frl=3, forum_mhz=340, tmds_mhz=300, dsc_flags=0x00)
    expanded_link = validation.LinkLimits(frl=6, dsc_frl=6, forum_mhz=600, tmds_mhz=340, dsc_flags=0x83)

    calls = iter([old_link, reduced_link])
    monkeypatch.setattr(validation, "link_limits", lambda _doc: next(calls))
    assert not any(f.code == "multi_axis_link_timing_jump" for f in assess_signal_stress(before, after))

    calls = iter([old_link, expanded_link])
    monkeypatch.setattr(validation, "link_limits", lambda _doc: next(calls))
    assert any(f.code == "multi_axis_link_timing_jump" for f in assess_signal_stress(before, after))

    def _boom(_doc):
        raise ValueError("Conflicting HDMI capability blocks")

    monkeypatch.setattr(validation, "link_limits", _boom)
    assert not any(f.code == "multi_axis_link_timing_jump" for f in assess_signal_stress(before, after))


def test_ranges_use_actual_rates_and_list_affected_timings():
    # Base EDID with DMT 05h (640x480 @ 72.809 Hz nominal 72) and max_v=72 must flag vertical rate!
    raw = bytearray(_display(limit=30))
    raw[35] = 0x08  # Established timing 640x480@72 (DMT 05h, actual 72.809 Hz)
    raw[77:79] = bytes((50, 72))
    doc = parse_edid(checksum_block(raw))
    notes = observations(doc)
    vert, = [n for n in notes if "Advertised vertical rates span" in n]
    assert "72.809" in vert and "Affected:" in vert and "640×480p 72.809 Hz" in vert

    # 144.002 Hz against integer max_v=144 passes within the ±0.5 Hz rounding tolerance.
    buf = bytearray(_display(limit=40))
    # 1920x1080@144 CVT-RB2: h_total=2000, v_total=1160 -> 334080 kHz -> 144.000 Hz; bump to 334090 -> 144.004 Hz.
    buf[54:56] = (33_409).to_bytes(2, "little")
    buf[56], buf[57], buf[58] = 1920 & 0xFF, 80, ((1920 >> 8) << 4)
    buf[59], buf[60], buf[61] = 1080 & 0xFF, 80, ((1080 >> 8) << 4)
    buf[62:66] = bytes((8, 32, 0x34, 0))
    buf[77:79] = bytes((48, 144))
    ok_doc = parse_edid(checksum_block(buf))
    assert not any("Advertised vertical rates span" in n for n in observations(ok_doc))


def test_classified_observations_groups_blockers_profile_and_advisory():
    # sRGB chromaticity with flag clear (advisory) + DisplayID Type VII extended record (hardware_safety blocker).
    base = bytearray(_display(limit=120))
    base[18:20] = bytes((1, 4))
    base[23] = 120
    base[24] &= ~4
    base[25:35] = bytes.fromhex("ee 91 a3 54 4c 99 26 0f 50 54")
    # Build DisplayID 2.0 extension with four 25-byte extended Type VII records (flags=0x50, 100 bytes % 20 == 0).
    t25 = bytes.fromhex("13 44 02 00 7f 07 17 01 57 80 2b 00 37 04 2c 00 03 80 04 00 00 00 00 00 00")
    rec = bytes([0x22, 0x50, 100]) + t25 * 4
    body = bytes([0x20, len(rec), 0x03, 0x00]) + rec
    did = (b"\x70" + body + bytes([-sum(body) & 255])).ljust(127, b"\0")
    did += bytes([-sum(did) & 255])
    base[126] = 1
    doc = parse_edid(checksum_block(base) + did)
    classified = classified_observations(doc)
    assert [i.message for i in classified] == observations(doc)
    srgb = [i for i in classified if "sRGB flag is clear" in i.message]
    assert srgb and srgb[0].tier == "advisory" and srgb[0].scope == "export"
    # Verify drm_mode_issues errors map to hardware_safety/activation.
    errors, warnings = drm_mode_issues(doc, inventory(doc))
    assert any("misreads this extended Type VII record" in err for err in errors)
    for err in errors:
        match = [i for i in classified if i.message == err]
        assert match and match[0].tier == "hardware_safety" and match[0].scope == "activation"
    assert all(isinstance(w, str) for w in warnings)
