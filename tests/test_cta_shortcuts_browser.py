"""CTA controls edit the same physical record as the individual Edit button."""

import pytest

from tests import browser_workspace
from tests import test_organizer_browser as ui
from tests.test_cru_interchange_parity import _edid
from tests.test_displayid_records import _record, _section
from tests.test_video_references import _cta

pytestmark = pytest.mark.e2e
browser = ui.browser
display_page = ui.display_page


@pytest.mark.parametrize(("label", "before", "field", "old", "new", "after", "nested"), [
    ("FreeSync range", "68 1a 00 00 01 00 28 78 00", "max_hz", "120", "100",
     "68 1a 00 00 01 00 28 64 00", False),
    ("HDMI audio", "eb 12 06 01 01 0b 04 04 0f 00 00 10", "max_streams", "3", "2",
     "eb 12 05 01 01 0b 04 04 0f 00 00 10", False),
    ("InfoFrame priorities", "e4 20 00 02 02", "additional_vsifs", "2", "1", "e4 20 00 01 02", True),
    ("Dynamic HDR metadata", "e5 07 03 01 00 01", "flags_hex", "01", "02", "e5 07 03 01 00 02", False),
    ("Video formats and optimized timings", "c4 02 08 00 01", "rates", "48", "30, 60", "c4 02 08 83 00", False),
    ("Video preference order", "e2 0d 10", "references", "16", "4, 16", "e3 0d 04 10", False),
    ("4:2:0 capability map", "e2 0f 01", "svd_indices", "0", "1", "e2 0f 02", False),
], ids=["freesync", "hdmi-audio", "nested-infoframes", "dynamic-hdr", "formats", "preferences", "420-map"])
def test_cta_shortcuts_edit_the_existing_record(display_page, label, before, field, old, new, after, nested):
    def document(wire):
        # Keep both video codes ahead of the target so record zero is never correct.
        rows = "42 10 04 " + wire
        if nested:
            return _edid(_section(_record(0x81, b"\x41\x01"), _record(0x81, bytes.fromhex(rows))))
        return _edid(_cta(rows))

    original = document(before)
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    area = page.locator("#organizer")
    if nested:
        area = area.locator(".ew-record").filter(has_text="CTA collection").last
        if not area.get_by_label("CTA controls…", exact=True).is_visible():
            area.locator("summary").first.click()
    browser_workspace.select_option_matching(area.get_by_label("CTA controls…", exact=True), label)
    if label == "4:2:0 capability map":
        box0 = ui.dialog(page).locator('[data-svd-index="0"]')
        box1 = ui.dialog(page).locator('[data-svd-index="1"]')
        assert box0.is_checked() and not box1.is_checked()
        box0.uncheck()
        box1.check()
    elif label == "Video preference order":
        first = ui.dialog(page).get_by_label("Preferred video format 1", exact=True)
        assert first.input_value() == old
        ui.dialog(page).get_by_role("button", name="+ Add preference", exact=True).click()
        ui.dialog(page).get_by_label("Preferred video format 2", exact=True).select_option("4")
        ui.dialog(page).get_by_role("button", name="Move preference 2 up", exact=True).click()
    else:
        assert ui.dialog(page).locator(f"[data-field={field}]").input_value() == old
        ui.set_field(page, field, new)
    ui._check_and_apply(page, original, document(after))
    op, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert op["extension"] == 1 and op.get("collection") == (1 if nested else None)
    assert op["params"]["record_index"] == 1
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.parametrize("shortcut", [False, True], ids=["row", "shortcut"])
def test_freesync_leave_unchanged_preserves_disabled_flag(display_page, shortcut):
    original = _edid(_cta("41 10 68 1a 00 00 01 00 28 78 00"))
    expected = _edid(_cta("41 10 68 1a 00 00 01 00 28 64 00"))
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    if shortcut:
        browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "FreeSync range")
    else:
        ui.control(page, "set_freesync_range").click()

    enabled = ui.dialog(page).get_by_label("Enabled", exact=True)
    assert enabled.input_value() == "false"
    enabled.select_option(label="Yes")
    enabled.select_option(label="Leave unchanged")
    ui.set_field(page, "max_hz", 100)
    ui._check_and_apply(page, original, expected)
    op, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert op["params"]["record_index"] == 1 and op["params"]["enabled"] is False
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.parametrize(("wire", "count", "add", "shortcut", "fields", "extra"), [
    ("5f" + bytes(range(1, 32)).hex(), 31, "Add TV resolution", "Add video mode", {"vic": 32}, "41 20"),
    ("ff 0e" + bytes(range(1, 31)).hex(), 30, "Add 4:2:0-only resolution", "4:2:0-only TV resolutions",
     {"vics": "97"}, "e2 0e 61"),
    ("3e 110410 190410 210410 290410 310410 390410 410410 490400 510400 590400", 10,
     "Add audio format", "Add audio format",
     {"format_code": 1, "channels": 2, "sample_rates_khz": 48, "bit_depths": 16}, "23 09 04 01"),
], ids=["31-vics", "30-y420", "10-sads"])
def test_full_cta_list_disables_row_add_but_allows_new_list(display_page, wire, count, add, shortcut, fields, extra):
    original = _edid(_cta(wire))
    expected = _edid(_cta(wire + " " + extra))
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator("summary", has_text=f"Show {count} ").click()
    items = panel.locator(".ew-sublist")
    direct = items.get_by_role("button", name=add, exact=True)
    assert direct.is_visible() and direct.is_disabled()
    edits = items.get_by_role("button", name="Edit", exact=True)
    assert edits.count() == count and edits.first.is_enabled() and edits.last.is_enabled()
    assert f"CTA controls… → {shortcut}" in items.inner_text()

    browser_workspace.select_option_matching(panel.get_by_label("CTA controls…", exact=True), shortcut)
    destination = ui.dialog(page).get_by_label("Destination list", exact=True)
    if "vics" in fields:
        # The 4:2:0-only shortcut creates a separate list directly.
        assert not destination.count()
    else:
        assert destination.locator('option[value="0"]').is_disabled()
        destination.select_option(label="New list")
    for name, value in fields.items():
        ui.set_field(page, name, value)
    ui.review(page)
    assert ui.current(page) == original
    op, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert op["params"]["create"] is True and "record_index" not in op["params"]
    draft = ui.dialog(page).get_by_role("button", name="Keep as offline draft").is_visible()
    ui.accept(page, draft=draft)
    assert ui.current(page) == expected
    assert not display_page.bodies("/api/write") and not display_page.errors


_VISION_V0 = "46d000" + "00" * 17
_VISION_V2 = "46 d0 00 40 00 00 00 00 00 00"


@pytest.mark.parametrize(("shortcut", "header", "payload", "patched", "other"), [
    (False, "f5", _VISION_V0, "46d000" + "00" * 13 + "48018400", _VISION_V2),
    (True, "eb", _VISION_V2, "46d000 40 08 08 00 00 00 00", _VISION_V0),
], ids=["row-v0", "shortcut-v2"])
def test_dolby_vision_pq_fields_follow_the_complete_payload(display_page, shortcut, header, payload, patched, other):
    def document(tag, data):
        return _edid(_cta(f"41 10 {tag} 01 {data}"))

    version_one = "46d000 20 00 00 00 00 00 00"
    original = document("eb", version_one)
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    if shortcut:
        browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Dolby vision")
    else:
        ui.control(page, "set_dolby_vision").click()

    def hints():
        form = ui.dialog(page)
        return (
            form.locator("[data-field=global_dimming] option").first.text_content(),
            form.locator("[data-field=yuv422_12bit] option").first.text_content(),
            form.locator("[data-field=target_min_pq]").get_attribute("placeholder"),
            form.locator("[data-field=target_max_pq]").get_attribute("placeholder"),
        )

    def check_empty_pq(available):
        for name in ("target_min_pq", "target_max_pq"):
            field = ui.dialog(page).locator(f"[data-field={name}]")
            assert field.is_visible() == available and field.is_enabled() == available
            assert field.input_value() == ""

    def open_payload():
        payload_box = ui.dialog(page).locator("[data-field=payload]")
        if not payload_box.is_visible():
            ui.dialog(page).locator("summary", has_text="Replace complete payload").click()

    def enter_pq():
        open_payload()
        ui.set_field(page, "payload", payload)
        check_empty_pq(True)
        assert hints() == ("Use payload value",) * 4
        ui.set_field(page, "target_min_pq", 20)
        ui.set_field(page, "target_max_pq", 2120)

    check_empty_pq(False)
    open_payload()
    ui.set_field(page, "payload", payload[:-2])
    check_empty_pq(False)
    enter_pq()
    # Revert to v1 either explicitly or by clearing the replacement.
    ui.set_field(page, "payload", version_one if shortcut else "")
    check_empty_pq(False)
    ui.set_field(page, "global_dimming", "true")
    ui.set_field(page, "yuv422_12bit", "true")
    changed = document("eb", "46d000 21 01 00 00 00 00 00")
    ui._check_and_apply(page, original, changed)
    op, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert op["params"]["record_index"] == 1
    assert not {"target_min_pq", "target_max_pq"}.intersection(op["params"])

    ui.control(page, "set_dolby_vision").click()
    assert hints()[:2] == ("Current Yes", "Current Yes")
    enter_pq()
    # The same PQ pair uses shared nibbles in v0 and two stepped codes in v2.
    ui._check_and_apply(page, changed, document(header, patched))
    ui.control(page, "set_dolby_vision").click()
    ui.dialog(page).get_by_label("Target luminance input", exact=True).select_option("pq")
    check_empty_pq(True)
    current = ("Current No", "Current No", "Current 20", "Current 2120")
    assert hints() == current

    # Switching between two PQ layouts changes the defaults but keeps explicit choices.
    choices = {"global_dimming": "true", "target_min_pq": "40", "target_max_pq": "2185"}
    for name, value in choices.items():
        ui.set_field(page, name, value)
    open_payload()
    for replacement, expected in ((other, ("Use payload value",) * 4), ("", current)):
        ui.set_field(page, "payload", replacement)
        assert hints() == expected
        for name, value in choices.items():
            assert ui.dialog(page).locator(f"[data-field={name}]").input_value() == value
    ui.dismiss(page)
    assert not display_page.bodies("/api/write") and not display_page.errors


def test_cta_shortcuts_keep_repeated_and_malformed_records_separate(display_page):
    # Two valid InfoFrame records followed by a truncated dynamic HDR entry.
    original = _edid(_cta("41 10 e4 20 00 01 02 e4 20 00 02 02 e3 07 03 01"))
    page = ui.start(display_page, original)
    ui.view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    labels = menu.locator("option").all_text_contents()
    def has_option(name):
        return any(
            text == name or text.startswith(name + " (") or text.startswith(name + " ·")
            for text in labels
        )

    assert not has_option("InfoFrame priorities") and not has_option("Dynamic HDR metadata")
    assert has_option("HDMI audio")
    assert ui.control(page, "set_hdr_dynamic").count() == 0
    buttons = ui.control(page, "set_infoframes")
    assert buttons.count() == 2
    for i in range(2):
        buttons.nth(i).click()
        assert ui.dialog(page).locator("[data-field=additional_vsifs]").input_value() == str(i + 1)
        ui.dismiss(page)
    assert ui.current(page) == original and not display_page.bodies("/api/modify")
