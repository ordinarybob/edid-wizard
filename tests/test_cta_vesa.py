"""VESA CTA vectors verified independently with libdisplay-info 0.4.0.

custom-uncommon-cta-vesa.edid and its .ref from that release specify both
of the following records. These are metadata records, not a full EDID.
"""

from __future__ import annotations

from dataclasses import asdict

import pytest

from edid_wizard.modifier.cta import set_display_device, set_display_transfer
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_cta_auxiliary import _edid
from tests.test_delivery import _display

CURVE = "af061b2c343f3c60434b6c44824d3b42"
DEVICE = "ff029211030000000a40063c110a1818d080838f3c774102254a7e7700008c57"
LEVELS = [6, 33, 77, 129, 192, 252, 348, 415, 490, 598, 666, 796, 873, 932, 998, 1023]
FEATURES = {
    "interface_type": 9, "interface_value": 2, "interface_version": 1, "interface_release": 1,
    "content_protection": 3, "min_clock_mhz": 0, "max_clock_mhz": 0,
    "native_width_code": 2560, "native_height_code": 1600, "aspect_ratio": 1.60,
    "orientation": 0, "rotation": 1, "zero_pixel": 0, "scan_direction": 1,
    "subpixel_layout": 10, "horizontal_pitch_mm": 0.24, "vertical_pitch_mm": 0.24,
    "dithering": 3, "direct_drive": False, "overdrive_not_recommended": True, "deinterlacing": False,
    "audio_supported": True, "separate_audio_inputs": False, "audio_input_override": False,
    "audio_delay_ms": 6, "frame_rate_conversion": 2, "frame_rate_range_hz": 15, "nominal_rate_hz": 60,
    "interface_bit_depth": 8, "display_bit_depth": 8,
    "additional_primaries": [(149 / 1024, 296 / 1024), (504 / 1024, 477 / 1024)],
    "white_to_black": True, "response_time_ms": 12, "overscan_horizontal_percent": 5, "overscan_vertical_percent": 7,
}


def test_cta_vesa_sample_decodes_and_encodes_all_fields(lg_g4):
    original = _edid(lg_g4, CURVE + DEVICE)
    curve, device = original.cta.records
    assert asdict(curve.decoded) == {"channel": 0, "points": LEVELS}
    assert asdict(device.decoded) == FEATURES
    built = set_display_device(set_display_transfer(_edid(lg_g4), 0, LEVELS), **FEATURES)
    assert built.raw == original.raw
    assert set_display_device(built, record_index=1, **FEATURES).raw == original.raw
    assert set_display_transfer(built, 0, LEVELS).raw == original.raw


@pytest.mark.parametrize("length", [8, 16, 32])
@pytest.mark.parametrize("channel", [0, 1, 2, 3])
def test_absolute_curves_and_channel_selection(lg_g4, length, channel):
    points = [63 + 30 * i for i in range(length - 1)] + [1023]
    old = _edid(lg_g4, CURVE + DEVICE)
    if channel:
        with pytest.raises(ValueError, match="only one transfer curve"):
            set_display_transfer(old, channel, points)
    updated = set_display_transfer(old, channel, points, record_index=0 if channel else None)
    records = updated.cta.records
    assert len(records) == 2
    assert records[1].payload == old.cta.records[1].payload
    row = records[0]
    assert row.payload == bytes([channel << 6 | 63]) + bytes([30] * (length - 2))
    assert row.decoded.points == points
    validate_export(old.raw, updated.raw)


def test_transfer_curve_is_unique_across_physical_and_nested_collections(lg_g4):
    from tests.test_video_references import _cta, _doc, _nested

    for selected in (
        _doc(lg_g4, _cta(CURVE), _cta("41 10")).with_extension(2),
        _doc(lg_g4, _cta("41 10"), _cta(CURVE)).with_extension(1),
        _doc(lg_g4, _cta(CURVE), _nested("41 10")).with_cta_collection(2, 0),
        _doc(lg_g4, _cta("41 10"), _nested(CURVE)).with_extension(1),
        _doc(lg_g4, _nested(CURVE, "41 10")).with_cta_collection(1, 1),
    ):
        with pytest.raises(ValueError, match="only one transfer curve"):
            set_display_transfer(selected, 1, LEVELS)
    nested = _doc(lg_g4, _cta("41 10"), _nested(CURVE)).with_cta_collection(2, 0)
    assert set_display_transfer(nested, 0, LEVELS, record_index=0).raw == nested.raw

    red = "af46" + CURVE[4:]
    for legacy in (
        _doc(lg_g4, _cta(CURVE), _cta(red)).with_extension(2),
        _doc(lg_g4, _cta(CURVE), _nested(red)).with_cta_collection(2, 0),
        _doc(lg_g4, _cta(red), _nested(CURVE)).with_extension(1),
        _doc(lg_g4, _nested(CURVE, red)).with_cta_collection(1, 1),
    ):
        with pytest.raises(ValueError, match="already exists"):
            set_display_transfer(legacy, 0, LEVELS, record_index=0)
        assert set_display_transfer(legacy, 1, LEVELS, record_index=0).raw == legacy.raw

    repeated = _doc(lg_g4, _nested(CURVE, CURVE)).with_cta_collection(1, 1)
    repaired = set_display_transfer(repeated, 0, [3, *LEVELS[1:]], record_index=0)
    assert [r.decoded.points[0] for r in repaired.displayid.nested_cta_records] == [6, 3]


def test_embedded_transfer_edit_preserves_fill_and_sibling_offsets(lg_g4):
    from edid_wizard.modifier._cta_records import rewrite_collections
    from tests.test_video_references import _doc, _nested

    source = _doc(lg_g4, _nested(CURVE + "00 00", "41 10")).with_cta_collection(1, 0)
    red = "af46" + CURVE[4:]
    edited = set_display_transfer(source, 1, LEVELS, record_index=0)
    assert edited.raw == _doc(lg_g4, _nested(red + "00 00", "41 10")).raw
    assert set_display_transfer(edited, 0, LEVELS, record_index=0).raw == source.raw
    restored = rewrite_collections(edited, lambda row: bytes.fromhex(CURVE) if row.tag == 5 else row.wire)
    assert restored.raw == source.raw


@pytest.mark.parametrize("points", [
    [], [0] * 7, [0] * 8, [64] * 7 + [1023], [0, 256] + [300] * 5 + [1023],
    [10, 9] + [25] * 5 + [1023], [False] * 7 + [1023], [0] * 7 + [1024],
])
def test_reject_unrepresentable_levels(lg_g4, points):
    with pytest.raises(ValueError):
        set_display_transfer(_edid(lg_g4), 0, points)


def test_repeated_channels_and_bad_records_are_bounded(lg_g4):
    source = _edid(lg_g4, CURVE + CURVE)
    with pytest.raises(ValueError, match="record_index"):
        set_display_transfer(source, 0, LEVELS)
    new = set_display_transfer(source, 0, [3, *LEVELS[1:]], record_index=1)
    assert new.cta.records[0].payload == source.cta.records[0].payload
    assert new.cta.records[1].decoded.points[0] == 3
    different = _edid(lg_g4, CURVE + "af46" + CURVE[4:])
    with pytest.raises(ValueError, match="already exists"):
        set_display_transfer(different, 0, LEVELS, record_index=1)
    for bad in ("a200ff", "a7" + "ff" * 7, "e402920001"):
        source = _edid(lg_g4, bad + CURVE)
        assert source.cta.records[0].error
        assert source.cta.records[1].decoded.points == LEVELS


@pytest.mark.parametrize("value,code", [(-254, 127), (-2, 1), (0, 128), (2, 129), (254, 255)])
def test_audio_delay_sign_and_unspecified_are_distinct(lg_g4, value, code):
    source = _edid(lg_g4, DEVICE)
    changed = set_display_device(source, audio_delay_ms=value)
    assert changed.cta.raw[22] == code and changed.cta.records[0].decoded.audio_delay_ms == value
    assert changed.cta.raw[:22] == source.cta.raw[:22] and changed.cta.raw[23:127] == source.cta.raw[23:127]
    cleared = set_display_device(changed, audio_delay_unspecified=True)
    assert cleared.cta.raw[22] == 0 and cleared.cta.records[0].decoded.audio_delay_ms is None


def test_partial_edits_pack_only_the_fields_requested_and_preserve_reserved_bits(lg_g4):
    old = _edid(lg_g4, DEVICE.replace("d08083", "d79f83"))
    new = set_display_device(
        old, min_clock_mhz=63, max_clock_mhz=1023, native_width_code=0xBEEF,
        direct_drive=True, dithering=0, separate_audio_inputs=True, white_to_black=False,
        display_bit_depth=16, interface_bit_depth=10, overscan_vertical_percent=15, horizontal_pitch_mm=2.55,
        subpixel_layout=11, additional_primaries=[(0, 0), (0.25, 0.75), (1, 1 / 1024)],
    )
    row = new.cta.records[0]
    assert row.payload[4:8] == b"\xff\xff\xef\xbe"
    assert row.payload[13:17] == bytes.fromhex("ff1837df")
    assert row.payload[20:31] == bytes.fromhex("9f 00 d3 0000 40c0 ff00 0c5f")
    assert row.decoded.additional_primaries[-1] == (1023 / 1024, 1 / 1024)
    assert row.decoded.native_width_code == 0xBEEF and row.decoded.native_height_code == 1600
    assert row.decoded.interface_bit_depth == 10 and row.decoded.display_bit_depth == 16


@pytest.mark.parametrize("change", [
    {"interface_type": 13}, {"interface_type": 6}, {"interface_value": 3}, {"min_clock_mhz": 1},
    {"content_protection": 4}, {"max_clock_mhz": 1024}, {"native_height_code": -1}, {"aspect_ratio": 1.001},
    {"vertical_pitch_mm": 2.56}, {"scan_direction": 3}, {"orientation": True}, {"subpixel_layout": 13},
    {"additional_primaries": [(0, 0)]}, {"additional_primaries": [[1, 1, 1]]}, {"additional_primaries": [(0, 0)] * 4},
    {"audio_delay_ms": -3}, {"audio_delay_ms": 0, "audio_delay_unspecified": True}, {"interface_bit_depth": 0},
    {"display_bit_depth": 17}, {"direct_drive": 1}, {"response_time_ms": 128}, {"frame_rate_range_hz": 64},
    {"overscan_horizontal_percent": 16}, {"nominal_rate_hz": 256},
])
def test_device_field_limits(lg_g4, change):
    with pytest.raises(ValueError):
        set_display_device(_edid(lg_g4, DEVICE), **change)


def test_creation_requires_device_properties_and_exact_selection(lg_g4):
    with pytest.raises(ValueError, match="interface type"):
        set_display_device(_edid(lg_g4), white_to_black=True)
    source = _edid(lg_g4, DEVICE + DEVICE, nested=True)
    with pytest.raises(ValueError, match="Ambiguous"):
        set_display_device(source, rotation=2)
    new = set_display_device(source, rotation=2, record_index=1)
    assert [row.decoded.rotation for row in new.displayid.nested_cta_records] == [1, 2]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(("offset", "value"), [
    (2, 0x93), (4, 0x04), (5, 0x04), (12, 0x13), (13, 0x0D), (13, 0x09),
    (16, 0xD1), (17, 0x81), (23, 0x06), (23, 0x12), (28, 0x01),
])
def test_external_dddb_edits_obey_the_same_rules_in_both_cta_containers(nested, offset, value):
    doc = parse_edid(_display())
    malformed = bytearray.fromhex(DEVICE)
    malformed[offset] = value
    good = _edid(doc, DEVICE, nested=nested)
    bad = _edid(doc, malformed.hex(), nested=nested)
    for validate in (validate_export, validate_candidate):
        validate(good.raw, good.raw)
        with pytest.raises(ValueError, match="VESA DDDB"):
            validate(good.raw, bad.raw)
    validate_export(bad.raw, good.raw)


def test_dddb_preserves_an_existing_reserved_bit_without_licensing_another():
    doc = parse_edid(_display())
    legacy = _edid(doc, DEVICE.replace("d08083", "d18083"))
    changed = set_display_device(legacy, response_time_ms=10)
    other = _edid(doc, DEVICE.replace("d08083", "d28083"))
    assert changed.cta.records[0].payload[15] == 0xD1
    for validate in (validate_export, validate_candidate):
        validate(legacy.raw, changed.raw)
        with pytest.raises(ValueError, match="reserved bits"):
            validate(legacy.raw, other.raw)
