"""A DisplayID file can expose a different Linux tile without adding any record."""

import pytest

from edid_wizard.editor import edit_document, review_document
from edid_wizard.layout import displayid_records
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_base_extensions import _declaration_source
from tests.test_did_conformance import _LEGACY, _MODERN
from tests.test_displayid_records import _record, _section


def _pair(version: int) -> bytes:
    # Each section may carry a tile. The 2.x chain needs one leading product identity.
    records = (_LEGACY[2],) if version < 0x20 else (_MODERN[0], _MODERN[2])
    return _declaration_source(
        _section(*records, version=version),
        _section(records[-1], version=version, product=0),
    )


def _plan(source: bytes, operation: str, *, extension: int | None = None, **params: str | int) -> bytes:
    step = {"type": operation, "params": params}
    if extension is not None:
        step["extension"] = extension
    candidate = edit_document(source, [step]).raw
    assert candidate != source
    validate_export(source, candidate)
    return candidate


def _offline_only(original: bytes, candidate: bytes) -> None:
    review = review_document(original, candidate)
    assert review["valid_export"] and not review["can_activate"]
    assert "tile topology selected by Linux DRM" in review["activation_errors"][0]


@pytest.mark.parametrize("version", [0x12, 0x13, 0x20])
def test_tile_removal_exposes_previous_record(version: int) -> None:
    pair = _pair(version)
    original = _plan(pair, "set_displayid_tiled_topology", extension=2, serial_number=0x01000001)
    first = displayid_records(original[128:256])[-1].payload
    last = displayid_records(original[256:])[0].payload
    assert first[:-1] == last[:-1] and (first[-1], last[-1]) == (0, 1)
    # A direct edit is still covered by the existing record comparison.
    with pytest.raises(ValueError, match="changed DisplayID record"):
        validate_candidate(pair, original)

    removed = _plan(original, "edit_record", index=2, action="remove", position=0)
    assert removed[:256] == original[:256] and not displayid_records(removed[256:])
    _offline_only(original, removed)


def test_legacy_tile_issue_cannot_move_to_a_different_retained_identity():
    def tile(serial, single):
        payload = bytes([128 if single else 0]) + _LEGACY[2][4:-4] + serial.to_bytes(4, "little")
        return _record(0x12, payload)

    def pair(first, last):
        return _declaration_source(_section(first, version=0x12), _section(last, version=0x12, product=0))

    original = pair(tile(1, False), tile(2, True))
    validate_export(original, pair(tile(2, True), tile(1, False)))
    validate_export(original, pair(tile(1, True), tile(2, True)))
    for validate in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match="nonzero tile pixel multiplier"):
            validate(original, pair(tile(1, True), tile(2, False)))


def test_legacy_zero_serial_survives_but_cannot_change_linux_group() -> None:
    original = _pair(0x12)
    zero = _plan(original, "set_displayid_tiled_topology", extension=2, serial_number=0)
    assert displayid_records(zero[256:])[0].payload[-4:] == bytes(4)
    validate_candidate(zero, _plan(zero, "set_monitor_name", name="Zero serial"))
    validate_export(zero, original)
    with pytest.raises(ValueError, match="changed DisplayID record"):
        validate_candidate(original, zero)
    with pytest.raises(ValueError, match="changed DisplayID record"):
        validate_candidate(zero, original)
    _offline_only(zero, _plan(zero, "edit_record", index=2, action="remove", position=0))


def test_tile_reorder_changes_geometry() -> None:
    original = _plan(_pair(0x13), "set_displayid_tiled_topology", extension=2, column=1)
    moved = _plan(original, "move_extension", index=2, destination=1)
    before = displayid_records(original[256:])[0].payload
    after = displayid_records(moved[256:])[0].payload
    assert before[13:] == after[13:] and (before[2], after[2]) == (0x10, 0)
    _offline_only(original, moved)


def test_shadowed_tile_contributes_single_monitor_flag() -> None:
    operation = "set_displayid_tiled_topology"
    original = _plan(_pair(0x20), operation, extension=1, single_enclosure=True, pixel_multiplier=1)
    removed = _plan(original, "edit_record", index=1, action="remove", position=1)
    assert displayid_records(original[128:256])[1].payload[0] & 0x80
    assert not displayid_records(original[256:])[0].payload[0] & 0x80
    assert removed[256:] == original[256:]
    _offline_only(original, removed)

    # If both tiles set the bit, an identical fallback keeps it. With no tile, DRM clears TILE.
    both = _plan(original, operation, extension=2, single_enclosure=True, pixel_multiplier=1)
    one = _plan(both, "remove_extension", index=2)
    validate_candidate(both, one)
    validate_candidate(one, _plan(one, "edit_record", index=1, action="remove", position=1))


def test_tile_loss_warning_survives_an_unrelated_generation_conflict() -> None:
    # LG 5B74 layout. The 2.x ContainerID remains in a 1.2 section during repair.
    container = bytes.fromhex("29 00 10 01234567 89ab 4def 8234 56789abcdef0")
    tile = bytes.fromhex("12 00 16 80 10 10 00 ff09 3f0b 0000000000 47534d 745b 01020304")
    original = _declaration_source(_section(container, tile, version=0x12, product=3))
    removed = _declaration_source(_section(container, version=0x12, product=3))
    review = review_document(original, removed)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert "DisplayID 0x29" in review["errors"][0]
    assert any("Linux DRM will lose the tile topology" in item for item in review["new_warnings"])


def test_tile_removal_without_substitution() -> None:
    pair = _pair(0x20)
    validate_candidate(pair, _plan(pair, "remove_extension", index=2))  # Identical fallback.
    original = _plan(pair, "set_displayid_tiled_topology", extension=2, column=1)
    validate_candidate(original, _plan(original, "set_monitor_name", name="Tile panel"))
    retained = _plan(original, "edit_record", index=1, action="remove", position=1)
    validate_candidate(original, retained)  # Removed only the shadowed tile.
    removed = _plan(retained, "remove_extension", index=2)
    validate_candidate(retained, removed)  # No tile left.
    warning = "Linux DRM will lose the tile topology"
    assert any(warning in item for item in review_document(retained, removed)["new_warnings"])
    assert not any(warning in item for item in review_document(original, retained)["warnings"])


@pytest.mark.parametrize("version", [0x20, 0x21])
def test_tile_selection_uses_first_structure_version(version: int) -> None:
    # Even an empty 1.x section selects tag 0x12. Only an exact 2.0 header selects 0x28.
    modern = _section(_MODERN[0], _MODERN[2], version=version)
    mixed = _declaration_source(_section(version=0x13), modern)
    exposed = _plan(mixed, "remove_extension", index=1)
    assert exposed[128:] == modern
    if version == 0x20:
        _offline_only(mixed, exposed)
    else:
        validate_candidate(mixed, exposed)


def test_duplicate_tiles_in_one_section_still_fail_export() -> None:
    original = _pair(0x13)
    duplicate = edit_document(original, [{
        "type": "edit_record", "params": {"index": 1, "action": "copy", "position": 0},
    }]).raw
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
            check(original, duplicate)
