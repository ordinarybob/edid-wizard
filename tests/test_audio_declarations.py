"""Regression tests for CTA-861.7 room and HDMI audio declarations."""

import pytest

from edid_wizard import cli
from edid_wizard.modifier.cta import set_audio_format, set_room_configuration, set_speaker_locations
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_cta_auxiliary import _edid
from tests.test_delivery import _display
from tests.test_signal_limits_checks import block, displayid, edid
from tests.test_video_references import _cta, _doc, _nested

PAIR = "23 79 04 69 e5 13 61 01 00 00 "
LOCATED = "23 79 04 69 e8 13 61 01 00 00 10 10 08 "


@pytest.mark.parametrize(("both", "one", "clear", "nested"), [
    ("26", "24", "frame_length_960", False),
    ("2e", "2a", "frame_length_1024", True),
    ("37", "33", "frame_length_1024", False),
    ("47", "45", "frame_length_960", True),
    ("57", "53", "frame_length_1024", False),
])
def test_aac_frame_lengths_can_be_narrowed_independently(both, one, clear, nested):
    base = parse_edid(_display())
    original = _edid(base, f"23 79 04 {both}", nested=nested)
    edited = set_audio_format(original, 0, codec_flags={clear: False})
    assert edited.raw == _edid(base, f"23 79 04 {one}", nested=nested).raw
    validate_candidate(original.raw, edited.raw)
    with pytest.raises(ValueError, match="Audio format 15"):
        validate_candidate(edited.raw, original.raw)


@pytest.mark.parametrize(("before", "after"), [
    ("23 79 04 37", "23 79 04 36"),  # System H
    ("23 79 04 47", "23 79 04 44"),  # Explicit MPEG Surround, even when dropping a frame length
    ("23 79 04 56", "23 79 04 55"),  # Enabling explicit MPEG Surround
    ("23 79 04 26", "23 79 04 20"),  # Neither length specified
    ("23 78 04 66", "23 78 04 64"),  # AC-4 has its own codec byte
    ("26 79 04 26 79 02 24", "23 79 06 24"),  # No combining rates across alternatives
])
def test_aac_frame_length_exception_requires_one_compatible_profile(before, after):
    base = parse_edid(_display())
    source, candidate = _edid(base, before), _edid(base, after)
    validate_export(source.raw, candidate.raw)
    with pytest.raises(ValueError, match="Audio format 15"):
        validate_candidate(source.raw, candidate.raw)


def _new_issue(source, edited, reason):
    validate_draft(edited.raw)
    for check in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match=reason):
            check(source.raw, edited.raw)
        check(edited.raw, edited.raw)  # Legacy records remain inspectable and movable.


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("wire,reason", [
    ("e5 14 a0 00 21 01", "Reserved speaker location bits"),
    ("e5 14 20 00 21 21", "Reserved speaker location bits"),
    ("e5 14 20 00 21 1c", "Reserved speaker ID 28"),
    ("e5 14 20 00 21 1d", "Reserved speaker ID 29"),
    ("e5 14 20 00 21 1e", "Reserved speaker ID 30"),
    ("e5 14 20 00 21 1f", "requires coordinates"),
    ("e5 14 20 00 21 00", "must be unique"),
    ("e7 14 20 00 21 01 02 00", "must be unique"),
])
def test_location_id_and_reserved_bit_rules(lg_g4, nested, wire, reason):
    source = _edid(lg_g4, PAIR + "e5 14 20 00 21 01", nested=nested)
    _new_issue(source, _edid(lg_g4, PAIR + wire, nested=nested), reason)


@pytest.mark.parametrize("sid", [28, 29, 30, 31])
def test_typed_locations_require_named_id_or_coordinates(lg_g4, sid):
    source = _edid(lg_g4)
    with pytest.raises(ValueError, match="speaker ID|requires coordinates"):
        set_speaker_locations(source, [(0, sid, True, None)])


@pytest.mark.parametrize("nested", [False, True])
def test_speaker_locations_preserve_inherited_rows_on_reorder_and_edit(lg_g4, nested):
    # The five-byte row has reserved bits in both headers. The other row uses a reserved ID.
    source = _edid(lg_g4, LOCATED + "e8 14 e0 80 c0 00 40 21 1c", nested=nested)
    left = (0, 0, True, (-1, 0, 1))
    unknown = (1, 28, True, None)
    assert set_speaker_locations(source, [left, unknown]) is source
    moved = set_speaker_locations(source, [unknown, left])
    assert moved.raw == _edid(lg_g4, LOCATED + "e8 14 21 1c e0 80 c0 00 40", nested=nested).raw
    validate_candidate(source.raw, moved.raw)
    # Repair either descriptor independently, without rewriting the other one.
    repaired = set_speaker_locations(moved, [(1, 1, True, None), left])
    assert repaired.raw == _edid(lg_g4, LOCATED + "e8 14 21 01 e0 80 c0 00 40", nested=nested).raw
    validate_export(source.raw, repaired.raw)
    changed = set_speaker_locations(source, [(0, 0, True, None), unknown])
    assert changed.raw == _edid(lg_g4, LOCATED + "e5 14 20 00 21 1c", nested=nested).raw
    validate_export(source.raw, changed.raw)


def test_speaker_locations_cannot_duplicate_or_change_an_inherited_id(lg_g4):
    source = _edid(lg_g4, LOCATED + "ea 14 20 00 21 01 42 1e 00 00 40")
    unknown = (2, 30, False, (0, 0, 1))
    pair = [(0, 0, True, None), (1, 1, True, None)]
    assert set_speaker_locations(source, [*pair, unknown]) is source
    for rows in ([unknown, unknown], [(3, 30, False, (0, 0, 1))], [(2, 30, False, (0, 1, 1))]):
        with pytest.raises(ValueError, match="Reserved speaker ID 30"):
            set_speaker_locations(source, [*pair, *rows])
    cleaned = set_speaker_locations(source, pair)
    validate_candidate(source.raw, cleaned.raw)
    with pytest.raises(ValueError, match="Reserved speaker ID 30"):
        set_speaker_locations(cleaned, [*pair, unknown])


def test_inactive_speaker_twins_keep_distinct_reserved_bits(lg_g4):
    source = _edid(lg_g4, LOCATED + "ef 14 20 00 21 01 42 01 01 02 03 c2 01 01 02 03")
    pair = [(0, 0, True, None), (1, 1, True, None)]
    point = (1 / 64, 2 / 64, 3 / 64)
    twin, edited = (2, 1, False, point), (3, 1, False, point)
    validate_candidate(source.raw, source.raw)
    assert set_speaker_locations(source, [*pair, twin, twin]) is source
    kept = set_speaker_locations(source, [*pair, edited, twin])
    assert kept.raw == _edid(lg_g4, LOCATED + "ef 14 20 00 21 01 43 01 01 02 03 c2 01 01 02 03").raw
    validate_candidate(source.raw, kept.raw)
    # Recreating the first twin must leave the second descriptor untouched.
    assert set_speaker_locations(kept, [*pair, twin, twin]).raw == source.raw
    moved = set_speaker_locations(source, [twin, pair[0], twin, pair[1]])
    assert moved.raw == _edid(lg_g4, LOCATED + "ef 14 c2 01 01 02 03 20 00 42 01 01 02 03 21 01").raw
    with pytest.raises(ValueError, match="different reserved bits"):
        set_speaker_locations(source, [*pair, twin])
    assert set_speaker_locations(source, pair).raw == _edid(lg_g4, LOCATED + "e5 14 20 00 21 01").raw


def test_truncated_speaker_list_can_be_replaced(lg_g4):
    source = _edid(lg_g4, PAIR + "e5 14 20 00 61 01")
    repaired = set_speaker_locations(source, [(0, 0, True, None), (1, 1, True, None)])
    assert repaired.raw == _edid(lg_g4, PAIR + "e5 14 20 00 21 01").raw
    validate_candidate(repaired.raw, repaired.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_room_edits_retain_only_existing_reserved_speaker_bits(lg_g4, nested):
    source = _edid(lg_g4, "23 79 04 69 e8 13 00 01 00 88 10 10 08", nested=nested)
    resized = set_room_configuration(source, 0x880001, maximum_dm=(16, 18, 8))
    assert resized.raw == _edid(lg_g4, "23 79 04 69 e8 13 00 01 00 88 10 12 08", nested=nested).raw
    validate_candidate(source.raw, resized.raw)
    narrowed = set_room_configuration(source, 0x80001)
    assert narrowed.raw == _edid(lg_g4, "23 79 04 69 e5 13 00 01 00 08", nested=nested).raw
    validate_candidate(source.raw, narrowed.raw)
    with pytest.raises(ValueError, match="reserved Room Configuration"):
        set_room_configuration(source, 0x980001)
    with pytest.raises(ValueError, match="reserved Room Configuration"):
        set_room_configuration(narrowed, 0x880001)


def test_shared_ids_depend_on_coordinates_across_speaker_location_blocks(lg_g4):
    room = _cta(LOCATED + "e6 14 60 1f c0 40 00")
    distinct = _doc(lg_g4, room, _nested("e6 14 61 1f 40 40 00"))
    repeated = _doc(lg_g4, room, _nested("e6 14 61 1f c0 40 00"))
    _new_issue(distinct, repeated, "cannot share coordinates")
    inactive = _doc(lg_g4, room, _nested("eb 14 61 1f 40 40 00 41 1f c0 40 00"))
    validate_candidate(distinct.raw, inactive.raw)
    # A named speaker can share its ID with a located speaker.
    mixed = _edid(lg_g4, LOCATED + "e8 14 20 02 61 02 40 40 00")
    validate_export(distinct.raw, mixed.raw)
    named = _cta(PAIR + "e3 14 20 01")
    _new_issue(distinct, _doc(lg_g4, named, _nested("e3 14 21 01")), "must be unique")


@pytest.mark.parametrize("prefix,mask,reason", [
    ("83 01 00 ", "10", "Reserved Speaker Allocation"),
    ("23 79 04 69 e5 13 00 01 00 ", "08", "Reserved Room Configuration"),
])
def test_only_new_reserved_speaker_bits_block_delivery(lg_g4, prefix, mask, reason):
    _new_issue(_edid(lg_g4, prefix + "00"), _edid(lg_g4, prefix + mask), reason)
    validate_candidate(_edid(lg_g4, prefix + "f0").raw, _edid(lg_g4, prefix + "10").raw)


@pytest.mark.parametrize("nested", [False, True])
def test_active_locations_do_not_override_a_larger_room_mask(lg_g4, nested):
    # Two active positions, four advertised channels (FL/FR, LFE, FC).
    full = _edid(lg_g4, "83 07 00 00 23 7b 04 69 e5 13 61 07 00 00 e5 14 20 00 21 01", nested=nested)
    short = set_audio_format(full, 0, channels=2)
    _new_issue(full, short, "requires 4 channels")
    stereo = set_room_configuration(short, 1, speaker_count=2, has_locations=True)
    validate_candidate(full.raw, stereo.raw)
    _new_issue(stereo, short, "requires 4 channels")


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("first,last,reason", [
    ("83 01 00 00", "83 0f 00 00", "speaker allocation in the first block"),
    ("83 01 00 00", "83 01 08 00", "speaker allocation in the first block"),
    ("e2 12 01", "e2 12 03", "HDMI audio streams"),
])
def test_later_duplicate_cannot_authorize_a_wider_first_block(lg_g4, nested, first, last, reason):
    original = _edid(lg_g4, first + " " + last, nested=nested)
    narrow = _edid(lg_g4, first, nested=nested)
    wide = _edid(lg_g4, last, nested=nested)
    validate_candidate(original.raw, original.raw)
    validate_candidate(original.raw, narrow.raw)
    validate_export(original.raw, wide.raw)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(original.raw, wide.raw)


@pytest.mark.parametrize("audio,reason", [
    ("23 0d 04 01", "Multichannel LPCM requires"),
    ("23 4d 02 00", "One Bit Audio requires"),
    ("23 7b 04 69 e5 13 00 07 00 00", "Multichannel LPCM requires"),
])
@pytest.mark.parametrize("nested", [False, True])
def test_duplicate_must_not_hide_an_empty_first_allocation(lg_g4, audio, reason, nested):
    def document(first, last="0f 00 00"):
        return _edid(lg_g4, f"{audio} 83 {first} 83 {last}", video_input=0x82, nested=nested)

    intact = document("0f 00 00")
    _new_issue(intact, document("00 00 00"), reason)
    # A pre-existing empty allocation does not prevent narrowing a duplicate.
    validate_candidate(document("00 00 00").raw, document("00 00 00", "01 00 00").raw)
    # An empty ELD byte does not mean the three-byte SADB is empty.
    validate_candidate(document("0f 00 00", "0f 08 00").raw, document("0f 00 00", "00 08 00").raw)
    # Legacy bit 19 and reserved bits alone do not identify a usable position.
    _new_issue(document("0f 00 18"), document("00 00 18"), reason)
    validate_candidate(document("0f 08 00").raw, document("00 08 00").raw)


@pytest.mark.parametrize("audio", ["23 0d 04 01", "23 4d 02 00", "23 7b 04 69 e5 13 00 07 00 00"])
def test_activation_needs_the_first_linux_speaker_allocation(lg_g4, audio):
    base = _edid(lg_g4, video_input=0x82)
    embedded = _nested("83 0f 00 00")
    original = _doc(base, embedded, _cta(audio + " 83 0f 00 00"))
    emptied = _doc(base, embedded, _cta(audio + " 83 00 00 00"))
    # CTA sees the embedded block first. Linux sees the physical block first.
    validate_export(original.raw, emptied.raw)
    validate_candidate(emptied.raw, emptied.raw)
    with pytest.raises(ValueError, match="first Linux block"):
        validate_candidate(original.raw, emptied.raw)


@pytest.mark.parametrize("audio,interface", [("23 09 04 01", 0x82), ("23 4d 02 00", 0x85)])
def test_first_allocation_can_be_empty_without_a_multichannel_dependency(lg_g4, audio, interface):
    source = _edid(lg_g4, f"{audio} 83 0f 00 00 83 0f 00 00", video_input=interface)
    edited = _edid(lg_g4, f"{audio} 83 00 00 00 83 0f 00 00", video_input=interface)
    validate_candidate(source.raw, edited.raw)


def test_linux_reads_physical_speaker_allocation_before_embedded_records(lg_g4):
    wide = _nested("83 0f 00 00")
    original = _doc(lg_g4, wide, _cta("83 01 00 00"))
    # Document-first and Linux ELD stay unchanged. DRM's first block would gain bits.
    with pytest.raises(ValueError, match="speaker allocation in the first Linux block"):
        validate_candidate(original.raw, _doc(lg_g4, wide).raw)


@pytest.mark.parametrize("wide", ["83 0f 00 00", "83 01 08 00"])
def test_linux_eld_uses_only_the_low_byte_of_the_last_speaker_record(lg_g4, wide):
    physical = _cta(wide)
    original = _doc(lg_g4, _nested(wide, "83 01 00 00"), physical)
    removed = _doc(lg_g4, _nested(wide), physical)
    validate_candidate(original.raw, original.raw)
    validate_export(original.raw, removed.raw)
    if wide == "83 0f 00 00":
        with pytest.raises(ValueError, match="speaker allocation in Linux ELD"):
            validate_candidate(original.raw, removed.raw)
    else:
        validate_candidate(original.raw, removed.raw)


_HDMI_AUDIO_CASES = [
    ("23 4d 02 00", "83 0f 00 00", "One Bit Audio requires"),
    ("23 79 04 69", "e5 13 00 01 00 00", "LPCM 3D audio requires"),
]


@pytest.mark.parametrize("interface,vsdb", [(0x82, ""), (0x83, ""), (0x80, "65 03 0c 00 10 00 ")])
@pytest.mark.parametrize("audio,extra,reason", _HDMI_AUDIO_CASES)
def test_hdmi_audio_dependencies_are_interface_specific(lg_g4, interface, vsdb, audio, extra, reason):
    bare = _edid(lg_g4, vsdb, video_input=interface)
    new = _edid(lg_g4, vsdb + audio, video_input=interface)
    complete = _edid(lg_g4, vsdb + audio + " " + extra, video_input=interface)
    _new_issue(bare, new, reason)
    validate_export(bare.raw, complete.raw)
    validate_export(_edid(lg_g4).raw, _edid(lg_g4, audio).raw)


def _legacy_interface(port):
    return f"0f 00 0a {port:02x} 11 03 00 00 00 00 00 00 00 "


@pytest.mark.parametrize(("interface", "vsdb", "records"), [
    (0x82, "", ""),
    (0x80, "65 03 0c 00 10 00 ", ""),
    (0x80, "", "81 00 06 65 03 0c 00 10 00"),
    (0x80, "", _legacy_interface(0x71)),
    (0x80, "", _legacy_interface(0x82)),
], ids=["base", "physical-vsdb", "embedded-vsdb", "displayid-hdmi-a", "displayid-hdmi-b"])
@pytest.mark.parametrize("audio,extra,reason", _HDMI_AUDIO_CASES)
def test_activation_keeps_hdmi_audio_rules_after_identity_removal(interface, vsdb, records, audio, extra, reason):
    def panel(data, *, identified=True):
        section = displayid(records if identified else "", version=0x12, product=3)
        video = _cta("41 10 " + (vsdb if identified else "") + data)
        return parse_edid(edid(block(b"\xf0\x02\x70"), video, section, interface=interface if identified else 0x80))

    complete = panel(audio + " " + extra)
    missing = panel(audio)
    _new_issue(complete, missing, reason)
    # Export follows the new interface. Only activation must remember the original sink.
    stripped = panel(audio, identified=False)
    validate_export(complete.raw, stripped.raw)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(complete.raw, stripped.raw)
    validate_candidate(complete.raw, panel(audio + " " + extra, identified=False).raw)
    validate_candidate(missing.raw, stripped.raw)  # An inherited omission may remain.


@pytest.mark.parametrize("port", [0x61, 0xA4], ids=["dvi-i", "displayport"])
def test_non_hdmi_displayid_interface_does_not_require_hdmi_audio_blocks(port):
    section = displayid(_legacy_interface(port), version=0x12, product=3)
    complete = edid(_cta("26 4d 02 00 79 04 69 83 0f 00 00 e5 13 00 01 00 00"), section)
    reduced = edid(_cta("26 4d 02 00 79 04 69"), section)
    validate_export(complete, reduced)
    validate_candidate(complete, reduced)


@pytest.mark.parametrize("keep_interface", [True, False])
def test_displayid_hdmi_audio_checks_the_first_linux_speaker_block(keep_interface):
    # Keep an inherited DisplayID-before-CTA order. Only Linux reads the physical SADB first.
    def panel(mask, *, identified=True):
        interface = _legacy_interface(0x71) if identified else ""
        section = displayid(interface + "81 00 04 83 0f 00 00", version=0x12, product=3)
        return edid(block(b"\xf0\x70\x02"), section, _cta(f"23 4d 02 00 83 {mask} 00 00"))

    source = panel("0f")
    emptied = panel("00", identified=keep_interface)
    validate_export(source, emptied)
    with pytest.raises(ValueError, match="first Linux block.*One Bit Audio"):
        validate_candidate(source, emptied)
    validate_candidate(panel("00"), emptied)


def test_inspect_labels_extensions_without_channel_count(lg_g4, tmp_path, capsys):
    source = _edid(lg_g4, "29 7d 04 5b 78 04 60 78 04 70 83 0f 08 00")
    path = tmp_path / "sound.bin"
    path.write_bytes(source.raw)
    assert cli.main(["inspect", str(path)]) == 0
    summary = capsys.readouterr().out
    assert "Basic Audio: yes" in summary and "Nonech" not in summary
    assert "MPEG-H 3D Audio (extension 11): 48 kHz, level 5" in summary
    assert "AC-4 (extension 12)" in summary and "Auro-Cx (extension 14)" in summary
    assert "Speaker allocation: FL/FR, LFE, FC, BL/BR, LS/RS" in summary
    assert "CTA-861.7 uses bit 3 for BL/BR" in summary
    assert "edid-decode CTA-861-J map reads bit 3 as LS/RS and bit 6 as BL/BR" in summary
