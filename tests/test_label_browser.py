"""The editor preserves physical positions and Unicode when managing local display labels."""

import pytest

from edid_wizard.diff import compare_documents
from edid_wizard.editor import edit_document
from edid_wizard.layout import checksum_block
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests.test_displayid_records import _UNRELATED, _did, _record
from tests.test_organizer_browser import accept, clean, control, current, dialog, review, set_field, start, view

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page


def test_localized_text_add_edit_and_remove_are_exact(display_page):
    original = clean()
    page = start(display_page, original.raw)
    view(page, "extensions")
    fields = dict(language="JPN", country=392, encoding="UTF-16BE", manufacturer="表示", model="画面", serial="一")
    page.get_by_label("New extension type").select_option("localized")
    control(page, "add_localized_table").click()
    for name, value in fields.items():
        set_field(page, name, value)
    review(page)
    accept(page)
    expected = edit_document(original.raw, [{"type": "add_localized_table", "params": fields}])
    assert current(page) == expected.raw
    assert "画面" in page.locator("#organizer").inner_text()
    assert not page.locator("#organizer .ew-selected").get_by_text("Duplicate", exact=True).count()
    control(page, "set_localized_strings").click()
    assert dialog(page).locator('[data-field="model"]').input_value() == "画面"
    set_field(page, "serial", "")
    set_field(page, "model", "表示器")
    review(page)
    accept(page)
    result = parse_edid(current(page))
    table = result.extension(1).decoded.tables[0]
    assert (table.manufacturer, table.model, table.serial) == ("表示", "表示器", "")
    assert "localized" in str(compare_documents(expected, result))
    page.get_by_role("button", name="Insert before").click()
    set_field(page, "model", "Neutral <canvas>")
    review(page)
    accept(page)
    tables = parse_edid(current(page)).extension(1).decoded.tables
    assert [t.model for t in tables] == ["Neutral <canvas>", "表示器"]
    assert page.locator("#organizer canvas").count() == 0
    control(page, "remove_localized_table").first.click()
    review(page, direct=True)
    accept(page)
    assert current(page) == result.raw


def test_display_information_distinguishes_link_clocks_from_modes(display_page):
    first = checksum_block(clean().raw[:126] + b"\x01\x00")
    fields = bytes.fromhex("40 01 02 41 00 00 00 D0 24 19 A5 00 FF FF")
    source = first + checksum_block(fields.ljust(128, b"\0"))
    page = start(display_page, source)
    view(page, "extensions")
    page.locator(".ew-block-link", has_text="DI-EXT").click()
    text = page.locator("#organizer").inner_text()
    assert "DVI single link" in text
    assert "25 MHz" in text and "165 MHz" in text
    assert "Interlaced video" in text
    page.get_by_text("Display properties and capabilities", exact=True).click()
    assert not display_page.errors
    assert current(page) == source


def test_transfer_fields_match_physical_records_without_showing_the_last_twice(display_page):
    first = _record(0x0E, bytes.fromhex("80 02 00"), 0x11)
    text = _record(0x0B, b"Panel")
    last = _record(0x0E, bytes.fromhex("80 01"), 0x21)
    opaque = _record(0x0E, bytes.fromhex("80 02 11"), 0x32)
    source = _did(first, text, last, opaque, version=0x12).raw
    expected = [
        "Transfer ID 1 · Sampled · 1 curve · Payload 80 02 00",
        "Transfer ID 2 · No supported transfer data · Payload 80 01",
        "Undecoded header 0x32 · No supported transfer data · Payload 80 02 11",
    ]
    page = start(display_page, source)
    view(page, "extensions")
    page.locator(".ew-block-link", has_text="DisplayID 1.2").click()
    records = page.locator("#organizer .ew-record").filter(has_text="Transfer characteristics")
    assert records.locator(".ew-description strong").all_text_contents() == [
        f"{i} · Transfer characteristics" for i in (1, 3, 4)
    ]
    assert records.locator(".ew-note").all_inner_texts() == expected
    view(page, "timings")
    fields = page.locator("#document-fields")
    fields.get_by_text("Extension 1 · DisplayID 1.2", exact=True).click()
    rows = fields.locator("tr", has_text="Transfer curves · Record")
    assert rows.locator("th").all_text_contents() == [f"Transfer curves · Record {i}" for i in (0, 2, 3)]
    assert rows.locator("td").all_text_contents() == expected
    assert not fields.get_by_text("Eotf", exact=True).count()
    last_offset = 133 + len(first) + len(text)
    for i, (start_at, record) in enumerate([(133, first), (last_offset, last), (last_offset + len(last), opaque)]):
        rows.nth(i).focus()
        highlighted = page.locator("#hex-viewer .byte-focus").evaluate_all(
            "nodes => nodes.map(n => Number(n.dataset.offset))"
        )
        assert highlighted == list(range(start_at, start_at + len(record)))
    assert current(page) == source and not display_page.errors


def test_sdr_brightness_fields_keep_unspecified_values_and_highlight_each_pair(display_page):
    record = _record(0x2E, bytes.fromhex("01 00 00 80 00 60"))
    source = _did(_UNRELATED, record).raw
    page = start(display_page, source)
    view(page, "timings")
    fields = page.locator("#document-fields")
    fields.get_by_text("Extension 1 · DisplayID 2.0", exact=True).click()
    fields.get_by_text("SDR brightness · Record 1", exact=True).click()
    payload_start = 128 + 5 + len(_UNRELATED) + 3
    first = fields.locator(f'tr[data-start="{payload_start}"]')

    def highlighted():
        focused = page.locator("#hex-viewer .byte-focus")
        return focused.evaluate_all("nodes => nodes.map(n => Number(n.dataset.offset))")

    for i, (heading, value) in enumerate([
        ("Minimum SDR luminance (full coverage, cd/m²)", "5.960464477539063e-8"),
        ("Maximum suggested SDR luminance (full coverage, cd/m²)", "unspecified"),
        ("Maximum boost SDR luminance (cd/m²)", "512"),
    ]):
        offset = payload_start + 2 * i
        row = fields.locator(f'tr[data-start="{offset}"]')
        assert row.locator("th").inner_text() == heading
        assert row.locator("td").inner_text() == value
        if i == 0:
            row.focus()
        else:
            page.keyboard.press("Tab")
        assert row.evaluate("row => row === document.activeElement")
        if i == 1:
            # Scrolling the next row into view can put the first row under a stationary pointer.
            first.dispatch_event("pointerover", {"pointerType": "mouse"})
        assert highlighted() == [offset, offset + 1]

    outside = page.locator("#mode-toggle-expert")
    outside.hover()
    first.hover()
    assert highlighted() == [payload_start, payload_start + 1]
    outside.hover()
    assert highlighted() == [payload_start + 4, payload_start + 5]
    first.click()
    assert highlighted() == [payload_start, payload_start + 1]
    assert current(page) == source
    assert not display_page.errors
