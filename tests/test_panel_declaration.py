"""Only the display's original DisplayID 2.x panel declarations can support activation."""

import pytest

from edid_wizard.editor import edit_with_origins, review_document
from edid_wizard.layout import displayid_records, pack_displayid
from edid_wizard.modifier import edit_list, set_displayid_parameters, set_video_mode
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_base_extensions import _declaration_source
from tests.test_color_standards import _parameters
from tests.test_displayid_records import _record, _section
from tests.test_list_editor import _displayid_panel_pair, change


@pytest.mark.parametrize("features", [scan | speakers for speakers in (0, 128) for scan in range(8)])
def test_conversion_can_export_but_cannot_establish_panel_support(features):
    original, _, confirmed = _displayid_panel_pair()
    confirmed["panel_features"] = features
    converted = change(original, "extension", "to-displayid-2", 1, **confirmed)
    params = parse_edid(converted).displayid.display_params
    assert params.feature_bits == features
    assert params.chromaticity == tuple(confirmed["confirmed_native_rgbw"])
    review = review_document(original, converted)
    assert review["can_draft"] and review["valid_export"] and not review["can_activate"]
    assert "DisplayID 2.x panel" in review["activation_errors"][0]
    # The same declaration from the original display is sufficient.
    validate_candidate(converted, converted)


def _panel(features):
    return _declaration_source(_section(_parameters(features=features)))


@pytest.mark.parametrize(("before", "after"), [
    (7, 3), (1, 0), (0, 1),  # Scan direction is a three-bit code.
    (128, 0), (0, 128),  # Integrated speakers are represented by a clear bit.
    (64, 0), (0, 64),  # CIE 1976 and 1931 give the same coordinates different meanings.
])
def test_panel_choices_must_match_in_both_directions(before, after):
    original, edited = _panel(before), _panel(after)
    validate_export(original, edited)
    with pytest.raises(ValueError, match="DisplayID 2.x panel"):
        validate_candidate(original, edited)


def test_native_color_change_is_file_only_even_in_the_same_coordinate_system():
    _, original, fields = _displayid_panel_pair()
    rgbw = fields["confirmed_native_rgbw"]
    rgbw[0] -= 1 / 4096
    edited = set_displayid_parameters(parse_edid(original), chromaticity=rgbw).raw
    validate_export(original, edited)
    with pytest.raises(ValueError, match="DisplayID 2.x panel"):
        validate_candidate(original, edited)


@pytest.mark.parametrize(("width", "height"), [(3840, 2160), (1920, 1200), (2560, 1080)])
def test_changed_native_pixel_counts_are_file_only(width, height):
    _, original, _ = _displayid_panel_pair()
    edited = set_displayid_parameters(parse_edid(original), h_pixel_count=width, v_pixel_count=height).raw
    validate_export(original, edited)
    with pytest.raises(ValueError, match="DisplayID 2.x panel"):
        validate_candidate(original, edited)


def test_same_native_pixel_counts_allow_an_independent_gamma_edit():
    _, original, _ = _displayid_panel_pair()
    edited = set_displayid_parameters(parse_edid(original), h_pixel_count=1920, v_pixel_count=1080, gamma=2.2).raw
    assert edited != original
    validate_export(original, edited)
    validate_candidate(original, edited)


def test_panel_choices_cannot_be_combined_across_sections():
    original = _declaration_source(_section(_parameters(features=128)), _section(_parameters(features=1), product=0))
    validate_candidate(original, _panel(1))
    with pytest.raises(ValueError, match="DisplayID 2.x panel"):
        validate_candidate(original, _panel(129))


def test_legacy_feature_byte_cannot_supply_a_modern_panel_profile():
    legacy = _record(1, bytes(8) + bytes.fromhex("80 ff 00 00"))
    original = _declaration_source(_section(legacy, version=0x12))
    edited = _panel(128)
    validate_export(original, edited)
    with pytest.raises(ValueError, match="DisplayID 2.x panel"):
        validate_candidate(original, edited)


def test_convert_generic_panel_in_the_same_plan_as_an_extension_list_reset():
    original, expected, fields = _displayid_panel_pair()
    result, origins, reset = edit_with_origins(original, [
        {"type": "edit_list", "params": {"group": "extensions", "action": "clear"}},
        {"type": "edit_list", "params": {"group": "extensions", "action": "reset", "source": original.hex()}},
        {"type": "edit_list", "params": {"group": "extension", "action": "to-displayid-2", "block": 1, **fields}},
    ], original=original)
    assert result.raw == expected and origins == (1,) and reset


def test_explicit_conversion_does_not_restore_a_retired_selection():
    original, expected, fields = _displayid_panel_pair()
    empty = edit_list(parse_edid(original), "extensions", "clear")
    restored = edit_list(empty, "extensions", "reset", source=original)
    assert restored.raw == original and restored.displayid_index is None
    converted = edit_list(restored, "extension", "to-displayid-2", block=1, **fields)
    assert converted.raw == expected and converted.displayid_index is None
    assert converted.cta_collection_index is None


def test_converted_panel_keeps_the_selected_copy_of_identical_cta_collections():
    original, _, fields = _displayid_panel_pair()
    timing, child = displayid_records(original[128:])
    section = pack_displayid(original[128:], (timing.wire, child.wire, child.wire))
    selected = parse_edid(original[:128] + section).with_cta_collection(1, 2)
    converted = edit_list(selected, "extension", "to-displayid-2", block=1, **fields)
    assert (converted.cta_index, converted.displayid_index, converted.cta_collection_index) == (None, 1, 2)
    changed = set_video_mode(converted, 0, vic=31)
    rows = displayid_records(changed.extension(1).raw)
    assert [r.tag for r in rows] == [0x22, 0x81, 0x81, 0x21]
    assert rows[1].wire == child.wire and rows[2].payload == bytes.fromhex("41 1f")
