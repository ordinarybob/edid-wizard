"""CRU 1.5.3 TiledDisplayTopologyClass read/write and Linux delivery boundaries."""

import pytest

from edid_wizard.editor import edit_document, inspect_document, review_document
from edid_wizard.layout import checksum_block, displayid_records
from edid_wizard.modifier.displayid import set_displayid_tiled_topology
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import tile_fields
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests import browser_workspace
from tests.test_base_extensions import _DUMMY, _INTERLACED, _declaration_source
from tests.test_did_conformance import _LEGACY, _MODERN, _fixed
from tests.test_displayid_records import _record, _section
from tests.test_organizer_browser import accept, current, dialog, dismiss, review, set_field, start, view

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _original(version=0x20):
    records = _LEGACY if version < 0x20 else _MODERN
    return _declaration_source(_section(records[0], records[2], version=version))


def _changed(raw, **params):
    return edit_document(raw, [{
        "type": "set_displayid_tiled_topology", "extension": 1, "params": {"cru_layout": True, **params},
    }]).raw


def _payload(raw):
    return displayid_records(raw[128:])[-1].payload


@pytest.mark.parametrize("version", [0x12, 0x13, 0x20, 0x21])
def test_cru_tile_grid_and_identifier_bytes(version):
    # Simultaneous high bits in all four counters. The ID stores product and serial little endian.
    origin = _original(version)
    raw = _changed(
        origin, columns=50, rows=35, column=33, row=20, tile_width=1920, tile_height=1080,
        manufacturer="414243", product_code=0xABCD, serial_number=0x10203040, single_enclosure=True,
        single_tile_behavior=3, partial_tile_behavior=1, pixel_multiplier=5,
        top_bezel=2, bottom_bezel=3, right_bezel=4, left_bezel=1,
    )
    wire = bytes.fromhex("cb 1203 e9 7f07 3704 05 02030401 414243 cdab 40302010")
    assert _payload(raw) == wire
    assert _changed(raw, manufacturer="414243") == raw
    assert raw[:128] == origin[:128] and sum(raw[128:]) % 256 == 0
    validate_draft(raw)
    with pytest.raises(ValueError):
        validate_candidate(origin, raw)
    extreme = _changed(
        raw, columns=64, rows=64, column=64, row=64, tile_width=65536, tile_height=1,
        pixel_multiplier=255, serial_number=0xFFFFFFFF,
    )
    assert _payload(extreme) == bytes.fromhex("cb ffffff ffff 0000 ff 02030401 414243 cdab ffffffff")


@pytest.mark.parametrize(("version", "change", "issue"), [
    (0x20, {"serial_number": 0}, "serial number"),
    (0x12, {"manufacturer": "0032FF"}, "three-letter"),
    (0x20, {"column": 3}, "outside grid"),
    (0x13, {"row": 64}, "outside grid"),
    (0x20, {"single_enclosure": True}, "pixel multiplier"),
    (0x20, {"right_bezel": 1}, "bezel sizes"),
    (0x13, {"right_bezel": 1}, "pixel multiplier"),
])
def test_cru_tile_draft_opens_for_repair_only(version, change, issue):
    origin = _original(version)
    raw = _changed(origin, **change)
    review_data = review_document(origin, raw)
    assert review_data["can_draft"] and not review_data["valid_export"] and not review_data["can_activate"]
    assert issue in review_data["errors"][0]
    values = inspect_document(parse_edid(raw))["extensions"][0]["records"][-1]["tile_fields"]
    for key, value in change.items():
        assert values[key] == (value - 1 if key in {"row", "column"} else value)
    validate_draft(raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=issue):
            check(origin, raw)
    repaired = _changed(raw, manufacturer="414243" if version < 0x20 else "012345", serial_number=1,
                        column=1, row=1, single_enclosure=False, right_bezel=0)
    assert repaired == origin
    validate_export(raw, repaired)


@pytest.mark.parametrize("version", [0x12, 0x13])
def test_cru_legacy_zero_serial_exports_but_multiple_enclosures_need_a_multiplier(version):
    raw = _declaration_source(_section(_LEGACY[0], version=version))
    draft = _changed(
        raw, create=True, columns=2, rows=1, column=1, row=1, tile_width=1920, tile_height=1080,
        manufacturer="ABC", product_code=0x1234,
    )
    assert _payload(draft) == b"\x89" + _LEGACY[2][4:-4] + bytes(4)
    validate_draft(draft)
    validate_export(raw, draft)
    with pytest.raises(ValueError, match="changed DisplayID record"):
        validate_candidate(raw, draft)
    multiple = _changed(draft, single_enclosure=False, single_tile_behavior=0, partial_tile_behavior=0, serial_number=1)
    assert multiple == _original(version)
    validate_draft(multiple)
    with pytest.raises(ValueError, match="multiple enclosures"):
        validate_export(draft, multiple)
    repaired = _changed(multiple, pixel_multiplier=1)
    validate_export(draft, repaired)
    assert _payload(repaired)[:9] == bytes.fromhex("40 10 00 00 7f07 3704 01")


def test_cru_tile_behavior_normalization_is_explicit():
    wire = bytes([0xBF]) + _LEGACY[2][4:]
    source = parse_edid(_declaration_source(_section(_record(0x12, wire), version=0x13)))
    normal = set_displayid_tiled_topology(source, product_code=0x3445)
    assert _payload(normal.raw)[0] == 0xBF
    cru = _changed(source.raw, product_code=0x3445)
    assert _payload(cru)[0] == 0x80 and _payload(cru)[1:] == _payload(normal.raw)[1:]
    # A two-tile grid ignores partial-operation bits. Three tiles require a valid code.
    two = _record(0x28, bytes([16]) + _MODERN[2][4:])
    validate_draft(_declaration_source(_section(_MODERN[0], two)))
    for capability in (4, 16, 32, 64):
        record = _record(0x28, bytes([capability, 0x20]) + _MODERN[2][5:])
        with pytest.raises(ValueError):
            validate_draft(_declaration_source(_section(_MODERN[0], record)))


@pytest.mark.parametrize(("capability", "location"), [(4, 0), (16, 0), (32, 0), (64, 0), (4, 0x30)])
def test_cru_tile_normalizes_supplier_record_for_checked_file_repair_only(capability, location):
    # Three tiles make the partial behavior meaningful. The fourth position is outside the grid.
    record = _record(0x28, bytes([capability, 0x20, location]) + _MODERN[2][6:])
    raw = _declaration_source(_section(_MODERN[0], record))
    with pytest.raises(ValueError):
        validate_draft(raw)
    with pytest.raises(ValueError):
        validate_export(raw, raw)
    repaired = _changed(raw, column=1)
    assert _payload(repaired) == bytes([0, 0x20, 0]) + _MODERN[2][6:]
    validate_export(raw, repaired)
    with pytest.raises(ValueError):
        validate_candidate(raw, repaired)


@pytest.mark.parametrize(("length", "flags"), [(21, 0), (23, 0), (22, 8)])
def test_cru_tile_repair_keeps_length_and_header_checks(length, flags):
    record = _record(0x28, _MODERN[2][3:].ljust(23, b"\0")[:length], flags)
    if length != 22:
        with pytest.raises(ValueError, match="needs 22 bytes"):
            tile_fields(record[3:], v2=True)
    raw = _declaration_source(_section(_MODERN[0], record))
    with pytest.raises(ValueError):
        validate_export(raw, _original())


@pytest.mark.parametrize("version", [0x13, 0x20])
@pytest.mark.parametrize(("flags", "tail"), [(1, b""), (8, b""), (0, b"\x12"), (3, b"\x00\x67\x89")])
def test_cru_tile_recovers_the_reviewed_prefix_only(version, flags, tail):
    identity, _, tile = _LEGACY if version < 0x20 else _MODERN
    supplier = _record(tile[0], tile[3:] + tail, flags)
    after = _record(0x7E, b"ABCsteady")

    def document(record):
        return _declaration_source(_section(identity, record, after, version=version))

    raw = document(supplier)
    with pytest.raises(ValueError):
        _changed(raw, serial_number=5)
    for index, observed in [(0, identity), (1, supplier[:-1]), (1, supplier[:-1] + bytes((supplier[-1] ^ 1,)))]:
        with pytest.raises(ValueError):
            _changed(raw, record_index=index, reviewed_tile=observed.hex())
    fixed = _changed(raw, record_index=1, reviewed_tile=supplier.hex(), serial_number=5)
    assert fixed == document(tile[:-4] + b"\x05\x00\x00\x00")
    review_data = review_document(raw, fixed)
    assert review_data["can_draft"] and not review_data["valid_export"] and not review_data["can_activate"]
    with pytest.raises(ValueError):
        _changed(fixed, record_index=1, reviewed_tile=supplier.hex())


def test_cru_tile_recovery_stops_at_unrelated_damage():
    tile = _record(0x28, _MODERN[2][3:] + b"extra")
    raw = _declaration_source(_section(_MODERN[0], tile))
    bad_checksum = raw[:-1] + bytes((raw[-1] ^ 1,))
    short = _record(0x28, tile[3:24])
    truncated = _declaration_source(_section(_MODERN[0], short))
    wrong_tag = _declaration_source(_section(_MODERN[0], _LEGACY[2]))
    for source, selected in ((bad_checksum, tile), (truncated, short), (wrong_tag, _LEGACY[2])):
        with pytest.raises(ValueError):
            _changed(source, record_index=1, reviewed_tile=selected.hex())
    broken = _declaration_source(_section(_MODERN[0], tile), _section(short, product=0))
    with pytest.raises(ValueError, match="Operation 1"):
        edit_document(broken, [
            {"type": "set_displayid_tiled_topology", "extension": 1,
             "params": {"cru_layout": True, "record_index": 1, "reviewed_tile": tile.hex()}},
            {"type": "remove_extension", "params": {"index": 2}},
        ])


def test_cru_tile_repeated_rows_require_the_selected_bytes_and_slot():
    first = _MODERN[2]
    second = first[:-4] + b"\x09\x00\x00\x00"
    source = _declaration_source(_section(_MODERN[0], first, second))
    for params in (
        {}, {"record_index": 2}, {"reviewed_tile": second.hex()}, {"record_index": 1, "reviewed_tile": second.hex()},
        {"record_index": 2, "reviewed_tile": second.hex(), "create": True},
        {"record_index": 2, "reviewed_tile": second.hex(), "cru_layout": False},
    ):
        with pytest.raises(ValueError):
            _changed(source, column=2, **params)
    draft = _changed(source, record_index=2, reviewed_tile=second.hex(), column=2)
    expected = second[:5] + b"\x10" + second[6:]
    assert draft == _declaration_source(_section(_MODERN[0], first, expected))
    with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
        validate_draft(draft)
    with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
        validate_draft(draft, edited_from=draft)
    other_base = checksum_block(draft[:23] + b"\x55" + draft[24:128])
    with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
        validate_draft(other_base + draft[128:], edited_from=draft)
    validate_draft(draft, edited_from=source)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
            check(_original(), draft)


@pytest.mark.parametrize("version", [0x13, 0x20])
def test_cru_tile_draft_follows_changed_rows_across_displayid_sections(version):
    tile = (_LEGACY if version == 0x13 else _MODERN)[2]
    changed = tile[:-4] + b"\x09\x00\x00\x00"
    duplicate = _section(tile, tile, version=version, product=0)
    empty = _section(version=version, product=0)
    original = _declaration_source(duplicate, empty)
    edited = _declaration_source(empty, _section(tile, changed, version=version, product=0))
    validate_draft(edited, edited_from=original)
    for candidate in (
        _declaration_source(empty, duplicate),
        _declaration_source(_section(tile, changed, version=version, product=0), duplicate),
    ):
        with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
            validate_draft(candidate, edited_from=original)
    with pytest.raises(ValueError, match="Duplicate DisplayID tile topology"):
        validate_candidate(_declaration_source(empty, empty), edited)


def _duplicate_edit(new_section):
    steps = []
    if new_section:
        steps.append({"type": "add_extension", "params": {"kind": "displayid-2"}})
        for record in (_MODERN[0], _MODERN[2]):
            steps.append({"type": "edit_record", "params": {"action": "add", "index": 1, "wire": record.hex()}})
    steps.append({"type": "edit_record", "params": {"action": "copy", "index": 1, "position": 1}})
    section = _fixed if new_section else _section
    expected = _declaration_source(section(_MODERN[0], _MODERN[2], _MODERN[2]))
    original = _declaration_source() if new_section else _original()
    return original, steps, expected


@pytest.mark.parametrize("new_section", [False, True])
def test_cru_tile_duplicates_cli_requires_an_edited_offline_draft(tmp_path, new_section):
    import json

    from edid_wizard import cli

    source, plan, target = (tmp_path / name for name in ("panel.bin", "tile.json", "output.bin"))
    original, steps, duplicate = _duplicate_edit(new_section)
    source.write_bytes(original)
    plan.write_text(json.dumps(steps), encoding="utf-8")
    args = ["modify", str(source), "--plan", str(plan), "-o", str(target), "--confirm"]
    assert cli.main(args) != 0 and not target.exists()
    assert cli.main([*args, "--draft"]) == 0 and target.read_bytes() == duplicate
    assert source.read_bytes() == original
    copied = tmp_path / "unchanged.bin"
    assert cli.main(["modify", str(target), "-o", str(copied), "--draft", "--confirm"]) != 0
    assert not copied.exists()


@pytest.mark.parametrize("new_section", [False, True])
def test_cru_tile_duplicates_download_needs_a_reviewed_tile_change(new_section):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    original, steps, duplicate = _duplicate_edit(new_section)
    raw = original.hex()
    result = client.post("/api/modify", json={"edid_hex": raw, "modifications": steps}).json
    assert result["review"]["can_draft"] and not result["review"]["can_activate"]
    ticket = delivery(result, raw)
    assert client.post("/api/export", json=ticket).status_code == 400
    draft = client.post("/api/export", json={**ticket, "draft": True})
    assert draft.data == duplicate
    opened = client.post("/api/parse", json={"edid_hex": draft.data.hex()}).json
    assert not opened["review"]["can_draft"]
    assert client.post("/api/export", json={**delivery(opened), "draft": True}).status_code == 400


@pytest.mark.parametrize("params", [
    {"column": 0}, {"row": 65}, {"columns": 65}, {"tile_height": 65537}, {"serial_number": -1},
    {"manufacturer": "XXXXXX"}, {"manufacturer": "ABC"}, {"product_code": 65536},
    {"single_tile_behavior": 4}, {"partial_tile_behavior": 2}, {"cru_layout": 1},
])
def test_cru_tile_field_limits(params):
    with pytest.raises(ValueError):
        _changed(_original(), **params)


def _open_tile_layout(page):
    details = dialog(page).locator("details.ew-cru-details").filter(has_text="Compatibility layout options")
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


def _select_tile_control(page):
    menu = page.get_by_label("DisplayID controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Tiled display layout")


@pytest.mark.e2e
@pytest.mark.parametrize(("columns", "rows", "column", "row", "label"), [
    (1, 1, 1, 1, "1 × 1"), (2, 1, 2, 1, "2 × 1 (right)"), (3, 1, 2, 1, "3 × 1 (center)"),
    (1, 2, 1, 1, "1 × 2 (top)"), (1, 3, 1, 2, "1 × 3 (middle)"),
    (52, 34, 48, 22, "52 × 34 (column 48, row 22)"),
    (1, 2, 2, 1, "1 × 2 (column 2, row 1 outside grid)"),
])
def test_cru_tile_row_identifies_layout_and_position(display_page, columns, rows, column, row, label):
    raw = _changed(_original(), columns=columns, rows=rows, column=column, row=row)
    page = start(display_page, raw)
    view(page, "extensions")
    record = page.locator("#organizer .ew-record", has_text="Tiled display")
    assert label in record.inner_text()
    record.get_by_role("button", name="Edit", exact=True).click()
    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    assert dialog(page).locator("[data-field=column]").input_value() == str(column)
    assert dialog(page).locator("[data-field=row]").input_value() == str(row)
    dismiss(page)
    assert current(page) == raw


@pytest.mark.e2e
@pytest.mark.parametrize(("remaining", "present"), [(24, False), (25, False), (0, True)])
def test_cru_tile_creation_checks_space_without_blocking_edit(display_page, remaining, present):
    records = [_MODERN[0], _MODERN[2]] if present else [_MODERN[0]]
    space = 121 - sum(map(len, records)) - remaining
    records.append(_record(0x7E, b"ABC" + bytes(space - 6)))
    raw = _declaration_source(_section(*records))
    page = start(display_page, raw)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    choice = menu.locator("option", has_text="Tiled display layout")
    if present or remaining >= 25:
        assert choice.is_enabled()
        browser_workspace.select_option_matching(menu, "Tiled display layout")
        _open_tile_layout(page)
        set_field(page, "tile_layout", "cru")
        assert dialog(page).locator("[data-field=columns]").input_value() == ("2" if present else "1")
        dismiss(page)
    else:
        assert choice.is_disabled()
        assert "needs 25 free bytes" in page.locator("#organizer").inner_text()
    assert current(page) == raw


@pytest.mark.e2e
@pytest.mark.parametrize(("tiles", "reason"), [
    ((_LEGACY[2],), "different DisplayID version"),
    ((_record(0x28, _MODERN[2][3:-1]),), "Unsupported tile header"),
])
def test_cru_tile_uneditable_rows_keep_raw_actions(display_page, tiles, reason):
    raw = _declaration_source(_section(_MODERN[0], *tiles))
    page = start(display_page, raw)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    assert menu.locator("option", has_text="Tiled display layout").is_disabled()
    assert reason in page.locator("#organizer").inner_text()
    assert not page.locator("#organizer [data-operation=set_displayid_tiled_topology]").count()
    record = page.locator("#organizer .ew-record", has_text="Tiled display").first
    record.get_by_label("Record…", exact=True).select_option(label="Edit hex bytes")
    assert dialog(page).locator("[data-field=wire]").input_value() == tiles[0].hex()
    dismiss(page)
    assert current(page) == raw


@pytest.mark.e2e
@pytest.mark.parametrize(("flags", "tail"), [(1, b""), (8, b""), (0, b"\xFE\x34")])
def test_cru_tile_review_requires_confirmation_of_header_and_tail(display_page, flags, tail):
    tile = _record(0x28, _MODERN[2][3:] + tail, flags)
    source = _declaration_source(_section(_MODERN[0], tile))
    page = start(display_page, source)
    view(page, "extensions")
    entry = page.locator("#organizer .ew-record", has_text="Tiled display")
    entry.get_by_label("Record…", exact=True).select_option(label="Edit hex bytes")
    assert dialog(page).locator("[data-field=wire]").input_value() == tile.hex()
    dismiss(page)
    _select_tile_control(page)
    d = dialog(page)
    assert d.locator("[data-field=tile_layout]").is_disabled()
    assert d.locator("[data-field=serial_number]").input_value() == "1"
    assert tile[:3].hex().upper() + " to 280016" in d.inner_text()
    if tail:
        assert "Discard trailing bytes FE34" in d.inner_text()
    d.get_by_role("button", name="Review changes").click()
    assert "Confirm the tile bytes" in d.locator(".ew-error").inner_text()
    d.locator("#confirm-tile-loss").check()
    assert "requires an offline draft" in review(page)
    dismiss(page)
    assert current(page) == source
    entry.get_by_role("button", name="Edit", exact=True).click()
    assert not d.locator("#confirm-tile-loss").is_checked()
    d.locator("#confirm-tile-loss").check()
    review(page)
    accept(page, draft=True)
    assert current(page) == _original()


@pytest.mark.e2e
def test_cru_tile_duplicate_and_edit_one_row_by_position(display_page):
    page = start(display_page, _original())
    view(page, "extensions")
    records = page.locator("#organizer .ew-record", has_text="Tiled display")
    records.first.get_by_label("Record…", exact=True).select_option(label="Duplicate")
    review(page, direct=True)
    accept(page, draft=True)
    assert records.count() == 2
    menu = page.get_by_label("DisplayID controls…", exact=True)
    assert menu.locator("option", has_text="Tiled display layout").is_disabled()
    records.last.get_by_role("button", name="Edit", exact=True).click()
    set_field(page, "serial_number", 9)
    assert "Other tile records stay unchanged" in review(page)
    accept(page, draft=True)
    second = _MODERN[2][:-4] + b"\x09\x00\x00\x00"
    assert current(page) == _declaration_source(_section(_MODERN[0], _MODERN[2], second))
    for index, serial in enumerate(("1", "9")):
        records.nth(index).get_by_role("button", name="Edit", exact=True).click()
        assert dialog(page).locator("[data-field=serial_number]").input_value() == serial
        dismiss(page)


@pytest.mark.e2e
def test_legacy_tile_keeps_capability_bits_until_cru_layout_is_selected(display_page):
    # Keep single-tile code 3, the ignored two-tile behavior bits and legacy bit 5.
    payload = bytes([0xBB]) + _LEGACY[2][4:]
    raw = _declaration_source(_section(_LEGACY[0], _record(0x12, payload), version=0x12))
    page = start(display_page, raw)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Tiled display layout")
    _open_tile_layout(page)
    assert dialog(page).locator("[data-field=tile_layout]").input_value() == "native"
    assert "DisplayID 1.x allows a serial number of zero" in dialog(page).inner_text()
    set_field(page, "product_code", "0x3445")
    review(page)
    assert current(page) == raw
    accept(page)
    edited = payload[:16] + bytes.fromhex("45 34") + payload[18:]
    assert _payload(current(page)) == edited

    browser_workspace.select_option_matching(menu, "Tiled display layout")
    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    assert "Saving clears reserved tile capability bit 5" in dialog(page).inner_text()
    assert "Multiple enclosures require a pixel multiplier" in dialog(page).inner_text()
    review(page)
    accept(page)
    assert _payload(current(page)) == bytes([0x83]) + edited[1:]


@pytest.mark.e2e
def test_cru_tile_reserved_capability_reopens_for_reviewed_repair(display_page):
    tile = _record(0x28, bytes([32]) + _MODERN[2][4:])
    raw = _declaration_source(_section(_MODERN[0], tile))
    page = start(display_page, raw)
    view(page, "extensions")
    _select_tile_control(page)
    assert dialog(page).locator("[data-field=tile_layout]").input_value() == "cru"
    assert "Saving clears reserved tile capability bit 5" in dialog(page).inner_text()
    review(page)
    assert current(page) == raw
    accept(page)
    assert current(page) == _original()


@pytest.mark.e2e
def test_cru_initial_tile_marks_default_size_when_base_has_no_detailed_timing(display_page):
    base = _declaration_source(_section(version=0x13))
    raw = checksum_block(base[:54] + _DUMMY * 4 + base[126:128]) + base[128:]
    page = start(display_page, raw)
    view(page, "extensions")
    _select_tile_control(page)
    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    d = dialog(page)
    assert "default size of 1024 × 768" in d.inner_text()
    assert d.locator("[data-field=tile_width]").input_value() == "1024"
    assert d.locator("[data-field=tile_height]").input_value() == "768"
    dismiss(page)
    assert current(page) == raw


@pytest.mark.e2e
@pytest.mark.parametrize("version", [0x13, 0x20])
def test_cru_initial_tile_preserves_nonletter_pnp_bytes_in_hex(display_page, version):
    base = _declaration_source(_section(version=version))
    raw = checksum_block(base[:8] + b"\0\0" + base[10:128]) + base[128:]
    assert parse_edid(raw).base.manufacturer_id == "@@@"
    page = start(display_page, raw)
    view(page, "extensions")
    _select_tile_control(page)
    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    d = dialog(page)
    assert "Invalid base manufacturer ID" in d.inner_text()
    assert d.locator("[data-field=manufacturer]").input_value() == "404040"
    dismiss(page)
    assert current(page) == raw


@pytest.mark.e2e
def test_cru_initial_tile_uses_height_of_one_interlaced_field(display_page):
    base = _declaration_source(_section(version=0x13))
    origin = checksum_block(base[:54] + _INTERLACED + base[72:128]) + base[128:]
    page = start(display_page, origin)
    view(page, "extensions")
    _select_tile_control(page)
    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    d = dialog(page)
    assert d.locator("[data-field=tile_width]").input_value() == "1920"
    assert d.locator("[data-field=tile_height]").input_value() == "540"
    dismiss(page)
    assert current(page) == origin


@pytest.mark.e2e
@pytest.mark.parametrize("version", [0x13, 0x20])
def test_cru_tile_editor_create_reopen_and_fix(display_page, version):
    origin = _declaration_source(_section((_LEGACY if version < 0x20 else _MODERN)[0], version=version))
    base = parse_edid(origin).base
    page = start(display_page, origin)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Tiled display layout")
    d = dialog(page)

    def value(name):
        return d.locator(f"[data-field={name}]").input_value()

    _open_tile_layout(page)
    set_field(page, "tile_layout", "cru")
    vendor = base.manufacturer_id
    assert value("manufacturer") == (vendor if version < 0x20 else vendor.encode().hex().upper())
    assert value("product_code") == f"0x{base.model_code:04X}"
    assert value("column") == value("row") == "1"
    assert value("tile_width") == str(base.detailed_timings[0].h_active)
    assert value("single_tile_behavior") == value("partial_tile_behavior") == "1"
    for key, item in {"manufacturer": "12ab34", "product_code": "0xABCD", "serial_number": "",
                      "column": "2", "columns": "2", "pixel_multiplier": 2, "top_bezel": 4}.items():
        set_field(page, key, item)
    review(page)
    assert current(page) == origin
    accept(page, draft=True)
    draft = current(page)
    assert _payload(draft)[0:4] == bytes.fromhex("c9 10 10 00")
    assert _payload(draft)[8:] == bytes.fromhex("02 04000000 12ab34 cdab 00000000")
    browser_workspace.select_option_matching(menu, "Tiled display layout")
    _open_tile_layout(page)
    assert value("tile_layout") == "cru" and value("serial_number") == ""
    assert value("manufacturer") == "12AB34" and value("column") == "2"
    set_field(page, "serial_number", 42)
    set_field(page, "manufacturer", "ABC" if version < 0x20 else "012345")
    review(page)
    dismiss(page)
    assert current(page) == draft
    browser_workspace.select_option_matching(menu, "Tiled display layout")
    _open_tile_layout(page)
    set_field(page, "serial_number", 42)
    set_field(page, "manufacturer", "ABC" if version < 0x20 else "012345")
    review(page)
    accept(page)
    assert parse_edid(current(page)).displayid.tiled_topology.serial_number == 42
