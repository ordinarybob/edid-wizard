"""Type VIII editing uses logical DMT IDs and shows the encoded VESA standard pairs."""

import pytest

from edid_wizard.editor import edit_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import add_extension, edit_record
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests.test_organizer_browser import accept, clean, control, current, dialog, review, set_field, start, view

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page


def _base():
    data = clean().raw
    return parse_edid(checksum_block(data[:50] + bytes.fromhex("9500a940") + data[54:]))


@pytest.mark.parametrize(("kind", "op", "menu", "label"), [
    ("cta", "set_cta_type8", "CTA controls…", "Type VIII timing codes"),
    ("displayid-2", "set_displayid_codes", "DisplayID controls…", "DisplayID resolution codes"),
])
def test_choose_dmt_pair_and_edit_existing_wide_list(display_page, kind, op, menu, label):
    source = add_extension(_base(), kind)
    page = start(display_page, source.raw)
    view(page, "extensions")
    browser_workspace.select_option_matching(page.get_by_label(menu, exact=True), label)
    set_field(page, "wide", "true")
    picker = dialog(page).get_by_label("Append DMT resolution")
    assert "B3 0F" in picker.locator('[value="59"]').inner_text()
    assert not picker.locator('[value="1"]').count()
    picker.select_option("59")
    assert dialog(page).locator('[data-field="codes"]').input_value() == "59"
    review(page)
    accept(page)
    expected = edit_document(source.raw, [{
        "type": op, "extension": 1, "params": {"codes": [59], "create": True, "wide": True},
    }])
    assert current(page) == expected.raw
    assert bytes.fromhex("b3 0f") in expected.extensions[0].raw
    control(page, op).first.click()
    assert dialog(page).locator('[data-field="codes"]').input_value() == "59"
    assert picker.locator('[value="59"]').is_disabled()
    picker.select_option("60")
    review(page)
    accept(page)
    assert bytes.fromhex("b3 0f b3 19") in current(page)[128:]


@pytest.mark.parametrize("kind,tag,flags", [
    ("displayid-1", 6, 1), ("displayid-1", 8, 0),
    ("displayid-2", 0x23, 0), ("displayid-2", 0x23, 0x40),
])
def test_undecoded_code_list_does_not_redirect_add_or_edit(display_page, kind, tag, flags):
    def wire(code):
        payload = (1 << (code - 1)).to_bytes(8, "little") if tag == 8 else bytes([code])
        return bytes([tag, flags, len(payload)]) + payload

    source = add_extension(_base(), kind)
    unknown = bytes([tag, (flags & 0xC0) | 2, 1, 4])
    for record in (unknown, wire(59)):
        source = edit_record(source, 1, "add", wire=record)
    page = start(display_page, source.raw)
    view(page, "extensions")
    edits = control(page, "set_displayid_codes")
    assert edits.count() == 1
    browser_workspace.select_option_matching(
        page.get_by_label("DisplayID controls…", exact=True), "DisplayID resolution codes",
    )
    if tag == 8 or flags == 0x40:
        set_field(page, "family", "cta")
    if tag == 8:
        set_field(page, "bitmap", "true")
    set_field(page, "codes", "60")
    review(page)
    accept(page, draft=True)
    added = edit_record(source, 1, "add", wire=wire(60))
    assert current(page) == added.raw and edits.count() == 2
    edits.last.click()
    assert dialog(page).locator('[data-field="codes"]').input_value() == "60"
    set_field(page, "codes", "58")
    review(page)
    accept(page, draft=True)
    assert current(page) == edit_record(added, 1, "replace", position=2, wire=wire(58)).raw


def test_adding_a_second_displayid_code_list_does_not_replace_the_first(display_page):
    source = add_extension(_base(), "displayid-2")
    first = edit_document(source.raw, [{
        "type": "set_displayid_codes", "extension": 1, "params": {"codes": [59], "create": True},
    }])
    page = start(display_page, first.raw)
    view(page, "extensions")
    browser_workspace.select_option_matching(
        page.get_by_label("DisplayID controls…", exact=True), "DisplayID resolution codes",
    )
    set_field(page, "family", "cta")
    assert not dialog(page).locator('[data-field="wide"]').is_visible()
    assert not dialog(page).get_by_label("Append DMT resolution").is_visible()
    set_field(page, "family", "dmt")
    dialog(page).get_by_label("Append DMT resolution").select_option("60")
    review(page)
    accept(page)
    document = parse_edid(current(page))
    assert [list(item.codes) for item in document.displayid.code_lists] == [[59], [60]]
