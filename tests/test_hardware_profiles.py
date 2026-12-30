"""A well-formed edit can still exceed the connected sink's reported capabilities."""

from struct import pack

import pytest

from edid_wizard._capabilities import check_hardware_claims
from edid_wizard.diagnostics import observations
from edid_wizard.editor import review_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier.base import set_base_features
from edid_wizard.modifier.blocks import edit_record
from edid_wizard.modifier.cta import (
    set_audio_format,
    set_display_device,
    set_hdmi_audio,
    set_infoframes,
    set_room_configuration,
    set_speaker_locations,
)
from edid_wizard.modifier.displayid import set_displayid_adaptive_sync, set_displayid_parameters
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export, validated_document
from tests.test_base_extensions import _declaration_source
from tests.test_color_standards import _parameters
from tests.test_cta_auxiliary import _edid
from tests.test_cta_vesa import DEVICE
from tests.test_displayid_records import _record, _section
from tests.test_video_references import _cta, _doc, _nested


def _refused(original, edited, reason):
    validate_candidate(original.raw, original.raw)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(original.raw, edited.raw)
    result = review_document(original.raw, edited.raw)
    assert result["changed"] and result["can_draft"], result
    assert not result["can_activate"]
    assert reason in result["activation_errors"][0]


@pytest.mark.parametrize("key,value", [
    ("interface_bit_depth", 10), ("display_bit_depth", 12), ("native_width_code", 3200),
    ("deinterlacing", True), ("separate_audio_inputs", True), ("direct_drive", True),
    ("frame_rate_range_hz", 16), ("nominal_rate_hz", 61), ("content_protection", 2),
])
def test_vesa_device_uses_input_and_panel_capabilities(lg_g4, key, value):
    original = _edid(lg_g4, DEVICE)
    _refused(original, set_display_device(original, **{key: value}), "VESA display device")
    smaller = set_display_device(original, interface_bit_depth=6, frame_rate_range_hz=14)
    validate_candidate(original.raw, smaller.raw)


@pytest.mark.parametrize("change", [
    {"additional": 4}, {"pairs": [(1, 0x0012FA, b"\2")]}, {"pairs": [(1, 0x0012FB, b"\1")]},
    {"pairs": [(3, None, b"")] * 2}, {"pairs": [(4, None, b"")]},
])
def test_infoframes_preserve_processing_vendor_bytes_and_multiplicity(lg_g4, change):
    original = _edid(lg_g4, "ea20000321fa1200010603")
    smaller = set_infoframes(original, 1, [(3, None, b""), (6, None, b"")])
    validate_candidate(original.raw, smaller.raw)
    candidate = set_infoframes(original, change.get("additional", 2), change.get("pairs", [(3, None, b"")]))
    _refused(original, candidate, "InfoFrame capabilities")


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("valid,invalid,reason", [
    ("09 04 01", "09 00 01", "sample rate"),
    ("09 04 01", "09 04 00", "bit depth"),
    ("15 04 00", "15 00 00", "sample rate"),  # AC-3's last byte is a bitrate.
    ("79 04 22", "79 00 22", "sample rate"),
    ("ff 84 69", "ff 80 69", "sample rate"),  # Bit 7 belongs to the 32-channel count.
    ("ff 84 69", "ff 84 68", "bit depth"),
])
def test_cta_audio_requires_playable_descriptors_outside_drafts(lg_g4, nested, valid, invalid, reason):
    source = _edid(lg_g4, "83 0f 00 00 23 " + valid, nested=nested)
    broken = _edid(lg_g4, "83 0f 00 00 23 " + invalid, nested=nested)
    from edid_wizard.validation import validate_export_report

    validate_candidate(source.raw, source.raw)
    with pytest.raises(ValueError, match=reason):
        validated_document(broken.raw)
    # D3.3: untouched factory audio quirk stays exportable with advisory; introducing it blocks.
    rep = validate_export_report(broken.raw, broken.raw)
    assert rep.ok and any(i.code == "cta_audio_link_issue" for i in rep.warnings)
    with pytest.raises(ValueError, match=reason):
        validate_export(source.raw, broken.raw)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(source.raw, broken.raw)
    review = review_document(source.raw, broken.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]


def test_cta_audio_clearing_depths_cannot_create_an_empty_subset(lg_g4):
    source = _edid(lg_g4, "23 09 07 07")
    cleared = set_audio_format(source, 0, bit_depths=[])
    with pytest.raises(ValueError, match="bit depth"):
        validate_export(source.raw, cleared.raw)
    validate_candidate(source.raw, set_audio_format(source, 0, bit_depths=[16]).raw)
    validate_candidate(source.raw, _edid(lg_g4).raw)  # No explicit SAD is required for Basic Audio.


@pytest.mark.parametrize("wire", ["23 01 00 00", "23 79 00 f8"])
def test_opaque_cta_audio_does_not_assume_a_sample_rate_mask(lg_g4, wire):
    legacy = _edid(lg_g4, wire)
    validate_candidate(legacy.raw, legacy.raw)
    with pytest.raises(ValueError, match="Unsupported CTA audio"):
        validate_candidate(_edid(lg_g4).raw, legacy.raw)


@pytest.mark.parametrize("old,new", [(1, 3), (3, 1)])
def test_enhanced_ac3_rate_subsets_keep_the_codec_flags(lg_g4, old, new):
    source = _edid(lg_g4, f"23 57 07 {old:02x}")
    narrower = set_audio_format(source, 0, sample_rates_khz=[48])
    validate_candidate(source.raw, narrower.raw)
    _refused(source, set_audio_format(source, 0, format_flags=new), "Audio format 10")
    _refused(source, set_audio_format(narrower, 0, format_flags=new), "Audio format 10")


@pytest.mark.parametrize("change", [
    {"speaker_mask": 31}, {"layout": 1}, {"descriptors": [(1, 14, [48, 96], 5)]},
    {"descriptors": [(1, 12, [48, 192], 5)]}, {"descriptors": [(1, 10, [48], 7)]},
])
def test_hdmi_3d_audio_cannot_promote_streams_or_speakers(lg_g4, change):
    # A 14-channel stream can fit the layout and still exceed a sink limited to 12.
    original = _edid(lg_g4, "eb 12 07 01 01 0b 14 05 0f 00 00 20")
    params = dict(descriptors=[(1, 10, [48], 1)], speaker_mask=15, layout=2)
    smaller = set_hdmi_audio(original, 3, **params)
    validate_candidate(original.raw, smaller.raw)
    _refused(smaller, original, "HDMI audio streams")
    candidate = set_hdmi_audio(original, 3, **(params | change))
    _refused(original, candidate, "HDMI audio streams")


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("layout,limit", [(1, 12), (2, 24), (3, 32)])
@pytest.mark.parametrize("encoding,flags", [(1, 1), (9, 0)])
def test_one_legacy_hdmi_audio_layout_bounds_every_descriptor(lg_g4, nested, layout, limit, encoding, flags):
    def document(channels):
        rows = f"02 01 08 04 01 {encoding:02x} {channels - 1:02x} 04 {flags:02x} 01 00 00 {layout}0"
        return _edid(lg_g4, "ef 12 01 " + rows, nested=nested)

    def write(source, channels):
        return set_hdmi_audio(
            source, 2, descriptors=[(1, 9, [48], 1), (encoding, channels, [48], flags)],
            speaker_mask=1, layout=layout,
        )

    valid = document(limit)
    assert write(valid, limit).raw == valid.raw
    validate_candidate(valid.raw, valid.raw)
    with pytest.raises(ValueError, match="channels"):
        write(valid, limit + 1)
    if limit < 32:
        bad = document(limit + 1)
        validated_document(bad.raw, draft=True)
        for validate in (validate_export, validate_candidate):
            validate(bad.raw, bad.raw)
            with pytest.raises(ValueError, match=f"HDMI 3D speaker layout {layout} supports up to {limit}"):
                validate(valid.raw, bad.raw)


def test_room_configuration_cannot_add_or_reassign_active_speakers(lg_g4):
    simple = set_room_configuration(_edid(lg_g4), 1, speaker_count=2)
    _refused(simple, set_room_configuration(simple, 1, speaker_count=3), "Speaker configuration")
    _refused(simple, set_room_configuration(simple, 3, speaker_count=2), "room speaker allocation")
    room = set_room_configuration(simple, 1, speaker_count=2, has_locations=True)
    source = set_speaker_locations(room, [(0, 0, True, None), (1, 1, True, None)])
    changed = set_speaker_locations(source, [(0, 1, True, None), (1, 0, True, None)])
    _refused(source, changed, "Speaker configuration")


@pytest.mark.parametrize("opts,reason", [
    ({"analog_level": 1}, "Analog voltage"), ({"blank_to_black_setup": True}, "Analog voltage"),
    ({"sync_on_green": True, "serration": True}, "analog synchronization"),
])
def test_analog_display_rejects_voltage_setup_and_sync_expansion(lg_g4, opts, reason):
    original = _edid(lg_g4, video_input=8)
    _refused(original, set_base_features(original, **opts), reason)


@pytest.mark.parametrize("change", [
    {"min_hz": 46}, {"max_hz": 144}, {"adaptive_vtotal": True}, {"native": True},
    {"increase_no_jitter": True}, {"decrease_no_jitter": True}, {"increase_ms": 2}, {"decrease_ms": 1.75},
])
def test_displayid_adaptive_duration_and_jitter_are_independent_of_the_range(lg_g4, change):
    base = bytearray(lg_g4.base.raw)
    base[126] = 1
    # Cover the original and both changed ceilings. Only the range and
    # operating capabilities can explain a failure in these comparisons.
    rates = b"".join(bytes.fromhex("03 7f07 3704") + bytes([hz - 1]) for hz in (100, 120, 144))
    source = parse_edid(checksum_block(base) + _section(_record(0x2A, rates)))
    original = set_displayid_adaptive_sync(
        source, 0, create=True, min_hz=48, max_hz=120, increase_ms=4.5, decrease_ms=1,
    )
    smaller = set_displayid_adaptive_sync(original, 0, min_hz=50, max_hz=100)
    validate_candidate(original.raw, smaller.raw)
    _refused(original, set_displayid_adaptive_sync(original, 0, **change), "DisplayID adaptive sync")


@pytest.mark.parametrize("flags,rates,reason", [(0, 4, "bit depth"), (5, 0, "sample rate")])
def test_hdmi_lpcm_stream_requires_playable_audio(lg_g4, flags, rates, reason):
    source = _edid(lg_g4, "eb 12 07 01 01 0b 14 05 0f 00 00 10")
    invalid = _edid(lg_g4, f"eb 12 07 01 01 0b {rates:02x} {flags:02x} 0f 00 00 10")
    with pytest.raises(ValueError, match=reason):
        validate_candidate(source.raw, invalid.raw)
    with pytest.raises(ValueError):
        set_hdmi_audio(source, 3, descriptors=[(1, 10, [48] if rates else [], flags)], speaker_mask=15, layout=1)


@pytest.mark.parametrize("nested", [False, True])
def test_hdmi_lpcm_raw_repair_clears_reserved_bits_without_expanding_support(lg_g4, nested):
    def audio(flags, *, code=1, rates=0x14):
        wire = f"eb 12 07 01 {code:02x} 0b {rates:02x} {flags:02x} 0f 00 00 10"
        return _edid(lg_g4, wire, nested=nested)

    source = audio(0x85)  # 16 and 24 bits at 48 and 96 kHz, plus a reserved bit.
    fixed = edit_record(
        source, 1, "replace", position=0, collection_index=0 if nested else None,
        wire=bytes.fromhex("eb 12 07 01 01 0b 14 05 0f 00 00 10"),
    )
    assert fixed.raw == audio(0x05).raw
    for validate in (validate_export, validate_candidate):
        validate(source.raw, fixed.raw)
        validate(audio(0xFD).raw, audio(0x01, rates=0x04).raw)

    for expanded in (audio(0x07), audio(0x05, rates=0x16)):  # Added 20 bits or 44.1 kHz.
        validate_export(source.raw, expanded.raw)
        _refused(source, expanded, "HDMI audio streams")
    _refused(audio(0x85, code=9), audio(0x05, code=9), "HDMI audio streams")

    # Adding, replacing or only partially clearing the reserved bits is not a repair.
    for old, new in ((0x05, 0x85), (0x85, 0x45), (0xC5, 0x85)):
        before, after = audio(old), audio(new)
        with pytest.raises(ValueError, match="HDMI audio streams"):
            check_hardware_claims(before, after)
        for validate in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="Reserved HDMI 3D audio descriptor"):
                validate(before.raw, after.raw)


def test_hdmi_non_pcm_codec_flags_cannot_be_compared_as_lpcm_bit_depths(lg_g4):
    source = _edid(lg_g4, "eb 12 07 01 09 0b 14 05 0f 00 00 10")
    edited = set_hdmi_audio(source, 3, descriptors=[(9, 10, [48], 1)], speaker_mask=15, layout=1)
    _refused(source, edited, "HDMI audio streams")


@pytest.mark.parametrize("nested", [False, True])
def test_hdmi_audio_stream_only_uses_short_header_and_preserves_legacy_count(lg_g4, nested):
    # HDMI 2.1b Amendment A2 §10.3.3 Table 10-10 and pre-A2 with a zero count.
    modern = _edid(lg_g4, "e2 12 05", nested=nested)
    assert set_hdmi_audio(_edid(lg_g4, nested=nested), 2, non_mixed=True).raw == modern.raw
    for old, new in (("e2 12 07", "e2 12 05"), ("e3 12 07 00", "e3 12 05 00")):
        source = _edid(lg_g4, old, nested=nested)
        target = set_hdmi_audio(source, 2, non_mixed=True)
        assert target.raw == _edid(lg_g4, new, nested=nested).raw
        validate_candidate(source.raw, target.raw)
        _refused(target, source, "HDMI audio streams")


def test_hdmi_audio_legacy_rows_survive_stream_edits_until_explicitly_removed(lg_g4):
    rows = "02 01 08 7f 07 09 1f 04 ff bf ff 1f 30"
    source = _edid(lg_g4, "ef 12 07 " + rows)
    kept = set_hdmi_audio(source, 3)
    assert kept.raw == _edid(lg_g4, "ef 12 02 " + rows).raw
    assert set_hdmi_audio(kept, 2, descriptors=[]).raw == _edid(lg_g4, "e3 12 01 00").raw
    validate_candidate(source.raw, kept.raw)


@pytest.mark.parametrize("change", [
    {"descriptors": [(11, 12, [48], 1)]}, {"descriptors": [(2, 12, [48], 1)]},
    {"descriptors": [(1, 8, [48], 1)]}, {"descriptors": [(9, 12, [12], 1)]},
    {"speaker_mask": 0x41}, {"speaker_mask": 0x0E},
])
def test_hdmi_audio_writer_rejects_unsupported_legacy_rows(lg_g4, change):
    params = dict(descriptors=[(1, 12, [48], 1)], speaker_mask=15, layout=1)
    with pytest.raises(ValueError):
        set_hdmi_audio(_edid(lg_g4), 2, **(params | change))


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("offset,byte", [
    (2, 0x87), (3, 0x81), (4, 0x11), (4, 11), (5, 7), (5, 0x2B), (6, 0x94), (7, 0x85),
    (8, 0x4F), (8, 0x0E), (10, 0x20), (11, 0x11), (11, 0x40),
])
def test_hdmi_audio_raw_reserved_fields_only_allowed_in_drafts_or_unchanged(lg_g4, nested, offset, byte):
    data = bytearray.fromhex("eb 12 07 01 01 0b 14 05 0f 00 00 10")
    source = _edid(lg_g4, data.hex(), nested=nested)
    data[offset] = byte
    invalid = _edid(lg_g4, data.hex(), nested=nested)
    validated_document(invalid.raw, draft=True)
    for validate in (validate_candidate, validate_export):
        validate(invalid.raw, invalid.raw)  # Retaining a pre-existing declaration is harmless.
        with pytest.raises(ValueError, match="HDMI"):
            validate(source.raw, invalid.raw)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("previous,target,reason,change", [
    ("79 04 24", "79 44 24", "sample rate", {"sample_rates_khz": [48, 192]}),
    ("78 04 60", "78 05 60", "sample rate", {"sample_rates_khz": [32, 48]}),
    ("78 04 5a", "7e 04 5a", "level", {"level": 6}),
    ("78 04 5a", "78 04 5e", "Reserved flag", {"format_flags": 6}),
    ("79 04 78", "79 04 79", "Reserved flag", {"format_flags": 1}),
    # Even reducing an existing profile must not retain the illegal field in a new SAD.
    ("78 24 22", "78 20 22", "sample rate", {"sample_rates_khz": [176.4]}),
    ("78 05 60", "78 01 60", "sample rate", {"sample_rates_khz": [32]}),
    ("7f 04 59", "7e 04 59", "level", {"level": 6}),
    ("79 06 21", "79 04 21", "Reserved flag", {"sample_rates_khz": [48]}),
])
def test_cta_coding_extension_limits_apply_to_raw_and_typed_edits(lg_g4, nested, previous, target, reason, change):
    source = _edid(lg_g4, "23 " + previous, nested=nested)
    edited = _edid(lg_g4, "23 " + target, nested=nested)
    validated_document(edited.raw, draft=True)
    for validate in (validate_candidate, validate_export):
        validate(source.raw, source.raw)
        with pytest.raises(ValueError, match=reason):
            validate(source.raw, edited.raw)
    assert set_audio_format(edited, 0).raw == edited.raw
    with pytest.raises(ValueError, match=reason):
        set_audio_format(source, 0, **change)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("audio", [
    "", "23 09 07 01", "23 78 04 59", "eb 12 07 01 01 0b 14 05 0f 00 00 10",
])
def test_room_speakers_require_a_cta_lpcm_3d_descriptor(lg_g4, nested, audio):
    source = _edid(lg_g4, audio, nested=nested)
    changed = set_room_configuration(source, 1)
    _refused(source, changed, "No LPCM 3D audio descriptor")
    review = review_document(source.raw, changed.raw)
    assert not review["valid_export"] and "requires 2 channels" in review["errors"][0]
    assert review["errors"][0] in review["new_warnings"]


@pytest.mark.parametrize("mask,channels", [
    (1, 2), (6, 2), (0x0F, 6), (0x40, 2), (0x48, 2),  # Legacy RLC/RRC is an alias for BL/BR.
    (0x10907, 10),  # CTA-861.7 Table 193, 5.1.4 including two height pairs.
    (0x7FFBF, 28),  # All ten pairs and eight individual positions.
])
def test_room_mask_counts_pairs_and_single_speakers(lg_g4, mask, channels):
    source = _edid(lg_g4, "83 01 00 00 23 ff 84 69")
    exact = set_audio_format(source, 0, channels=channels)
    room = set_room_configuration(exact, mask)
    validate_export(exact.raw, room.raw)
    smaller = set_audio_format(room, 0, channels=channels - 1)
    _refused(room, smaller, f"requires {channels} channels")


@pytest.mark.parametrize("mask,channels", [(1, 3), (0x0F, 6)])
def test_room_locations_count_active_speakers_independently_of_the_mask(lg_g4, mask, channels):
    source = set_audio_format(_edid(lg_g4, "83 01 00 00 23 7a 04 69"), 0, channels=channels)
    room = set_room_configuration(source, mask, speaker_count=3, has_locations=True)
    complete = set_speaker_locations(room, [
        (0, 0, True, None), (1, 1, True, None), (2, 24, True, None), (3, 25, False, None),
    ])
    validate_export(source.raw, complete.raw)
    _refused(complete, set_audio_format(complete, 0, channels=channels - 1), f"requires {channels} channels")


def test_room_uses_one_sufficient_audio_descriptor_across_collections(lg_g4):
    # Two eight-channel alternatives cannot replace the twelve-channel SAD covering ten speakers.
    audio = _cta("83 01 00 00 23 7f 04 69")
    room = "e5 13 00 07 09 01"
    base = _doc(lg_g4, audio, _nested("23 fb 04 69"))
    enough = _doc(lg_g4, audio, _nested(room, "23 fb 04 69"))
    validate_export(base.raw, enough.raw)
    for remaining in (_nested(room), _nested(room, "23 7f 04 69")):
        _refused(enough, _doc(lg_g4, audio, remaining), "largest LPCM 3D descriptor supports 8")


def test_room_can_preserve_or_reduce_an_existing_shortfall(lg_g4):
    source = _edid(lg_g4, "83 01 00 00 23 79 04 69 e5 13 00 0f 00 00")
    review = review_document(source.raw, source.raw)
    assert review["can_activate"] and any("requires 6 channels" in s for s in review["existing_warnings"])
    validate_candidate(source.raw, set_room_configuration(source, 3).raw)
    validate_export(source.raw, set_audio_format(source, 0, channels=4).raw)
    repaired = set_room_configuration(source, 1)
    validate_candidate(source.raw, repaired.raw)
    assert not any("room speaker allocation" in w for w in review_document(source.raw, repaired.raw)["warnings"])
    _refused(source, set_audio_format(source, 0, channels=1), "largest LPCM 3D descriptor supports 1")
    _refused(source, set_room_configuration(source, 0x1F), "requires 7 channels")


def test_room_count_without_locations_is_legacy_or_draft_only(lg_g4):
    source = _edid(lg_g4, "23 79 04 69 e5 13 00 01 00 00")
    old = set_room_configuration(source, 1, speaker_count=2)
    _refused(source, old, "Clear Speaker Count")
    validate_candidate(old.raw, old.raw)
    validate_candidate(old.raw, source.raw)


def _luminance_panel(*rows):
    # Use a consistent EDID 1.4 base so the 1.3 block-map rule does not mask
    # the effect of adding a second section. Place one record per section.
    sections = (
        _section(row, version=0x21, product=0 if index else 2, following=len(rows) - 1 if not index else 0)
        for index, row in enumerate(rows)
    )
    return parse_edid(_declaration_source(*sections))


def _native(full=500, patch=1500, minimum=0.125, *, guidance=False):
    # Table 4-13 orders full and 10% coverage maxima before the native black level.
    return _parameters(levels=pack("<eee", full, patch, minimum), features=8 if guidance else 0)


def _brightness(minimum=5, suggested=500, boost=1500):
    return _record(0x2E, pack("<eee", minimum, suggested, boost))


@pytest.mark.parametrize("change", [
    {"max_luminance": 1000}, {"peak_luminance": 2000}, {"min_luminance": 0.0625},
])
def test_native_luminance_inflation_is_file_only(change):
    original = _luminance_panel(_native())
    expanded = set_displayid_parameters(original, **change)
    validate_export(original.raw, expanded.raw)
    _refused(original, expanded, "DisplayID native luminance")


def test_native_luminance_clearing_narrowing_and_guidance():
    original = _luminance_panel(_native())
    narrowed = _luminance_panel(_native(400, 1000, 0.25))
    # Table 4-10 bits 4:3. A guarantee can be weakened to guidance, never inferred from it.
    guidance = _luminance_panel(_native(guidance=True))
    unknown = _luminance_panel(_native(-0.0, -0.0, -0.0))
    for allowed in (narrowed, guidance, unknown):
        validate_candidate(original.raw, allowed.raw)
    for source in (unknown, guidance):
        _refused(source, original, "DisplayID native luminance")


@pytest.mark.parametrize("before,after", [
    (_brightness(), _brightness(minimum=4)),
    (_brightness(), _brightness(suggested=600)),
    (_brightness(), _brightness(boost=2000)),
    (_brightness(minimum=-0.0), _brightness()),
    (_brightness(suggested=-0.0), _brightness()),
    (_brightness(boost=-0.0), _brightness()),
], ids=["lower-minimum", "higher-suggestion", "higher-boost", "new-minimum", "new-suggestion", "new-boost"])
def test_sdr_brightness_requires_evidence_for_each_expanded_field(before, after):
    # The native numbers permit all these values. They do not supply independent
    # evidence for the SDR brightness control range.
    native = _native(1000, 2000)
    original = _luminance_panel(native, before)
    expanded = _luminance_panel(native, after)
    validate_export(original.raw, expanded.raw)
    _refused(original, expanded, "DisplayID SDR brightness")
    validate_candidate(expanded.raw, original.raw)


def test_sdr_brightness_can_be_narrowed_or_left_unspecified():
    original = _luminance_panel(_native(), _brightness())
    native_only = _luminance_panel(_native())
    _refused(native_only, original, "DisplayID SDR brightness")
    validate_candidate(original.raw, native_only.raw)
    for levels in ((10, 400, 1000), (-0.0, -0.0, -0.0)):
        validate_candidate(original.raw, _luminance_panel(_native(), _brightness(*levels)).raw)


@pytest.mark.parametrize("first,second,combined,reason", [
    (_native(), _native(1000, 1000), _native(1000, 1500), "DisplayID native luminance"),
    (_brightness(5, 400, 1000), _brightness(8, 500, 1500), _brightness(), "DisplayID SDR brightness"),
], ids=["native", "sdr"])
def test_luminance_limits_cannot_be_pooled_across_profiles(first, second, combined, reason):
    source = _luminance_panel(first, second)
    check_hardware_claims(source, _luminance_panel(second))
    with pytest.raises(ValueError, match=reason):
        check_hardware_claims(source, _luminance_panel(combined))


@pytest.mark.parametrize("levels,reason", [
    ((0.125, 500, 1500), "Minimum SDR luminance"),
    ((-0.0, 0.125, 1500), "Maximum suggested SDR luminance"),
    ((5, 501, 1500), "native full-coverage maximum"),
    ((5, 500, 499), "Maximum boost SDR luminance"),
    ((5, 500, 16784), "16,777.215"),
])
def test_sdr_relationships_are_diagnosed_across_sections(levels, reason):
    doc = _luminance_panel(_native(), _brightness(*levels))
    assert any(reason in issue for issue in observations(doc))
    validate_export(doc.raw, doc.raw)


@pytest.mark.parametrize("native,sdr,reason", [
    (_native(minimum=600), _brightness(), "DisplayID native luminance"),
    (_native(), _brightness(600, 500, 1500), "DisplayID SDR brightness"),
    (_native(), _brightness(5, 500, 400), "DisplayID SDR brightness"),
    (_native(), _brightness(600, -0.0, 400), "DisplayID SDR brightness"),
    (_native(minimum=5), _brightness(), "DisplayID SDR brightness"),
    (_native(full=400), _brightness(), "DisplayID SDR brightness"),
    (_native(), _brightness(-0.0, 0.125, 100), "DisplayID SDR brightness"),
], ids=["native-inverted", "sdr-inverted", "boost-below-suggestion", "boost-below-minimum",
        "black-at-minimum", "full-below-suggestion", "suggestion-at-black"])
def test_luminance_reductions_must_still_describe_a_possible_range(native, sdr, reason):
    original = _luminance_panel(_native(), _brightness())
    inverted = _luminance_panel(native, sdr)
    validate_export(original.raw, inverted.raw)
    _refused(original, inverted, reason)
    # An unchanged panel quirk should not be reclassified as an edit.
    validate_candidate(inverted.raw, inverted.raw)


def test_sdr_equality_and_boost_limit_boundaries():
    # 16768 and 16784 are adjacent binary16 values around 16,777.215 cd/m2.
    for boost in (500, 16768):
        doc = _luminance_panel(_native(), _brightness(boost=boost))
        assert not any("SDR luminance" in issue for issue in observations(doc))
        validate_candidate(doc.raw, doc.raw)


@pytest.mark.parametrize("first,second,sdr,warning", [
    (_native(400), _native(400), _brightness(), "native full-coverage maximum"),
    (_native(400), _native(), _brightness(), "native full-coverage maximum"),
    (_native(), _native(400), _brightness(), "native full-coverage maximum"),
    (_native(-0.0, -0.0, -0.0), _native(400), _brightness(), "native full-coverage maximum"),
    (_native(minimum=5), _native(), _brightness(), "Minimum SDR luminance"),
    (_native(), _native(minimum=5), _brightness(-0.0, 5), "Maximum suggested SDR luminance"),
], ids=["both-full", "first-full", "last-full", "unknown-first", "minimum-at-black", "suggestion-at-black"])
def test_sdr_brightness_checks_every_native_section(first, second, sdr, warning):
    # Each edit is a subset in isolation. A second 21h section must not hide
    # a 2Eh contradiction or turn two identical warnings into separate issues.
    original = _luminance_panel(_native(), _brightness(), _native())
    edited = _luminance_panel(first, sdr, second)
    validate_export(original.raw, edited.raw)
    with pytest.raises(ValueError, match="DisplayID SDR brightness"):
        validate_candidate(original.raw, edited.raw)
    review = review_document(original.raw, edited.raw)
    assert review["can_draft"] and review["valid_export"] and not review["can_activate"]
    assert any("DisplayID SDR brightness" in error for error in review["activation_errors"])
    assert sum(warning in issue for issue in review["new_warnings"]) == 1
    assert not any(warning in issue for issue in review["existing_warnings"])


def test_sdr_brightness_allows_compatible_mixed_native_bounds():
    original = _luminance_panel(_native(), _brightness(), _native())
    for first in (_native(400, minimum=4), _native(-0.0, -0.0, -0.0)):
        # The recommendation can equal the lower full-coverage maximum.
        # A short boost can still exceed both native full-coverage values.
        edited = _luminance_panel(first, _brightness(suggested=400), _native())
        validate_candidate(original.raw, edited.raw)
        review = review_document(original.raw, edited.raw)
        assert review["can_activate"]
        assert not any("SDR luminance" in issue for issue in review["warnings"])


def test_sdr_brightness_tracks_inherited_and_repaired_conflicts_across_sections():
    original = _luminance_panel(_native(400), _brightness(), _native())
    warning = "native full-coverage maximum"
    # Reordering the native declarations and lowering only the boost leaves
    # the same 500 versus 400 conflict. A further reduction to 300 changes it.
    retained = _luminance_panel(_native(), _brightness(boost=1000), _native(400))
    review = review_document(original.raw, retained.raw)
    assert review["changed"] and review["can_activate"]
    assert sum(warning in issue for issue in review["existing_warnings"]) == 1
    assert not any(warning in issue for issue in review["new_warnings"])

    worse = _luminance_panel(_native(), _brightness(), _native(300))
    review = review_document(original.raw, worse.raw)
    assert review["valid_export"] and not review["can_activate"]
    assert any(warning in issue for issue in review["new_warnings"])

    repaired = _luminance_panel(_native(400), _brightness(suggested=400), _native())
    review = review_document(original.raw, repaired.raw)
    assert review["changed"] and review["can_activate"]
    assert not any(warning in issue for issue in review["warnings"])
