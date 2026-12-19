"""A review distinguishes new problems from relocated or reduced existing ones."""

import pytest

from edid_wizard.diagnostics import observations
from edid_wizard.editor import edit_document, review_document
from edid_wizard.layout import checksum_block
from edid_wizard.parser import parse_edid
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
    assert observations(parse_edid(initial)) == observations(parse_edid(edited))
    _, new = _check(initial, edited)
    assert any(warning in message for message in new)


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
