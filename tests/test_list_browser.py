"""The per-list controls must honor the same review as individual changes."""

import hashlib
import json
import re

import pytest

from edid_wizard.layout import displayid_records
from tests import browser_workspace
from tests.persist_lab import PORT
from tests.test_cru_interchange_parity import (
    _DTD,
    _DUMMY,
    _NAME,
    _SERIAL,
    _block,
    _cta,
    _dat,
    _edid,
    _extension_table,
    _nested,
    _reg,
)
from tests.test_cta_records import _cta as _cta_with_dtd
from tests.test_organizer_browser import (
    _check_and_apply,
    accept,
    browser,
    current,
    dialog,
    dismiss,
    display_page,
    review,
    select_did,
    set_field,
    start,
    view,
)

pytestmark = pytest.mark.e2e
__all__ = ["browser", "display_page"]


def _open_details(container, summary_text):
    summary = container.locator("details:not([open]) > summary", has_text=summary_text)
    if summary.count():
        summary.first.click()


def _open_import_item(page, label):
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.get_by_role("button", name=label, exact=True).click()


def _open_block_action(page, label):
    _open_details(page.locator("#organizer"), "Block actions…")
    page.get_by_role("button", name=label, exact=True).click()


def _ext_more(slot, action):
    slot.get_by_label("More…", exact=True).select_option(label=action)


def _action(page, name, action, *, accept_change=True):
    before = current(page)
    if name == "Data blocks":
        _open_details(page.locator("#organizer"), "Block actions…")
    page.get_by_label(f"{name} list actions", exact=True).select_option(label=action)
    review(page, direct=True)
    assert current(page) == before
    if accept_change:
        draft = dialog(page).get_by_role("button", name="Keep as offline draft", exact=True).is_visible()
        accept(page, draft=draft)
    else:
        dismiss(page)
        assert current(page) == before


def test_video_scan_zero_inherits_only_for_preferred_timing(display_page):
    source = _edid(_cta("e2 00 79"))
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer [data-operation=set_video_capability]").first.click()
    for category in ("ce", "it", "pt"):
        meaning = "Use CE or IT scan behavior" if category == "pt" else "Not supported"
        option = dialog(page).locator(f'[data-field="{category}_overunderscan"] option[value="0"]')
        assert option.inner_text() == meaning
    set_field(page, "pt_overunderscan", 0)
    review(page)
    assert current(page) == source
    accept(page)
    assert current(page) == _edid(_cta("e2 00 49"))
    assert not display_page.bodies("/api/write")


def test_unreadable_list_and_malformed_header_only_block_affected_actions(display_page):
    cvt = bytes.fromhex("00 00 00 f8 00 01 c1 18 68 7f 14 28") + bytes(6)
    additional = bytes.fromhex("00 00 01 fa 00 81 c0") + bytes([1] * 10) + bytes([10])
    page = start(display_page, _edid(descriptors=_NAME + cvt + additional))
    panel = page.locator("#organizer")
    assert panel.locator("[data-operation=set_cvt_timings]").is_disabled()
    assert page.get_by_label("CVT codes list actions", exact=True).is_enabled()
    assert "Repair descriptor slot 3" in panel.inner_text()
    assert "Invalid header in base descriptor slot 4" in panel.inner_text()
    assert page.get_by_label("Standard list actions", exact=True).is_disabled()
    assert panel.locator(".ew-row", has_text="Standard (").get_by_role("button", name="Edit", exact=True).is_disabled()
    page.get_by_text("Four descriptor slots", exact=True).click()
    slot = panel.locator(".ew-row", has_text="Slot 4 ·")
    slot.get_by_role("button", name="Remove", exact=True).click()
    review(page, direct=True)
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == _edid(descriptors=_NAME + cvt + _DUMMY)
    menu = page.get_by_label("Standard list actions", exact=True)
    assert menu.is_enabled()
    assert menu.locator("option", has_text="Delete all").is_enabled()
    assert menu.locator("option", has_text="Invalid original descriptor header").is_disabled()
    assert panel.locator(".ew-row", has_text="Standard (").get_by_role("button", name="Edit", exact=True).is_enabled()


def test_occupied_vtb_list_restricts_base_clear_and_reset_controls(display_page):
    source = _edid(_block(bytes.fromhex("10 01 00 00 01 81 c0")))
    page = start(display_page, source)
    menu = page.get_by_label("Standard list actions", exact=True)
    assert not menu.locator("option", has_text="Delete all").count()
    item = menu.locator("option", has_text="Reset list")
    assert item.is_disabled() and "Clear VTB standard timings first" in item.text_content()
    assert page.locator("#organizer [data-operation=set_standard_timings]").first.is_enabled()


def test_base_and_vtb_cvt_choices_and_reduced_only_review(display_page):
    # The legacy VTB reserves the fourth aspect. Bits 3 and 0 select
    # standard and reduced 60 Hz at 1360×768. Reduced blanking takes preference.
    descriptors = _edid()[72:108] + bytes.fromhex("00 00 00 f8 00 01 7f 1c 29") + bytes(9)
    both = _edid(_block(bytes.fromhex("10 01 00 01 00 7f 14 29")), descriptors=descriptors)
    reduced = _edid(_block(bytes.fromhex("10 01 00 01 00 7f 14 21")), descriptors=descriptors)
    page = start(display_page, both)
    panel = page.locator("#organizer")
    edit = panel.locator("[data-operation=set_cvt_timings]")
    aspects = dialog(page).locator("[data-field=aspect_ratio] option")
    panel.get_by_text("1280×768 @ 60 Hz / 60 Hz RB (preferred)", exact=True).wait_for()
    edit.click()
    assert dialog(page).locator("[data-field=aspect_ratio]").input_value() == "15:9"
    assert aspects.all_text_contents()[1:] == ["4:3", "16:9", "16:10", "15:9"]
    dismiss(page)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    panel.get_by_text("1360×768 @ 60 Hz / 60 Hz RB (preferred)", exact=True).wait_for()
    edit.click()
    assert aspects.all_text_contents()[1:] == ["4:3", "16:9", "16:10"]
    rates = dialog(page).locator("[data-field=rates]")
    assert rates.input_value() == "60"
    rates.fill("")
    _check_and_apply(page, both, reduced)
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "set_cvt_timings", "extension": 1,
        "params": {"target": "vtb", "timings": [[768, "16:9", 60, [], True]]},
    }]
    panel.get_by_text("1360×768 @ 60 Hz RB", exact=True).wait_for()


def test_moving_a_vtb_row_keeps_the_wire_preference_until_edited(display_page):
    def document(codes):
        return _edid(_block(bytes.fromhex("10 01 00 02 00 " + codes)))

    source = document("c1 18 68 7f 14 28")
    moved = document("7f 14 28 c1 18 68")
    page = start(display_page, source)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    edit = page.locator("#organizer [data-operation=set_cvt_timings]")
    edit.click()
    form = dialog(page)
    preference = form.locator("[data-field=preferred_rate]")
    assert preference.first.input_value() == "85"
    assert "falls back to 60 Hz" in form.inner_text()
    form.get_by_role("button", name="Move row 1 down", exact=True).click()
    _check_and_apply(page, source, moved)
    edit.click()
    preference.last.select_option("60")
    _check_and_apply(page, moved, document("7f 14 28 c1 18 28"))
    assert not display_page.bodies("/api/write") and not display_page.errors


def test_combined_standard_reorder_crosses_both_physical_boundaries_and_resets(display_page):
    def document(order):
        pairs = b"".join(bytes([0x81, 0xC0 + i]) for i in order)
        header = bytes.fromhex("00 00 00 fa 00")
        records = header + pairs[16:28] + b"\n" + _NAME + header + pairs[28:] + b"\1" * 10 + b"\n"
        base = _edid(descriptors=records)
        return _block(base[:38] + pairs[:16] + base[54:127])

    original = document(range(15))
    page = start(display_page, original)
    panel = page.locator("#organizer")
    panel.locator(".ew-row", has_text="Standard (").get_by_role("button", name="Edit", exact=True).click()
    form = dialog(page)
    form.get_by_text("5 rows available", exact=True).wait_for()
    add = form.get_by_role("button", name="+ Add row", exact=True)
    for _ in range(5):
        add.click()
    assert add.is_disabled()
    form.get_by_role("button", name="Reset", exact=True).click()
    rates = form.locator("[data-field=refresh_rate]")
    assert rates.count() == 15 and rates.nth(7).input_value() == "67"
    form.get_by_role("button", name="Move row 9 up", exact=True).click()
    assert rates.nth(7).input_value() == "68"
    form.get_by_role("button", name="Reset", exact=True).click()
    assert rates.nth(7).input_value() == "67"
    form.get_by_role("button", name="Move row 9 up", exact=True).click()
    form.get_by_role("button", name="Move row 15 up", exact=True).click()
    moved = document([0, 1, 2, 3, 4, 5, 6, 8, 7, 9, 10, 11, 12, 14, 13])
    _check_and_apply(page, original, moved)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "set_standard_timings" and step["params"]["target"] == "combined"
    _action(page, "Standard", "Delete all")
    assert current(page) == _edid(descriptors=_DUMMY + _NAME + _DUMMY)
    _action(page, "Standard", "Reset list")
    assert current(page) == original and not display_page.bodies("/api/write")


def test_established_preset_and_list_reset_preserve_other_edits(display_page, lg_g4):
    page = start(display_page, lg_g4.raw)
    _action(page, "Standard", "Delete all")
    standard_cleared = current(page)
    assert standard_cleared[38:54] == bytes.fromhex("0101" * 8)
    _action(page, "Established", "All 11 preset modes")
    assert current(page)[35:38] == bytes.fromhex("2fcf00")
    _action(page, "Established", "None")
    assert current(page)[35:38] == bytes(3)
    _action(page, "Established", "Reset list")
    assert current(page) == standard_cleared
    _action(page, "Standard", "Reset list")
    assert current(page) == lg_g4.raw


_GTF_LIMITS = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 00 0a") + b" " * 6


@pytest.mark.parametrize(("rev", "flag", "range_reason"), [
    (2, True, "Keep the display range while default GTF is enabled."),
    (3, False, "EDID 1.3 requires frequency limits."),
    (4, True, "The continuous frequency flag requires a display range."),
    (4, False, None),
])
def test_properties_keep_required_descriptors_editable(display_page, rev, flag, range_reason):
    raw = bytearray(_edid(rev=rev, descriptors=_NAME + _GTF_LIMITS + _SERIAL))
    if flag:
        raw[24] |= 1
    original = _block(bytes(raw[:127]))
    page = start(display_page, original)
    page.get_by_text("Four descriptor slots", exact=True).click()
    name_reason = "EDID 1.3 requires a monitor name." if rev == 3 else None
    form = _property_form(page)
    assert form.get_by_label("Include monitor name", exact=True).is_disabled() == bool(name_reason)
    assert form.get_by_label("Include frequency limits", exact=True).is_disabled() == bool(range_reason)
    assert form.get_by_label("Include text serial", exact=True).is_enabled()
    dismiss(page)
    for slot, reason in enumerate((name_reason, range_reason, None), start=2):
        row = page.locator("#organizer .ew-row", has_text=f"Slot {slot} ·")
        assert row.get_by_role("button", name="Remove", exact=True).is_disabled() == bool(reason)
        if reason:
            assert reason in row.inner_text()
            row.get_by_role("button", name="Edit", exact=True).click()
            field = "name" if slot == 2 else "max_v_rate_hz"
            assert dialog(page).locator(f"[data-field={field}]").is_enabled()
            dismiss(page)
    assert current(page) == original and not display_page.bodies("/api/modify")


@pytest.mark.parametrize("duplicate_name", [True, False])
def test_properties_protect_the_last_required_copy_after_removal(display_page, duplicate_name):
    extra = _NAME.replace(b"Local", b"Other") if duplicate_name else _GTF_LIMITS
    original = _edid(rev=3, descriptors=_NAME + _GTF_LIMITS + extra)
    page = start(display_page, original)
    slots = page.get_by_text("Four descriptor slots", exact=True)
    slots.click()
    first = page.locator("#organizer .ew-row", has_text="Slot 2 ·" if duplicate_name else "Slot 3 ·")
    remove = first.get_by_role("button", name="Remove", exact=True)
    edit = first.get_by_role("button", name="Edit", exact=True)
    assert remove.is_enabled() and edit.is_disabled()
    assert page.locator("#organizer [data-operation=set_property_inclusion]").is_disabled()
    copy = page.locator("#organizer .ew-row", has_text="Slot 4 ·")
    copy.get_by_role("button", name="Remove", exact=True).click()
    review(page, direct=True)
    assert current(page) == original
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == _edid(rev=3, descriptors=_NAME + _GTF_LIMITS + _DUMMY)
    slots.click()
    assert remove.is_disabled() and edit.is_enabled()
    assert page.locator("#organizer [data-operation=set_property_inclusion]").is_enabled()
    assert "EDID 1.3 requires" in first.inner_text()
    assert not display_page.bodies("/api/write")


def _property_form(page):
    slots = page.locator('#organizer details[data-sec="descriptors"]')
    if slots.count() and not slots.evaluate("el => el.open"):
        slots.locator("> summary").click()
    page.locator("#organizer [data-operation=set_property_inclusion]").click()
    form = dialog(page)
    form.get_by_label("Include monitor name", exact=True).wait_for()
    return form


def _commit_properties(page):
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft", exact=True).is_visible())


def test_cru_inclusion_requires_explicit_choice_to_omit_an_edid_13_property(display_page):
    original = _edid(rev=3, descriptors=_GTF_LIMITS + _NAME + _SERIAL)
    page = start(display_page, original)
    form = _property_form(page)
    name = form.get_by_label("Include monitor name", exact=True)
    mode = form.get_by_label("Use Windows CRU-compatible property rules", exact=True)
    assert name.is_disabled() and name.is_checked() and not mode.is_checked()
    mode.check()
    name.uncheck()
    mode.uncheck()
    assert name.is_disabled() and name.is_checked()
    mode.check()
    name.uncheck()
    report = review(page)
    assert "Default GTF off" in report
    assert (
        "EDID 1.3 needs both a monitor name and frequency limits; omitting either creates an offline draft."
        in report
    )
    assert current(page) == original
    assert form.get_by_role("button", name="Apply changes", exact=True).count()
    accept(page, draft=False)
    assert current(page) == _edid(rev=3, descriptors=_GTF_LIMITS + _SERIAL + _DUMMY)
    assert not display_page.bodies("/api/write")


def test_text_edit_keeps_legacy_zero_clock_but_cru_requires_a_valid_clock(display_page):
    limits = _GTF_LIMITS[:9] + b"\0" + _GTF_LIMITS[10:]
    source = _edid(rev=3, descriptors=limits + _NAME + _SERIAL)
    page = start(display_page, source)
    _property_form(page)
    set_field(page, "name", "Saved panel")
    review(page)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert "limits" not in step["params"]
    _commit_properties(page)
    expected = _edid(rev=3, descriptors=limits + _NAME.replace(b"Local", b"Saved") + _SERIAL)
    assert current(page) == expected
    form = _property_form(page)
    form.get_by_label("Use Windows CRU-compatible property rules", exact=True).check()
    form.get_by_role("button", name="Review changes", exact=True).click()
    form.locator(".ew-error:visible", has_text="max_pixel_clock_mhz").wait_for()
    assert current(page) == expected and not display_page.bodies("/api/write")


def test_property_spaces_survive_exclusion_and_explicit_edits(display_page):
    name = _NAME.replace(b"\n ", b"  ")
    serial = _SERIAL.replace(b"\n   ", b"  \n ")
    source = _edid(descriptors=name + serial + _DUMMY)
    page = start(display_page, source)
    page.locator('#organizer [data-prop="name"]').get_by_role("button", name="Edit", exact=True).click()
    assert dialog(page).locator("[data-field=name]").input_value() == "Local panel  "
    dismiss(page)
    for include in (False, True):
        form = _property_form(page)
        assert form.locator("[data-field=name]").input_value() == "Local panel  "
        assert form.locator("[data-field=text_serial]").input_value() == "Local 123  "
        for label in ("Include monitor name", "Include text serial"):
            form.get_by_label(label, exact=True).set_checked(include)
        review(page)
        _commit_properties(page)
        assert current(page) == (source if include else _edid(descriptors=_DUMMY * 3))
    page.get_by_text("Four descriptor slots", exact=True).click()
    page.locator("#organizer [data-operation=set_monitor_serial]").click()
    assert dialog(page).locator("[data-field=serial]").input_value() == "Local 123  "
    set_field(page, "serial", "Local 123")
    review(page)
    _commit_properties(page)
    assert current(page) == _edid(descriptors=name + _SERIAL + _DUMMY)
    assert not display_page.bodies("/api/write")


def test_include_properties_restores_edited_values_after_history_and_clears_on_reset(display_page):
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    original = _edid(descriptors=_NAME + _SERIAL + limits)
    hidden = _edid(descriptors=_DUMMY * 3)
    edited = _edid(descriptors=limits[:6] + b"\x78" + limits[7:] +
                   _NAME.replace(b"Local", b"Saved") + _SERIAL.replace(b"Local", b"Typed"))
    page = start(display_page, original)
    form = _property_form(page)
    fields = {"name": "Saved panel", "text_serial": "Typed 123", "max_v_rate_hz": "120"}
    boxes = ["Include monitor name", "Include text serial", "Include frequency limits"]
    for key, value in fields.items():
        set_field(page, key, value)
    for label in boxes:
        form.get_by_label(label, exact=True).uncheck()
    summary = review(page)
    assert "Kept in this tab only" in summary and "24–120 Hz, 15–170 kHz, 300 MHz" in summary
    assert "Name · Saved panel" in summary and "Text serial · Typed 123" in summary
    assert current(page) == original
    form.get_by_role("button", name="Back", exact=True).click()
    form.get_by_role("button", name="Reset", exact=True).click()
    assert form.locator("[data-field=name]").input_value() == "Local panel"
    assert all(form.get_by_label(label, exact=True).is_checked() for label in boxes)
    for key, value in fields.items():
        set_field(page, key, value)
    for label in boxes:
        form.get_by_label(label, exact=True).uncheck()
    review(page)
    _commit_properties(page)
    assert current(page) == hidden

    def check_hidden():
        restored = _property_form(page)
        for key, value in fields.items():
            assert restored.locator(f"[data-field={key}]").input_value() == value
        assert not any(restored.get_by_label(label, exact=True).is_checked() for label in boxes)

    check_hidden()
    for label in boxes:
        form.get_by_label(label, exact=True).check()
    assert hashlib.sha256(edited).hexdigest() in review(page)
    assert current(page) == hidden
    _commit_properties(page)
    assert current(page) == edited
    browser_workspace.open_header_menu_item(page, "#history-btn")
    entry = page.locator("#history-drawer[open] article").nth(1)
    assert "Saved panel" in entry.inner_text()
    entry.get_by_text("Review and restore", exact=True).click()
    page.locator("#diff-apply-btn").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=hidden.hex())
    check_hidden()
    dismiss(page)
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset", exact=True).click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=original.hex())
    form = _property_form(page)
    assert form.locator("[data-field=name]").input_value() == "Local panel"
    assert form.locator("[data-field=text_serial]").input_value() == "Local 123"
    assert form.locator("[data-field=max_v_rate_hz]").input_value() == "144"
    assert all(form.get_by_label(label, exact=True).is_checked() for label in boxes)
    assert not display_page.bodies("/api/write")


def test_plan_cannot_reset_local_records_from_another_display(display_page):
    original = _edid(_cta("65 03 0c 00 10 00 41 04"))
    other = _edid(_cta("65 03 0c 00 20 00 41 10"), foreign=True)
    page = start(display_page, original)
    _open_import_item(page, "Open plan")
    form = dialog(page)
    plan = [{"type": "set_monitor_name", "params": {"name": "Saved panel"}},
            {"type": "edit_list", "params": {"action": "reset", "group": "records", "block": 1,
                                              "source": other.hex()}}]
    form.get_by_label("JSON operations").fill(json.dumps(plan))
    form.get_by_role("button", name="Review changes").click()
    form.locator(".ew-error:visible", has_text="opened for editing").wait_for()
    assert not form.locator(".ew-review").is_visible() and current(page) == original
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits()") and not display_page.bodies("/api/write")


def test_property_plan_can_review_hidden_values_without_changing_the_edid(display_page):
    original = _edid(descriptors=_DUMMY * 3)
    page = start(display_page, original)
    _open_import_item(page, "Open plan")
    dialog(page).get_by_label("JSON operations").fill(
        '[{"type":"set_property_inclusion","params":{"include":[],"name":"Plan panel",'
        '"text_serial":"Plan 123","limits":[24,120,15,170,300]}}]'
    )
    summary = review(page)
    assert "Name · Plan panel" in summary and "Text serial · Plan 123" in summary
    assert "24–120 Hz, 15–170 kHz, 300 MHz" in summary and current(page) == original
    _commit_properties(page)
    assert current(page) == original and page.evaluate("EDIDWIZ.workspace.hasEdits()")
    form = _property_form(page)
    assert form.locator("[data-field=name]").input_value() == "Plan panel"
    assert form.locator("[data-field=text_serial]").input_value() == "Plan 123"
    assert form.locator("[data-field=max_v_rate_hz]").input_value() == "120"
    assert not form.get_by_label("Include monitor name", exact=True).is_checked()
    assert not display_page.bodies("/api/write")


def test_ordered_plan_keeps_earlier_edits_after_exclusion_cancel_and_history(display_page):
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    original = _edid(descriptors=limits + _NAME + _SERIAL)
    hidden = _edid(descriptors=_DUMMY * 3)
    page = start(display_page, original)
    plan = [
        {"type": "set_monitor_name", "params": {"name": "Saved panel"}},
        {"type": "set_monitor_serial", "params": {"serial": "Typed 123"}},
        {"type": "set_display_range_limits", "params": {"max_v_rate_hz": 120}},
        {"type": "set_property_inclusion", "params": {"include": ["serial"]}},
        {"type": "set_property_inclusion", "params": {"include": []}},
    ]

    def preview():
        _open_import_item(page, "Open plan")
        dialog(page).get_by_label("JSON operations").fill(json.dumps(plan))
        summary = review(page)
        assert "Name · Saved panel" in summary and "Text serial · Typed 123" in summary
        assert "24–120 Hz, 15–170 kHz, 300 MHz" in summary and current(page) == original

    preview()
    dismiss(page)
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert _property_form(page).locator("[data-field=name]").input_value() == "Local panel"
    dismiss(page)
    preview()
    _commit_properties(page)
    assert current(page) == hidden

    def inspect_saved():
        form = _property_form(page)
        assert form.locator("[data-field=name]").input_value() == "Saved panel"
        assert form.locator("[data-field=text_serial]").input_value() == "Typed 123"
        assert form.locator("[data-field=max_v_rate_hz]").input_value() == "120"
        assert not form.get_by_label("Include monitor name", exact=True).is_checked()
        return form

    inspect_saved().get_by_label("Include monitor name", exact=True).check()
    review(page)
    _commit_properties(page)
    assert current(page) == _edid(descriptors=_NAME.replace(b"Local", b"Saved") + _DUMMY * 2)
    browser_workspace.open_header_menu_item(page, "#history-btn")
    row = page.locator("#history-drawer[open] article").nth(1)
    row.get_by_text("Review and restore", exact=True).click()
    page.locator("#diff-apply-btn").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=hidden.hex())
    inspect_saved()
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("spaces", [False, True])
def test_selective_copy_retains_local_properties_for_a_later_paste(display_page, spaces):
    donor = _edid(descriptors=(_NAME + _SERIAL).replace(b"Local", b"Other") + _DUMMY, foreign=True)
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    name = _NAME.replace(b"\n ", b"  ") if spaces else _NAME
    serial = _SERIAL.replace(b"\n   ", b"  \n ") if spaces else _SERIAL
    target = _edid(descriptors=limits + name + serial)
    expected = _edid(descriptors=name + serial + _DUMMY)
    page = start(display_page, donor)
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.locator("#copy-resolution-set").click()
    display_page.upload(target)
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.get_by_role("button", name="Copy from file", exact=True).click()
    form = dialog(page)
    form.locator('input[type="file"]').set_input_files({
        "name": "no-text.bin", "mimeType": "application/octet-stream",
        "buffer": _edid(descriptors=_DUMMY * 3, foreign=True),
    })
    _open_details(form, "Compatibility import options")
    form.locator("#copy-cru-mask").check()
    summary = review(page)
    assert "Name · Local panel" in summary and "Text serial · Local 123" in summary
    assert "24–144 Hz, 15–170 kHz, 300 MHz" in summary
    _commit_properties(page)
    assert current(page) == _edid(descriptors=_DUMMY * 3)
    form = _property_form(page)
    assert not form.get_by_label("Include monitor name", exact=True).is_checked()
    suffix = "  " if spaces else ""
    assert form.locator("[data-field=name]").input_value() == "Local panel" + suffix
    assert form.locator("[data-field=text_serial]").input_value() == "Local 123" + suffix
    dismiss(page)
    page.get_by_label("Pasted established timings").select_option("cru")
    page.locator("#paste-resolution-set").click()
    assert hashlib.sha256(expected).hexdigest() in review(page, direct=True)
    _commit_properties(page)
    assert current(page) == expected
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("cru", "requested"), [(False, "name"), (True, "name"), (True, "serial"), (True, None)])
def test_cru_paste_remembers_checked_omissions_without_copying_text(display_page, cru, requested):
    donor = _edid(descriptors=_DTD * 3, foreign=True)
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    target = _edid(descriptors=limits + _NAME + _SERIAL if requested else _DTD * 3)
    page = start(display_page, donor)
    form = _property_form(page)
    for key, value in {"name": "Private donor", "text_serial": "Other serial", "min_v_rate_hz": 24,
                       "max_v_rate_hz": 120, "min_h_rate_khz": 15, "max_h_rate_khz": 170,
                       "max_pixel_clock_mhz": 290}.items():
        set_field(page, key, value)
    form.get_by_label("Include frequency limits", exact=True).check()
    which = "Include text serial" if requested == "serial" else "Include monitor name"
    form.get_by_label(which, exact=True).check()
    assert "No room for" in review(page)
    _commit_properties(page)
    assert current(page) == donor
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.locator("#copy-resolution-set").click()
    display_page.upload(target)
    page.locator("#replace-document").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    if cru:
        page.get_by_label("Pasted established timings").select_option("cru")
    page.locator("#paste-resolution-set").click()
    summary = review(page, direct=True)
    assert ("Checked for later inclusion" in summary) == cru
    assert ("24–120 Hz, 15–170 kHz, 290 MHz" in summary) == cru
    assert "Private donor" not in summary and "Other serial" not in summary
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"] == {"source": donor.hex(), "match_descriptors": True, **({"cru_mask": True} if cru else {})}
    assert current(page) == target
    _commit_properties(page)
    assert current(page) == _edid(descriptors=_DTD * 3)
    form = _property_form(page)
    assert form.get_by_label("Include frequency limits", exact=True).is_checked() == cru
    assert form.locator("[data-field=max_v_rate_hz]").input_value() == ("120" if cru else "144")
    assert form.locator("[data-field=name]").input_value() == ("Local panel" if requested else "")
    assert form.locator("[data-field=text_serial]").input_value() == ("Local 123" if requested else "")
    assert form.get_by_label("Include monitor name", exact=True).is_checked() == (cru and requested == "name")
    assert form.get_by_label("Include text serial", exact=True).is_checked() == (cru and requested == "serial")
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("rev", "room", "cru", "name_only"), [
    (4, 1, True, False), (3, 2, True, False), (4, 3, True, False), (4, 2, False, False), (4, 2, True, True),
])
def test_cru_paste_refits_checked_properties_after_combined_list_frees_slots(display_page, rev, room, cru, name_only):
    # Eight base rows plus one or more six-row descriptors share the four
    # descriptor slots with detailed timings. No property fits initially.
    timings = _DTD * (3 - room)
    codes = b"".join(bytes([0x81, 0xc0 + i]) for i in range(8 + 6 * room))
    groups = b"".join(b"\0\0\0\xfa\0" + codes[i:i + 12] + b"\n" for i in range(16, len(codes), 12))
    donor = _edid(descriptors=timings + groups, foreign=True)
    donor = _block(donor[:38] + codes[:16] + donor[54:127])
    page = start(display_page, donor)
    form = _property_form(page)
    for key, value in {"name": "Donor name", "text_serial": "Donor serial", "min_v_rate_hz": 24,
                       "max_v_rate_hz": 120, "min_h_rate_khz": 15, "max_h_rate_khz": 170,
                       "max_pixel_clock_mhz": 300}.items():
        set_field(page, key, value)
    labels = ["Include monitor name"] if name_only else [
        "Include frequency limits", "Include monitor name", "Include text serial",
    ]
    for label in labels:
        form.get_by_label(label, exact=True).check()
    assert "No room for" in review(page)
    _commit_properties(page)
    assert current(page) == donor
    _action(page, "Standard", "Delete all")
    assert current(page) == _edid(descriptors=timings + _DUMMY * room, foreign=True)
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.locator("#copy-resolution-set").click()

    original_limits = _GTF_LIMITS[:10] + bytes([int(rev == 4)]) + _GTF_LIMITS[11:]
    target = _edid(rev=rev, descriptors=original_limits + _NAME + _SERIAL)
    display_page.upload(target)
    page.locator("#replace-document").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    if cru:
        page.get_by_label("Pasted established timings").select_option("cru")
    page.locator("#paste-resolution-set").click()
    summary = review(page, direct=True)
    limits = original_limits[:6] + b"\x78" + original_limits[7:]
    desired = _NAME + _DUMMY * 2 if name_only else limits + _NAME + _SERIAL
    fitted = desired[:18 * room] if cru else _DUMMY * room
    expected = _edid(rev=rev, descriptors=timings + fitted)
    if cru and rev == 4 and not name_only:
        expected = _block(expected[:24] + b"\x03" + expected[25:127])
    assert hashlib.sha256(expected).hexdigest() in summary and current(page) == target
    assert "Donor name" not in summary and "Donor serial" not in summary
    steps = display_page.bodies("/api/modify")[-1]["modifications"]
    assert steps[0]["type"] == "copy_resolutions" and len(steps) == (2 if cru else 1)
    if cru:
        assert steps[1]["type"] == "set_property_inclusion"
        checked = ["name"] if name_only else ["range", "name", "serial"]
        assert steps[1]["params"]["include"] == checked and steps[1]["params"]["omit"] == checked[room:]
    _commit_properties(page)
    assert current(page) == expected and not display_page.bodies("/api/write")
    form = _property_form(page)
    assert form.locator("[data-field=name]").input_value() == "Local panel"
    assert form.locator("[data-field=text_serial]").input_value() == "Local 123"
    assert form.get_by_label("Include text serial", exact=True).is_checked() == (cru and not name_only)
    assert form.locator("[data-field=max_v_rate_hz]").input_value() == ("120" if cru and not name_only else "144")


@pytest.mark.parametrize("revision", [3, 4])
def test_cru_paste_rejects_an_unrepresentable_hidden_range_before_applying(display_page, revision):
    donor = _edid(descriptors=_DTD * 3, foreign=True)
    target = _edid(rev=3, descriptors=_GTF_LIMITS + _NAME + _SERIAL) if revision == 3 else _edid()
    page = start(display_page, donor)
    params = {"include": ["range"], "omit": ["range"], "limits": [24, 300, 15, 170, 300]}
    if revision == 4:
        params.update(limits=[24, 144, 15, 170, 299.75], range_template="000000fd0018900faa1e041104008008003c")
    _open_import_item(page, "Open plan")
    plan = [{"type": "set_property_inclusion", "params": params}]
    dialog(page).get_by_label("JSON operations").fill(json.dumps(plan))
    assert "Kept in this tab only" in review(page)
    _commit_properties(page)
    assert current(page) == donor
    _open_details(page.locator("#organizer"), "Import / Copy / Plan…")
    page.locator("#copy-resolution-set").click()
    display_page.upload(target)
    page.locator("#replace-document").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    page.get_by_label("Pasted established timings").select_option("cru")
    page.locator("#paste-resolution-set").click()
    dialog(page).locator(".ew-error:visible", has_text="omitted limits cannot be copied exactly").wait_for()
    assert not dialog(page).locator(".ew-review").is_visible()
    dismiss(page)
    assert current(page) == target and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("room", [0, 1, 2, 3])
def test_property_inclusion_previews_slot_omissions_without_losing_requested_values(display_page, room):
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    timings = _DTD * (3 - room)
    original = _edid(descriptors=timings + _DUMMY * room)
    expected = _edid(descriptors=timings + (limits + _NAME + _SERIAL)[:18 * room])
    page = start(display_page, original)
    form = _property_form(page)
    for key, value in {"name": "Local panel", "text_serial": "Local 123", "min_v_rate_hz": 24, "max_v_rate_hz": 144,
                       "min_h_rate_khz": 15, "max_h_rate_khz": 170, "max_pixel_clock_mhz": 300}.items():
        set_field(page, key, value)
    labels = ["Include text serial", "Include monitor name", "Include frequency limits"]
    for label in labels:
        form.get_by_label(label, exact=True).check()
    report = review(page)
    assert ("No room for" in report) == (room < 3)
    if room < 3:
        assert "Kept in this tab only" in report and "Text serial · Local 123" in report
    assert current(page) == original
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"]["omit"] == ["range", "name", "serial"][room:]
    _commit_properties(page)
    assert current(page) == expected
    form = _property_form(page)
    assert all(form.get_by_label(label, exact=True).is_checked() for label in labels)
    assert form.locator("[data-field=text_serial]").input_value() == "Local 123"
    assert not display_page.bodies("/api/write")


def test_excluded_properties_follow_only_their_display_even_for_identical_edids(display_page):
    from tests.browser_workspace import ALT
    from tests.test_display_drafts import _open

    original = _edid(descriptors=_DTD * 3)
    display_page.devices[PORT] = display_page.devices[ALT] = original
    page = start(display_page, original, live=True)
    form = _property_form(page)
    set_field(page, "name", "Source A")
    form.get_by_label("Include monitor name", exact=True).check()
    assert "No room for monitor name" in review(page)
    _commit_properties(page)
    assert current(page) == original and page.evaluate("EDIDWIZ.workspace.hasEdits()")
    page.locator("#connector-select").select_option(ALT)
    page.locator("#read-btn").click()
    page.locator("#replace-document").click()
    page.locator("#workspace-source", has_text=ALT).wait_for(state="attached")
    assert _property_form(page).locator("[data-field=name]").input_value() == ""
    dismiss(page)
    row = _open(page).filter(has_text=PORT)
    assert not row.get_by_role("checkbox").count()
    row.get_by_text("Read and resume", exact=True).click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.origin.connector === x", arg=PORT)
    assert _property_form(page).locator("[data-field=name]").input_value() == "Source A"
    assert current(page) == original and not display_page.bodies("/api/write")


def test_restore_original_properties_one_at_a_time_with_review(display_page):
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    original = _edid(descriptors=_NAME + _SERIAL + limits)
    page = start(display_page, original)
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        const ops = [1,2,3].map(slot=>({type:"remove_display_descriptor",params:{slot}}));
        await ws.commit(await ws.prepare(ops));
    }""")
    before = _edid(descriptors=_DUMMY * 3)
    assert current(page) == before
    for label, index, slots in (
        ("text serial", 2, _DUMMY + _SERIAL + _DUMMY),
        ("monitor name", 1, _NAME + _SERIAL + _DUMMY),
        ("frequency limits", 3, _NAME + _SERIAL + limits),
    ):
        button = page.get_by_role("button", name="Restore original " + label, exact=True)
        button.click()
        review(page, direct=True)
        dismiss(page)
        assert current(page) == before
        button.click()
        after = _edid(descriptors=slots)
        _check_and_apply(page, before, after, direct=True)
        assert not button.count()
        (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
        assert operation == {"type": "edit_list", "params": {
            "group": "property", "action": "reset", "source": original.hex(), "block": 0, "index": index,
        }}
        before = after
    assert current(page) == original and not display_page.bodies("/api/write")


def test_deleting_extension_and_data_lists_can_be_canceled_or_restored(display_page, lg_g4):
    page = start(display_page, lg_g4.raw)
    view(page, "extensions")
    page.locator(".ew-block-link").filter(has_text="CTA").first.click()
    _action(page, "Data blocks", "Delete all", accept_change=False)
    _action(page, "Data blocks", "Delete all")
    assert current(page)[258] == 4
    _action(page, "Data blocks", "Reset list")
    assert current(page) == lg_g4.raw
    _action(page, "Extension blocks", "Delete all")
    assert len(current(page)) == 128
    _action(page, "Extension blocks", "Reset list")
    assert current(page) == lg_g4.raw


def _stage_record_edits(page, changes):
    page.evaluate("""async params => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare(params.map(p=>({type:"edit_record", params:p}))));
    }""", changes)


@pytest.mark.parametrize(("first", "second", "replacement", "summary"), [
    ("4104", "4110", "411f", "TV · VIC 16"),
    ("e20e60", "e20e61", "e20e62", "4:2:0 only · VIC 97"),
    ("23150750", "23090707", "23090701", "Audio · LPCM · 2 channels · 32, 44.1, 48 kHz · 16/20/24 bit"),
])
def test_select_original_list_after_removal_and_reinsert_independently(
    display_page, first, second, replacement, summary,
):
    def document(lists, color="e20000"):
        payload = bytes.fromhex(lists + color)
        flags = 64 if first.startswith("23") else 0
        return _edid(_block(bytes([2, 3, len(payload) + 4, flags]) + payload))

    original = document(first + second, "e20040")
    page = start(display_page, original)
    view(page, "extensions")
    _stage_record_edits(page, [
        {"index": 1, "position": 0, "action": "remove"},
        {"index": 1, "position": 0, "action": "replace", "wire": replacement},
        {"index": 1, "position": 1, "action": "replace", "wire": "e20000"},
    ])
    assert current(page) == document(replacement)
    menu = page.get_by_label("Record…", exact=True).first
    labels = menu.locator("option").all_text_contents()
    assert "Reset from original record 1" not in labels
    assert sum(label.startswith("Replace from original block 1, record ") for label in labels) == 2
    label = "Replace from original block 1, record 2 · " + summary
    assert labels.count(label) == 1, labels
    menu.select_option(label=label)
    review(page, direct=True)
    dismiss(page)
    assert current(page) == document(replacement)
    menu.select_option(label=label)
    _check_and_apply(page, document(replacement), document(second), direct=True)

    restore = page.get_by_label("Reinsert original list…", exact=True)
    choices = restore.locator("option").all_text_contents()
    assert len(choices) == 2 and choices[1].startswith("Original block 1, record 1 · ")
    restore.select_option(label=choices[1])
    _check_and_apply(page, document(second), document(first + second), direct=True)
    assert not restore.count() and not display_page.bodies("/api/write")


@pytest.mark.parametrize(("carrier", "link"), [
    (_cta, "e2 0f 01"),
    (_nested, "6b 03 0c 00 10 00 00 44 20 80 01 00"),
])
def test_repeated_tv_lists_with_sibling_references_require_group_reset(display_page, carrier, link):
    sibling = carrier(link)
    original = _edid(_cta("41 04 41 10 41 1f"), sibling)
    page = start(display_page, original)
    view(page, "extensions")
    _stage_record_edits(page, [
        {"index": 1, "position": 2, "action": "remove"},
        {"index": 1, "position": 1, "action": "replace", "wire": "4113"},
    ])
    page.locator("#organizer .ew-block-link").first.click()
    assert current(page) == _edid(_cta("41 04 41 13"), sibling)
    options = page.get_by_label("Record…", exact=True).nth(1).locator("option").all_text_contents()
    assert "Edit hex bytes" in options and not any("original" in label for label in options)
    assert not page.get_by_label("Reinsert original list…", exact=True).count()
    _action(page, "Data blocks", "Reset list")
    assert current(page) == original and not display_page.bodies("/api/write")


def test_moved_cta_list_reset_keeps_the_420_map_on_its_video_code(display_page):
    # VIC 97 moves from the first video slot to the second. Restoring the
    # original map byte verbatim would grant its 4:2:0 support to VIC 96.
    sibling = _cta("41 60")
    original = _edid(_cta("41 61 e2 0f 01"), sibling)
    moved = _edid(sibling, _cta("41 61 e2 0f 02"))
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    slots = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link"))
    slots.first.locator('button[aria-label$=" down"]').click()
    _check_and_apply(page, original, moved, direct=True)
    slots.nth(1).locator(".ew-block-link").click()
    options = panel.get_by_label("Record…", exact=True).nth(1).locator("option").all_text_contents()
    assert "Edit hex bytes" in options
    assert not any(option.startswith("Reset") for option in options)

    _action(page, "Data blocks", "Delete all")
    assert current(page) == _edid(sibling, _cta(""))
    _action(page, "Data blocks", "Reset list", accept_change=False)
    _action(page, "Data blocks", "Reset list")
    assert current(page) == moved
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "edit_list",
        "params": {"group": "records", "action": "reset", "block": 2, "source_block": 1, "source": original.hex()},
    }]
    assert not display_page.bodies("/api/write")


def test_reset_block_relinks_identical_cta_bytes_after_moving_base_timings(display_page):
    second = bytes.fromhex("64 19 00 40 41 00 26 30 18 88 36 00 80 68 21 00 00 1e")
    original = _edid(_cta("e2 0d 81"), descriptors=second + _NAME + _SERIAL)
    swapped = original[:54] + second + _DTD + original[90:128]
    moved = swapped + _cta("e2 0d 82")
    retargeted = swapped + original[128:]
    page = start(display_page, original)
    panel = page.locator("#organizer")
    slots = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link"))
    view(page, "extensions")
    assert not slots.first.locator('select[aria-label="More…"] option', has_text="Reset block").count()

    view(page, "timings")
    panel.get_by_role("button", name=re.compile(r"^Move 1920 × 1080p .* Hz down$")).click()
    _check_and_apply(page, original, moved, direct=True)
    view(page, "extensions")
    panel.get_by_label("Record…", exact=True).select_option(label="Edit hex bytes")
    set_field(page, "wire", "e2 0d 81")
    _check_and_apply(page, moved, retargeted)
    assert "Use Block actions… → List… → Reset list" in panel.inner_text()
    _ext_more(slots.first, "Reset block")
    _check_and_apply(page, retargeted, moved, direct=True)
    assert not display_page.bodies("/api/write")


def test_reset_block_follows_the_cta_copy_of_identical_base_and_cta_timings(display_page):
    # The embedded preference starts on the CTA copy. Moving the second
    # base timing past it changes its position without changing any DTD value.
    saved = _nested("e2 0d 83", use=0)
    original = _edid(_cta_with_dtd(tail=_DTD), saved, descriptors=_DTD + _NAME + _SERIAL)
    retargeted = _edid(_cta_with_dtd(tail=_DTD * 2), saved, descriptors=_DUMMY + _NAME + _SERIAL)
    restored = retargeted[:256] + _nested("e2 0d 82", use=0)
    page = start(display_page, original)
    panel = page.locator("#organizer")
    _open_import_item(page, "Open plan")
    dialog(page).get_by_label("JSON operations").fill(json.dumps([
        {"type": "move_detailed_timing", "params": {"index": 1, "destination": 1, "destination_target": "cta"}},
        {"type": "edit_record", "params": {
            "index": 2, "collection_index": 0, "position": 0, "action": "replace", "wire": "e20d83",
        }},
    ]))
    _check_and_apply(page, original, retargeted)

    view(page, "extensions")
    block = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link")).nth(1)
    block.locator(".ew-block-link").click()
    assert "Use Block actions… → List… → Reset list" in panel.inner_text()
    _ext_more(block, "Reset block")
    _check_and_apply(page, retargeted, restored, direct=True)
    assert not display_page.bodies("/api/write")


def test_equal_bytes_move_and_history_restore_change_only_the_reset_target(display_page):
    a, b = _cta("41 04"), _cta("41 1f")
    original, equal = _edid(a, b), _edid(a, a)
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    slots = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link"))
    notice = "Only saved extension restore points will change."

    def check_target(origins):
        assert current(page) == equal
        assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == origins
        slots.nth(origins.index(2)).locator('select[aria-label="More…"] option', has_text="Reset block").wait_for(
            state="attached",
        )
        assert panel.locator('.ew-row select[aria-label="More…"] option', has_text="Reset block").count() == 1

    _ext_more(slots.first, "Copy block")
    _ext_more(slots.nth(1), "Paste here")
    _check_and_apply(page, original, equal, direct=True)
    check_target([1, 2])

    move = slots.nth(1).locator('button[aria-label$=" up"]')
    move.click()
    assert notice in review(page, direct=True)
    dismiss(page)
    check_target([1, 2])
    move.click()
    assert notice in review(page, direct=True)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2]
    accept(page)
    check_target([2, 1])

    # The newer move and the earlier paste have identical EDID bytes.
    browser_workspace.open_header_menu_item(page, "#history-btn")
    entries = page.locator("#history-drawer[open] article")
    entries.nth(1).get_by_text("Review and restore", exact=True).click()
    page.locator("#diff-apply-btn").wait_for()
    assert notice in page.locator("#modal-root[open]").inner_text()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [2, 1]
    page.locator("#diff-apply-btn").click()
    page.wait_for_function("() => EDIDWIZ.workspace.snapshot()?.data.blockOrigins[0] === 1")
    check_target([1, 2])
    _ext_more(slots.nth(1), "Reset block")
    _check_and_apply(page, equal, original, direct=True)
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("flags", "extra", "compatible"), [
    (1, b"", True), (2, b"", False), (9, b"", False), (0x11, b"\0", False),
])
def test_type_vii_reset_requires_the_same_record_format(display_page, flags, extra, compatible):
    from tests.test_displayid_records import _record, _section, _timing

    first = _record(0x22, _timing(148500), 1)
    second = _record(0x22, _timing(148501) + extra, flags)
    original = _edid(_section(first, second))
    page = start(display_page, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    menu = page.locator('#organizer select[aria-label="More…"]').first
    menu.select_option(label="Remove")
    review(page, direct=True)
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == _edid(_section(second))
    label = "Reset original position 1"
    assert (label in menu.locator("option").all_text_contents()) == compatible
    if compatible:
        menu.select_option(label=label)
        review(page, direct=True)
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
        assert current(page) == _edid(_section(first))
    _action(page, "Detailed resolutions", "Reset list")
    assert current(page) == original
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("version", "tag", "scale"), [(0x13, 3, 10), (0x20, 0x22, 1)])
def test_selected_displayid_list_reset_and_delete_preserve_other_edits_and_links(display_page, version, tag, scale):
    from tests.test_displayid_records import _record, _section, _timing

    a, b, c, d = (_timing(clock // scale) for clock in (148500, 149000, 150000, 151000))
    # Keep a CTA video list and its 4:2:0 capability map between the two timing records.
    linked = _record(0x81, bytes.fromhex("41 10 e2 0f 01"))

    def document(first, last=b""):
        tail = _record(tag, last) if last else b""
        return _edid(_section(_record(tag, first), linked, tail, version=version))

    page = start(display_page, document(a + b, c + d))
    page.get_by_label("Resolution block", exact=True).select_option("1")
    selector = page.get_by_label("DisplayID timing list", exact=True)
    label = "Detailed resolutions · Record 3"
    menu = page.get_by_label(f"{label} list actions", exact=True)
    reset = "Reset from original record 3"
    for position, expected in (("0", document(a, c + d)), ("2", document(a, c))):
        selector.select_option(position)
        if position == "2":
            assert reset not in menu.locator("option").all_text_contents()
        page.get_by_label("More…", exact=True).last.select_option(label="Remove")
        review(page, direct=True)
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
        assert current(page) == expected and selector.input_value() == position

    _action(page, label, reset)
    assert current(page) == document(a, c + d) and selector.input_value() == "2"
    assert reset not in menu.locator("option").all_text_contents()
    _action(page, label, "Delete all", accept_change=False)
    assert selector.input_value() == "2"
    _action(page, label, "Delete all")
    assert current(page) == document(a) and selector.input_value() == ""
    assert not menu.count() and not display_page.bodies("/api/write") and not display_page.errors


def test_independent_detailed_lists_keep_the_required_preferred_timing(display_page, lg_g4):
    page = start(display_page, lg_g4.raw)
    _action(page, "Detailed resolutions", "Keep first only")
    one = current(page)
    assert one != lg_g4.raw and one[54:72] == lg_g4.raw[54:72]
    select_did(page)
    _action(page, "Detailed resolutions", "Delete all")
    assert not displayid_records(current(page)[384:512])
    _action(page, "Detailed resolutions", "Reset list")
    assert current(page) == one
    page.get_by_label("Resolution block", exact=True).select_option(label="Base EDID")
    _action(page, "Detailed resolutions", "Reset list")
    assert current(page) == lg_g4.raw


def _hdmi_document(embedded, vics):
    # Advertise CTA VIC 95 so HDMI VIC 1 always has a matching mode.
    payload = bytes.fromhex("03 0c 00 10 00 00 44 20 00") + bytes([len(vics) << 5]) + vics
    rows = "41 5f " + (bytes([0x60 | len(payload)]) + payload).hex()
    return _edid(_nested(rows, use=0) if embedded else _cta(rows))


@pytest.mark.parametrize("embedded", [False, True])
def test_unassigned_hdmi_resolution_requires_opt_in_and_can_be_repaired(display_page, embedded):
    from tests.test_organizer_browser import set_field

    original = _hdmi_document(embedded, b"\x01")
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()

    def edit_codes():
        closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
        if embedded and closed.count():
            closed.click()
        page.get_by_label("Edit section…", exact=True).select_option(label="HDMI resolutions")
        assert dialog(page).locator("[data-field=allow_unassigned] option:checked").text_content() == "Default No"
        _open_details(dialog(page), "Edit numeric code list")
        return dialog(page).locator("[data-field=vics]")

    edit_codes().fill("0, 1, 5, 255")
    dialog(page).get_by_role("button", name="Review changes").click()
    error = dialog(page).locator(".ew-error:visible")
    error.wait_for()
    assert "codes 1-4" in error.inner_text()
    assert current(page) == original
    _open_details(dialog(page), "Compatibility / offline draft options")
    set_field(page, "allow_unassigned", "true")
    assert "Unknown HDMI VIC 0" in review(page)
    assert current(page) == original
    accept(page, draft=True)
    assert current(page) == _hdmi_document(embedded, bytes([0, 1, 5, 255]))

    codes = edit_codes()
    assert codes.input_value() == "0, 1, 5, 255"
    codes.fill("1")
    review(page)
    accept(page)
    assert current(page) == original
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("codes", "embedded"), [("05", False), ("ff", False), ("0101", False), ("00", True)])
def test_invalid_hdmi_codes_allow_clear_and_full_record_restoration(display_page, codes, embedded):
    original = _hdmi_document(embedded, bytes.fromhex(codes))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    if embedded:
        page.locator("#organizer summary", has_text="CTA collection").first.click()
    menu = page.get_by_label("HDMI resolutions…", exact=True)
    assert "Reset list" not in menu.locator("option").all_text_contents()
    menu.select_option(label="Delete all")
    review(page, direct=True)
    accept(page)
    cleared = _hdmi_document(embedded, b"")
    assert current(page) == cleared
    closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
    if embedded and closed.count():
        closed.click()
    menu.select_option(label="Reset as offline draft")
    assert "unassigned or duplicate HDMI codes" in review(page, direct=True)
    assert current(page) == cleared
    dismiss(page)
    assert current(page) == cleared
    menu.select_option(label="Reset as offline draft")
    review(page, direct=True)
    accept(page, draft=(codes != "0101"))
    assert current(page) == original
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "edit_list" and step["params"]["group"] == "hdmi"
    assert step["params"].get("collection_index") == (0 if embedded else None)
    if embedded and closed.count():
        closed.click()
    menu.select_option(label="Delete all")
    review(page, direct=True)
    accept(page)
    _action(page, "Data blocks", "Reset list")
    assert current(page) == original
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("embedded", "only420", "code"), [
    (False, False, 0), (True, False, 128), (False, True, 220), (True, True, 255),
])
def test_other_tv_code_is_a_reviewed_offline_draft_until_repaired(display_page, embedded, only420, code):
    from tests.test_organizer_browser import control, set_field

    def document(*codes):
        payload = bytes([14, *codes] if only420 else codes)
        wire = (bytes([(0xE0 if only420 else 0x40) | len(payload)]) + payload).hex()
        return _edid(_nested(wire) if embedded else _cta(wire))

    def open_slot(operation):
        if embedded:
            page.locator("#organizer summary", has_text="CTA collection").first.click()
        page.locator("#organizer summary", has_text="resolutions").last.click()
        control(page, operation).last.click()

    # Append to a physical list or replace a native entry in a DisplayID collection.
    original = document(0x84)
    prefix = () if embedded else (0x84,)
    draft = document(*prefix, code)
    page = start(display_page, original)
    view(page, "extensions")
    operation = "set_video_mode" if embedded else "add_video_mode"
    open_slot(operation)
    d = dialog(page)
    menu = d.locator("[data-field=vic]")
    choices = menu.evaluate("e => [...e.options].filter(o => o.value).map(o => [+o.value, o.text])")
    assert sorted(v for v, _ in choices) == [*range(129), *range(193, 256)]
    assert [v for v, text in choices if "offline draft only" in text] == [0, 128, *range(220, 256)]
    assert not d.locator("[data-field=allow_unassigned]").count()
    set_field(page, "vic", 19)
    set_field(page, "native", "true")
    set_field(page, "vic", code)
    assert d.locator("[data-field=native]").is_disabled()
    assert d.locator("[data-field=native]").input_value() == "false"
    assert "Native flag is only defined for VIC 1–64 (CTA-861)." in d.inner_text()
    assert "File export blocked (offline draft still available)" in review(page)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == operation and step.get("collection") == (0 if embedded else None)
    params = step["params"]
    assert params["vic"] == code and params["allow_unassigned"] is True and params["native"] is False
    assert bool(params.get("y420_only")) == only420
    assert current(page) == original
    accept(page, draft=True)
    assert current(page) == draft

    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    download = page.locator("#export-download")
    download.wait_for()
    assert download.is_disabled()
    page.locator("#mod-export-draft").check()
    assert download.is_enabled()
    page.locator("#modal-close").click()

    open_slot("set_video_mode")
    set_field(page, "vic", 19)
    set_field(page, "native", "true")
    _check_and_apply(page, draft, document(*prefix, 0x93))
    repaired = display_page.bodies("/api/modify")[-1]["modifications"][0]
    assert "allow_unassigned" not in repaired["params"]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    assert not display_page.bodies("/api/export") and not display_page.bodies("/api/write")


def test_y420_video_list_needs_explicit_unassigned_code_consent(display_page):
    from tests.test_organizer_browser import control, set_field

    original = _edid(_cta("e2 0e 04"))
    page = start(display_page, original)
    view(page, "extensions")
    control(page, "set_y420_video_modes").first.click()
    d = dialog(page)
    assert d.locator("[data-field=allow_unassigned]").input_value() == ""
    set_field(page, "vics", "4, 128")
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible").wait_for()
    assert current(page) == original
    _open_details(d, "Compatibility / offline draft options")
    set_field(page, "allow_unassigned", "true")
    review(page)
    accept(page, draft=True)
    draft = _edid(_cta("e3 0e 04 80"))
    assert current(page) == draft
    control(page, "set_y420_video_modes").first.click()
    assert dialog(page).locator("[data-field=allow_unassigned]").input_value() == ""
    set_field(page, "vics", "4, 19")
    _check_and_apply(page, draft, _edid(_cta("e3 0e 04 13")))


def test_fields_other_tv_code_clears_native_before_offline_review(display_page):
    original = _edid(_cta("41 10"))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer summary", has_text="Show 1 resolutions").first.click()
    page.get_by_role("button", name="Add TV resolution", exact=True).click()
    d = dialog(page)
    menu = d.locator("[data-field=vic]")
    set_field(page, "vic", 4)
    native = d.locator("[data-field=native]")
    set_field(page, "native", "true")
    d.locator("[data-field=vic_search]").fill("unassigned")
    menu.select_option("128")
    assert "offline draft only" in menu.locator("option:checked").inner_text()
    assert native.is_disabled() and native.input_value() == "false"
    assert "Native flag is only defined for VIC 1–64 (CTA-861)." in d.inner_text()
    review(page)
    keep = d.get_by_role("button", name="Keep as offline draft", exact=True)
    assert keep.is_visible()
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "add_video_mode" and step["extension"] == 1
    params = step["params"]
    assert params["vic"] == 128 and params["native"] is False and params["allow_unassigned"] is True
    assert current(page) == original
    accept(page, draft=True)
    expected = _edid(_cta("42 10 80"))
    assert current(page) == expected
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_reset_follows_a_moved_record_and_keeps_the_address_edit(display_page, embedded):
    def panel(address, *, moved=False, empty=False):
        payload = f"03 0c 00 {address} 00 00 44 20 00"
        hdmi = f"6a {payload} 00" if empty else f"6b {payload} 20 01"
        color = "e3 05 00 00"
        rows = "41 5f " + (f"{color} {hdmi}" if moved else f"{hdmi} {color}")
        return _edid(_nested(rows, use=0) if embedded else _cta(rows))

    page = start(display_page, panel("10"))
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()

    def expand():
        closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
        if embedded and closed.count():
            closed.click()

    def apply(expected, *, direct=True):
        before = current(page)
        assert hashlib.sha256(expected).hexdigest() in review(page, direct=direct)
        assert current(page) == before
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft", exact=True).is_visible())
        assert current(page) == expected
        expand()

    expand()
    page.get_by_role("button", name="Move HDMI capabilities (record 2) down", exact=True).click()
    apply(panel("10", moved=True))
    page.get_by_label("Edit section…", exact=True).select_option(label="HDMI physical address")
    set_field(page, "address", "2.0.0.0")
    apply(panel("20", moved=True), direct=False)
    menu = page.get_by_label("HDMI resolutions…", exact=True)
    menu.select_option(label="Delete all")
    apply(panel("20", moved=True, empty=True))
    menu.select_option(label="Reset list")
    apply(panel("20", moved=True))
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "set_hdmi_vics" and step.get("collection") == (0 if embedded else None)
    assert step["params"] == {"record_index": 2, "vics": [1]}
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("codes", "label"), [("01", "Reset list"), ("0101", "Reset as offline draft")])
def test_hdmi_reset_follows_a_shifted_sole_cta_collection(display_page, codes, label):
    from tests.test_displayid_records import _record, _section, _timing

    def collection(address, vics):
        payload = bytes.fromhex(f"03 0c 00 {address} 00 00 44 20 00") + bytes([len(vics) << 5]) + vics
        return _record(0x81, bytes.fromhex("41 5f") + bytes([0x60 + len(payload)]) + payload)

    vics = bytes.fromhex(codes)
    timing = _record(0x22, _timing(148500))
    original = _edid(_section(timing, collection("10", vics), product=0))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    empty = collection("20", b"")
    _stage_record_edits(page, [
        {"index": 1, "position": 0, "action": "remove"},
        {"index": 1, "position": 0, "action": "replace", "wire": empty.hex()},
    ])
    cleared = _edid(_section(empty, product=0))
    assert current(page) == cleared
    page.locator("#organizer summary", has_text="CTA collection").first.click()
    page.get_by_label("HDMI resolutions…", exact=True).select_option(label=label)
    review(page, direct=True)
    assert current(page) == cleared
    accept(page, draft=len(vics) > 1)
    assert current(page) == _edid(_section(collection("20", vics), product=0))
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    if len(vics) > 1:
        assert step["type"] == "edit_list" and step["params"]["collection_index"] == 0
    else:
        assert step["type"] == "set_hdmi_vics" and step["collection"] == 0
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("original_count", [1, 2])
def test_hdmi_reset_refuses_ambiguous_original_or_current_records(display_page, original_count):
    hdmi = "6b 03 0c 00 10 00 00 44 20 00 20 01 "
    original = _edid(_cta("41 5f " + hdmi * original_count))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    change = {"action": "copy", "position": 1} if original_count == 1 else {"action": "remove", "position": 2}
    _stage_record_edits(page, [{"index": 1, **change}])
    menus = page.get_by_label("HDMI resolutions…", exact=True)
    assert menus.count() == 3 - original_count
    for menu in menus.all():
        assert "Delete all" in menu.locator("option").all_text_contents()
        assert "Reset list" not in menu.locator("option").all_text_contents()
    assert not display_page.bodies("/api/write")


def test_hdmi_resolution_reset_does_not_undo_a_physical_address_edit(display_page, lg_g4):
    from edid_wizard.modifier import set_hdmi_physical_address
    from edid_wizard.parser import parse_edid

    page = start(display_page, lg_g4.raw)
    view(page, "extensions")
    page.locator(".ew-block-link").filter(has_text="CTA").first.click()
    address = set_hdmi_physical_address(lg_g4, "2.0.0.0").raw
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        const plan = [{type:'set_hdmi_physical_address', extension:2, params:{address:'2.0.0.0'}}];
        await ws.commit(await ws.prepare(plan));
    }""")
    assert current(page) == address
    for action in ["Delete all", "Reset list"]:
        page.get_by_label("HDMI resolutions…", exact=True).select_option(label=action)
        review(page, direct=True)
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
        if action == "Delete all":
            assert not parse_edid(current(page)).cta.hdmi_vsdb.hdmi_vics
    assert current(page) == address
    cta_row = page.locator("#organizer .ew-row").filter(
        has=page.locator(".ew-block-link", has_text="CTA"),
    ).first
    _ext_more(cta_row, "Reset block")
    review(page, direct=True)
    accept(page)
    assert current(page) == lg_g4.raw


def test_swap_then_replace_populated_extension_reviews_loss_and_restores_history(display_page):
    first, middle, last = _cta("41 04"), _cta("41 10"), _cta("41 1f")
    original, swapped = _edid(first, middle, last), _edid(last, middle, first)
    replaced = _edid(last, middle, _block(bytes.fromhex("10 01")))
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator(".ew-block-link").first.click()
    _open_details(panel, "Block actions…")
    panel.get_by_label("Swap with…", exact=True).select_option(index=2)
    _check_and_apply(page, original, swapped, direct=True)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [3, 2, 1]
    assert "Block 3 " in panel.locator(".ew-selected .ew-block-link").inner_text()

    _open_details(panel, "Block actions…")
    replace = panel.get_by_label("Replace with empty…", exact=True)
    for commit in (False, True):
        _open_details(panel, "Block actions…")
        replace.select_option(label="Video Timing Block (VTB-EXT)")
        summary = review(page, direct=True)
        assert "discards every timing" in summary and "History" in summary
        assert hashlib.sha256(replaced).hexdigest() in summary and current(page) == swapped
        if not commit:
            dismiss(page)
            assert current(page) == swapped
        else:
            accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == replaced
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [3, 2, 1]
    browser_workspace.open_header_menu_item(page, "#history-btn")
    page.locator("#history-drawer[open] article").nth(1).get_by_text("Review and restore", exact=True).click()
    page.locator("#diff-apply-btn").click()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=swapped.hex())
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [3, 2, 1]
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("cta", "allowed"), [("e1 12", False), ("41 10", True)])
def test_displayid_conversion_requires_readable_embedded_cta(display_page, cta, allowed):
    from tests.test_displayid_records import _record, _section, _timing

    records = _record(3, _timing(14850)) + _record(0x81, bytes.fromhex(cta))
    source = _edid(_section(records.ljust(121, b"\0"), version=0x12, product=1))
    page = start(display_page, source)
    view(page, "extensions")
    panel = page.locator("#organizer")
    convert = panel.get_by_role("button", name="Convert to DisplayID 2.0", exact=True)
    if allowed:
        _open_details(panel, "Block actions…")
        assert convert.is_visible() and convert.is_enabled()
    else:
        assert (
            "Convert to DisplayID 2.0 unavailable: Repair unreadable embedded CTA data in Block 1 before converting."
            in panel.inner_text()
        )
        _open_details(panel, "Block actions…")
        assert convert.is_disabled()
        panel.get_by_text("CTA collection (1)", exact=True).click()
        assert "HDMI Audio header too short" in panel.inner_text()
    assert current(page) == source and not display_page.bodies("/api/modify")


@pytest.mark.parametrize("displayid", [False, True])
def test_keep_shared_list_reviews_loss_and_restores_original_bytes(display_page, displayid):
    from tests.test_displayid_records import _record, _section, _timing

    if displayid:
        record = _record(3, _timing(14850), 1)
        original = _edid(_section(record, version=0x12, product=0))
        expected = _edid(_section(record.ljust(121, b"\0"), product=0))
        label, warning = "Keep unparsed records in DisplayID 2.0", "Incompatible tags"
    else:
        original = _edid(_cta_with_dtd("65 03 0c 00 10 00 41 04", tail=_DTD + _NAME))
        expected = _edid(_block(bytes.fromhex("10 01 01 00 00") + _DTD))
        label, warning = "Keep detailed timings in VTB", "Discard the CTA records"
    page = start(display_page, original)
    view(page, "extensions")
    _open_block_action(page, label)
    summary = review(page, direct=True)
    assert warning in summary and hashlib.sha256(expected).hexdigest() in summary
    assert current(page) == original
    dismiss(page)
    _open_block_action(page, label)
    review(page, direct=True)
    accept(page, draft=displayid)
    assert current(page) == expected
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1]
    _ext_more(page.locator("#organizer .ew-row").filter(has=page.locator(".ew-block-link")).first, "Reset block")
    assert "Restore all 128 bytes" in review(page, direct=True)
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"]["restore_local"] is True
    accept(page)
    assert current(page) == original and not display_page.bodies("/api/write")


def test_exact_extension_paste_checks_all_128_bytes_across_file_switch(display_page):
    block = _block(bytes.fromhex("02 02 08 00 00 00 00 00") + _DTD)
    donor = _edid(block, foreign=True)
    target = _edid(_cta("41 10"))
    page = start(display_page, donor)
    view(page, "extensions")
    panel = page.locator("#organizer")
    _ext_more(panel.locator(".ew-row").filter(has=page.locator(".ew-block-link")).first, "Copy block")
    display_page.upload(target)
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    view(page, "extensions")
    panel.get_by_role("checkbox", name="Require all 128 bytes to match").check()
    _ext_more(panel.locator(".ew-row").filter(has=page.locator(".ew-block-link")).first, "Paste here")
    assert "All 128 bytes" in review(page, direct=True)
    assert current(page) == target
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "copy_extension" and step["params"]["require_exact"] is True
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == _edid(block) and not display_page.bodies("/api/write")


def _vtb_with_standard(standard):
    b = _edid(_block(bytes([16, 1, 6, 4, len(standard) // 2]) + _DTD * 6 +
                     bytes.fromhex("7f 14 29") * 4 + standard))
    return _block(b[:38] + b"".join(bytes([0x81, 0xc0 + i]) for i in range(8)) + b[54:127]) + b[128:]


@pytest.mark.parametrize(("timings", "row_bytes"), [("standard", 2), ("cvt", 3)])
def test_vtb_row_capacity_tracks_unsaved_edits_and_reset(display_page, timings, row_bytes):
    source = _vtb_with_standard(bytes.fromhex("d1 c0"))
    page = start(display_page, source)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    page.locator(f"#organizer [data-operation=set_{timings}_timings]").click()
    form = dialog(page)
    add = form.get_by_role("button", name="+ Add row", exact=True)
    empty = form.get_by_text("0 bytes free · 0 rows available", exact=True)
    empty.wait_for()
    assert add.is_disabled()
    form.get_by_role("button", name="Remove row 1", exact=True).click()
    form.get_by_text(f"{row_bytes} bytes free · 1 row available", exact=True).wait_for()
    add.click()
    assert add.is_disabled() and empty.is_visible()
    form.get_by_role("button", name="Remove row 1", exact=True).click()
    assert add.is_enabled()
    form.get_by_role("button", name="Reset", exact=True).click()
    assert add.is_disabled() and empty.is_visible()
    dismiss(page)
    assert current(page) == source and not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


def test_vtb_capacity_reserves_cvt_and_prevents_overfilling_the_selected_block(display_page):
    full = _vtb_with_standard(bytes.fromhex("d1 c0"))
    page = start(display_page, full)
    panel = page.locator("#organizer")
    page.get_by_label("Resolution block", exact=True).select_option("1")
    panel.get_by_text("0 bytes free · Room for 0 detailed, 0 standard or 0 CVT", exact=False).wait_for()
    assert panel.locator("[data-operation=program_timing]").first.is_disabled()
    assert panel.locator("[data-operation=add_detailed_timing]").first.is_disabled()
    _action(page, "Standard", "Delete all")
    assert current(page) == _vtb_with_standard(b"")
    panel.get_by_text("2 bytes free · Room for 0 detailed, 1 standard or 0 CVT", exact=False).wait_for()
    panel.locator("[data-operation=set_cvt_timings]").click()
    dialog(page).get_by_text("2 bytes free · 0 rows available", exact=True).wait_for()
    assert dialog(page).get_by_role("button", name="+ Add row", exact=True).is_disabled()
    dismiss(page)
    panel.locator("[data-operation=set_standard_timings]").click()
    dialog(page).get_by_text("2 bytes free · 1 row available", exact=True).wait_for()
    add = dialog(page).get_by_role("button", name="+ Add row", exact=True)
    add.click()
    assert add.is_disabled()
    dismiss(page)
    _action(page, "Standard", "Reset list")
    assert current(page) == full and not display_page.bodies("/api/write")


def test_vtb_standard_slots_require_the_base_list_first(display_page):
    page = start(display_page, _edid(_block(bytes.fromhex("10 01 00 01 00 7f 14 29"))))
    page.get_by_label("Resolution block", exact=True).select_option("1")
    panel = page.locator("#organizer")
    panel.get_by_text("119 bytes free · Room for 6 detailed, 59 standard or 39 CVT", exact=False).wait_for()
    panel.get_by_text("Fill all eight base standard timing slots first.", exact=True).wait_for()
    assert panel.locator("[data-operation=set_standard_timings]").is_disabled()
    assert panel.locator("[data-operation=set_cvt_timings]").is_enabled()
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


@pytest.mark.parametrize("target", ["VTB", "CTA"])
def test_convert_timing_block_and_reset_keeps_physical_origin(display_page, target):
    # The map occupies block 1. The unrelated CTA at block 2 must remain untouched.
    sibling = _cta("41 04")
    cta = _edid(_block(bytes.fromhex("f0 02 02")), sibling, _block(bytes.fromhex("02 03 04 00") + _DTD))
    vtb = _edid(_block(bytes.fromhex("f0 02 10")), sibling, _block(bytes.fromhex("10 01 01 00 00") + _DTD))
    original, converted = (cta, vtb) if target == "VTB" else (vtb, cta)
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    slot = panel.locator(".ew-row").filter(has=page.locator(".ew-block-link", has_text="Block 3 "))
    slot.locator(".ew-block-link").click()
    _open_block_action(page, "Convert to " + target)
    review(page, direct=True)
    dismiss(page)
    assert current(page) == original

    _open_block_action(page, "Convert to " + target)
    _check_and_apply(page, original, converted, direct=True)
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "edit_list", "params": {"group": "extension", "action": "to-" + target.lower(), "block": 3},
    }]
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [None, 2, 3]
    reset = slot.locator('select[aria-label="More…"] option', has_text="Reset block")
    _ext_more(slot, "Reset block")
    _check_and_apply(page, converted, original, direct=True)
    assert reset.count() == 0 and not display_page.bodies("/api/write")


def test_conversion_keeps_non_timing_data_safe(display_page):
    original = _edid(_cta("41 10"))
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    assert "Convert to VTB unavailable: Block contains CTA data blocks." in panel.inner_text()
    _open_details(panel, "Block actions…")
    conv = panel.get_by_role("button", name="Convert to VTB", exact=True)
    assert conv.is_disabled() and "CTA data blocks" in (conv.get_attribute("title") or "")
    assert current(page) == original
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


@pytest.mark.parametrize("fmt", ["inf", "dat"])
def test_copy_extensions_reviews_all_rows_and_keeps_local_reset_targets(display_page, fmt):
    local, second = _cta("42 04 10 65 03 0c 00 10 00"), _cta("42 01 13")
    first, last = _cta("41 10 65 03 0c 00 30 00"), _cta("41 13")
    original = _edid(local, second)
    expected = _edid(_cta("41 10 65 03 0c 00 10 00"), last)
    page = start(display_page, original)
    origin = page.evaluate("EDIDWIZ.workspace.snapshot().origin")
    _open_import_item(page, "Copy extensions")
    upload = dialog(page).get_by_label("Extension-only INF or DAT file")
    assert upload.get_attribute("accept") == ".inf,.dat"
    if fmt == "inf":
        rows = _reg(2, last) + b"\n" + _reg(1, first)
    else:
        table = _dat(_edid(first, last)).splitlines(keepends=True)
        rows = b"".join(table[:3] + table[11:])
    upload.set_input_files({"name": "rows." + fmt, "mimeType": "text/plain", "buffer": rows})
    summary = review(page)
    assert "Extension blocks 1, 2" in summary and "cannot verify the source display" in summary
    assert current(page) == original
    dialog(page).get_by_role("button", name="Back", exact=True).click()
    _check_and_apply(page, original, expected)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin") == origin
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2]
    _open_import_item(page, "Copy extensions")
    page.locator("#warning-text", has_text="unedited original").wait_for(state="attached")
    assert not dialog(page).count() and current(page) == expected
    assert len(display_page.bodies("/api/import")) == 2
    view(page, "extensions")
    _ext_more(page.locator("#organizer .ew-row").filter(has=page.locator(".ew-block-link")).first, "Reset block")
    _check_and_apply(page, expected, _edid(local, last), direct=True)
    assert not display_page.bodies("/api/write")


def _open_indexed_copy(page, single, rows, fmt="inf"):
    if single:
        view(page, "extensions")
        page.locator("#organizer .ew-block-link").first.click()
        _open_block_action(page, "Copy from INF")
        label = "Extension INF file"
    else:
        _open_import_item(page, "Copy extensions")
        label = "Extension-only INF or DAT file"
    dialog(page).get_by_label(label).set_input_files({
        "name": "rows." + fmt, "mimeType": "text/plain", "buffer": rows,
    })


@pytest.mark.parametrize(("single", "fmt"), [(False, "inf"), (False, "dat"), (True, "inf")])
def test_indexed_copy_reviews_direct_and_embedded_links_before_applying(display_page, single, fmt):
    before = _edid(_cta(""), _cta_with_dtd("e3 0d 81 83", tail=_DTD * 2), _nested("e2 08 83"))
    incoming = _cta_with_dtd(tail=_DTD)
    expected = _edid(incoming, _cta_with_dtd("e3 0d 81 84", tail=_DTD * 2), _nested("e2 08 84"))
    page = start(display_page, before)
    rows = _reg(1, incoming) if fmt == "inf" else _extension_table(expected, 1)
    _open_indexed_copy(page, single, rows, fmt)
    summary = review(page)
    assert "Extension block 1" in summary and "Updated timing references in blocks 2, 3" in summary
    assert hashlib.sha256(expected).hexdigest() in summary and current(page) == before
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft", exact=True).is_visible())
    assert current(page) == expected
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2, 3]
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("single", [False, True])
def test_indexed_copy_cannot_call_unrelated_data_a_link_update(display_page, single):
    before = _edid(_cta("41 04"), _cta("41 10"))
    incoming = _cta("41 13")
    page = start(display_page, before)
    unexpected = _edid(incoming, _cta("41 1f")).hex()
    if single:
        reply = {"source": unexpected}
    else:
        reply = page.evaluate("EDIDWIZ.workspace.snapshot().data")
        reply.update(edid_hex=unexpected, diff={}, copied_blocks=[1], relinked_blocks=[2])
    display_page.replies["/api/import"] = lambda body: reply
    _open_indexed_copy(page, single, _reg(1, incoming))
    d = dialog(page)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="outside the listed extension blocks").wait_for()
    assert not d.locator(".ew-review").is_visible() and current(page) == before
    assert not display_page.bodies("/api/modify") and not display_page.bodies("/api/write")


@pytest.mark.parametrize("reported", [[], [1, 2], [2, 2]])
def test_indexed_review_requires_exact_relinked_positions(display_page, reported):
    before = _edid(_cta(""), _cta_with_dtd("e2 0d 82", tail=_DTD))
    incoming = _cta_with_dtd(tail=_DTD)
    expected = _edid(incoming, _cta_with_dtd("e2 0d 83", tail=_DTD))
    page = start(display_page, before)
    reply = page.evaluate("EDIDWIZ.workspace.snapshot().data")
    reply.update(edid_hex=expected.hex(), diff={}, copied_blocks=[1], relinked_blocks=reported)
    display_page.replies["/api/import"] = lambda body: reply
    _open_indexed_copy(page, False, _reg(1, incoming))
    d = dialog(page)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="did not identify the retained blocks").wait_for()
    assert not d.locator(".ew-review").is_visible() and current(page) == before
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("live", [False, True], ids=["offline", "display"])
def test_original_only_imports_refuse_changed_reset_targets_even_with_identical_bytes(display_page, live):
    block = _cta("41 10")
    original = _edid(block, block)
    if live:
        display_page.devices[PORT] = original
    page = start(display_page, original, live=live)
    view(page, "extensions")
    slots = page.locator("#organizer .ew-row").filter(has=page.locator(".ew-block-link"))
    slots.first.locator('button[aria-label$=" down"]').click()
    assert "Only saved extension restore points will change" in review(page, direct=True)
    accept(page)
    assert current(page) == original
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [2, 1]
    view(page, "timings")
    for label in ("Copy extensions", "Resolve defaults"):
        _open_import_item(page, label)
        assert not dialog(page).count()
        page.locator("#warning-text", has_text="unedited original").wait_for(state="attached")
    page.locator("#mode-toggle-quick").click()
    page.locator("#guided-delivery-bar").wait_for()
    assert page.locator("#guided-tasks-note").inner_text() == "Edited copy"
    assert page.locator("#guided-bar-status").inner_text() == "Original blocks updated"
    expected_reason = "Change a setting to enable testing and installation." if live else "This file is offline"
    assert expected_reason in page.locator("#guided-delivery-reason").inner_text()
    assert page.locator("#guided-trial-btn").is_disabled() and page.locator("#guided-persist-btn").is_disabled()
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.changed")
    if live:
        browser_workspace.open_header_menu_item(page, "#review-file-btn")
        page.locator("#warning-text", has_text="before reviewing a complete file").wait_for(state="attached")
    page.locator("#guided-preview-btn").click()
    page.locator("#modal-body", has_text="EDID bytes are unchanged").wait_for()
    page.locator("#modal-close").click()
    page.locator("#guided-reset-btn").click()
    page.locator("#modal-footer").get_by_role("button", name="Reset", exact=True).click()
    page.locator("#guided-feedback").wait_for(state="hidden")
    assert page.locator("#guided-reset-btn").is_disabled()
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2]
    assert current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    if live:
        browser_workspace.open_header_menu_item(page, "#review-file-btn")
        page.locator("#review-file-input").wait_for()
        page.locator("#modal-close").click()
    assert not display_page.bodies("/api/import") and not display_page.bodies("/api/write")
    assert not display_page.bodies("/api/persist")


def test_copy_extensions_cannot_replace_pending_live_fields(display_page):
    from tests.test_web_workspace import apply_field

    original = _edid(_cta("42 04 10"))
    display_page.devices[PORT] = original
    page = start(display_page, original, live=True)
    origin = page.evaluate("EDIDWIZ.workspace.snapshot().origin")
    assert origin["connector"] == PORT
    rows = _reg(1, _cta("41 10")).decode("ascii")
    reviewed = page.evaluate("""async rows => {
        window.donor = new File([rows], "extension.inf");
        window.pendingCopy = await EDIDWIZ.workspace.prepareExtensions(donor);
        return pendingCopy.data.origin;
    }""", rows)
    assert reviewed == origin
    view(page, "timings")
    apply_field(page, "gamma", "2.30")
    edited = current(page)
    assert edited != original
    assert page.evaluate("() => EDIDWIZ.workspace.commit(pendingCopy).then(() => false, () => true)")
    assert current(page) == edited
    assert page.evaluate("EDIDWIZ.workspace.snapshot().origin") == origin
    assert len(display_page.bodies("/api/import")) == 1 and not display_page.bodies("/api/write")


@pytest.mark.parametrize("single", [False, True], ids=["copy-extensions", "copy-from-inf"])
def test_copy_extensions_invalid_or_unchanged_donor_never_applies(display_page, single):
    local = _cta("41 10 65 03 0c 00 10 00")
    original = _edid(local)
    page = start(display_page, original)
    revision = page.evaluate("EDIDWIZ.workspace.snapshot().revision")
    _open_indexed_copy(page, single, _reg(2, local))
    d = dialog(page)
    file = d.get_by_label("Extension INF file" if single else "Extension-only INF or DAT file")
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible").wait_for()
    assert not d.locator(".ew-review").is_visible() and current(page) == original
    replacement = _reg(1, _cta("41 10 65 03 0c 00 30 00"))
    file.set_input_files({"name": "same.inf", "mimeType": "text/plain", "buffer": replacement})
    summary = review(page)
    message = "matches the current browser copy" if single else "match the loaded original"
    assert message in summary and "Extension block 1" in summary and "0 changed bytes" in summary
    assert "cannot verify the source display" in summary and hashlib.sha256(original).hexdigest() in summary
    for label in ("Apply changes", "Keep as offline draft"):
        assert not d.get_by_role("button", name=label, exact=True).is_visible()
    dismiss(page)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().revision") == revision
    assert current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")


@pytest.mark.parametrize("revision", [1, 2])
def test_copy_from_inf_for_legacy_cea_reviews_and_preserves_block_layout(display_page, revision):
    original = _edid(_block(bytes([2, revision, 4, 0])))
    incoming = _block(bytes([2, revision, 8, 0]) + bytes(4) + _DTD)
    expected = _edid(incoming)
    page = start(display_page, original)
    _open_indexed_copy(page, True, _reg(1, incoming))
    summary = review(page)
    assert hashlib.sha256(expected).hexdigest() in summary and current(page) == original
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft", exact=True).is_visible())
    assert current(page) == expected and not display_page.bodies("/api/write")


def test_copy_from_inf_reviews_selected_block_and_preserves_local_data(display_page):
    local = _cta("42 04 10 65 03 0c 00 10 00")
    incoming = _cta("41 10 65 03 0c 00 30 00")
    original = _edid(_cta("41 1f"), local)
    page = start(display_page, original)
    view(page, "extensions")
    slots = page.locator("#organizer .ew-row").filter(has=page.locator(".ew-block-link"))
    slots.first.locator(".ew-block-link").click()
    _action(page, "Data blocks", "Delete all")
    edited = _edid(_cta(""), local)
    assert current(page) == edited
    slots.nth(1).locator(".ew-block-link").click()

    def choose(index):
        row = f'HKR,EDID_OVERRIDE,"{index}",0x01,{incoming.hex(",")}\r\n'
        dialog(page).get_by_label("Extension INF file").set_input_files({
            "name": "extension.inf", "mimeType": "text/plain", "buffer": row.encode("ascii"),
        })

    _open_block_action(page, "Copy from INF")
    assert "cannot verify the source display" in dialog(page).inner_text()
    steps = len(display_page.bodies("/api/modify"))
    choose(1)
    dialog(page).get_by_role("button", name="Review changes").click()
    dialog(page).locator(".ew-error:visible", has_text="exactly one INF override for extension 2").wait_for()
    assert current(page) == edited and len(display_page.bodies("/api/modify")) == steps
    choose(2)
    assert "cannot verify the source display" in review(page)
    assert current(page) == edited
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "copy_extension", "params": {"source": _edid(_cta(""), incoming).hex(), "source_index": 2, "index": 2},
    }]
    dismiss(page)
    assert current(page) == edited

    _open_block_action(page, "Copy from INF")
    choose(2)
    expected = _edid(_cta(""), _cta("41 10 65 03 0c 00 10 00"))
    _check_and_apply(page, edited, expected)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1, 2]
    _ext_more(slots.nth(1), "Reset block")
    _check_and_apply(page, expected, edited, direct=True)
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
def test_convert_tv_list_reviews_whole_record_and_can_restore_it_exactly(display_page, embedded):
    def document(wire):
        rows = "41 04 " + wire + " e2 0d 61"
        return _edid(_nested(rows, use=0) if embedded else _cta(rows))

    original, expected = document("42 90 61"), document("e3 0e 90 61")
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator(".ew-block-link").first.click()

    def choose(label):
        if embedded:
            summary = panel.locator("details:not([open]) > summary", has_text="CTA collection")
            if summary.count():
                summary.first.click()
        panel.get_by_role("button", name=label, exact=True).last.click()
        review(page, direct=True)

    choose("Convert to 4:2:0 only")
    dismiss(page)
    assert current(page) == original
    choose("Convert to 4:2:0 only")
    assert current(page) == original
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == expected
    params = {"group": "video", "action": "to-y420", "block": 1, "index": 1}
    if embedded:
        params["collection_index"] = 0
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{"type": "edit_list", "params": params}]
    choose("Convert to regular TV resolutions")
    assert current(page) == expected
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
def test_y420_slot_new_list_reviews_separate_record_and_cancels_cleanly(display_page, embedded):
    def document(extra):
        data = "41 10 e2 0e 61 e2 0f 01" + extra
        return _edid(_nested(data, use=0) if embedded else _cta(data))

    before, after = document(""), document(" e3 0e 60 84")
    page = start(display_page, before)
    view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator(".ew-block-link").first.click()
    if embedded:
        panel.locator("details:not([open]) > summary", has_text="CTA collection").first.click()
    for commit in (False, True):
        browser_workspace.select_option_matching(
            page.get_by_label("CTA controls…", exact=True), "4:2:0-only TV resolutions",
        )
        assert dialog(page).locator('[data-field="create"]:visible').count() == 0
        set_field(page, "vics", "96,4")
        set_field(page, "native_vics", "4")
        assert hashlib.sha256(after).hexdigest() in review(page)
        assert current(page) == before
        op, = display_page.bodies("/api/modify")[-1]["modifications"]
        assert op["extension"] == 1 and op.get("collection") == (0 if embedded else None)
        assert op["params"]["create"] is True and "record_index" not in op["params"]
        if commit:
            accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
            assert current(page) == after
        else:
            dismiss(page)
            assert current(page) == before
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
def test_edit_single_y420_rows_without_replacing_the_list(display_page, embedded):
    def document(wire):
        rows = "41 10 e2 0f 01 " + wire
        return _edid(_nested(rows, use=0) if embedded else _cta(rows))

    original, repaired = document("e4 0e 61 fe 60"), document("e3 0e 61 60")
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator(".ew-block-link").first.click()

    def entries():
        if embedded:
            summary = panel.locator("details:not([open]) > summary", has_text="CTA collection")
            if summary.count():
                summary.first.click()
        record = panel.locator(".ew-record").filter(has=page.locator('[data-operation="set_y420_video_modes"]')).last
        summary = record.locator("details:not([open]) > summary")
        if summary.count():
            summary.first.click()
        return record.locator(".ew-sublist")

    def apply(expected, *, direct=False):
        before = current(page)
        summary = review(page, direct=direct)
        assert current(page) == before
        assert hashlib.sha256(expected).hexdigest() in summary
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
        assert current(page) == expected
        op, = display_page.bodies("/api/modify")[-1]["modifications"]
        assert op["extension"] == 1 and op.get("collection") == (0 if embedded else None)
        assert op["params"]["record_index"] == 2 and op["params"]["y420_only"] is True
        return op

    remove = entries().locator('[data-operation="remove_video_mode"]').nth(1)
    remove.click()
    review(page, direct=True)
    dismiss(page)
    assert current(page) == original
    remove.click()
    op = apply(repaired, direct=True)
    assert (op["params"]["vic"], op["params"]["index"]) == (254, 1)
    entries().get_by_role("button", name="Add 4:2:0-only resolution", exact=True).click()
    set_field(page, "vic", 95)
    apply(document("e4 0e 61 60 5f"))
    entries().locator('[data-operation="set_video_mode"]').last.click()
    set_field(page, "vic", 94)
    apply(document("e4 0e 61 60 5e"))
    entries().get_by_role("button", name=re.compile(r"^Move VIC 94 .* up$")).click()
    apply(document("e4 0e 61 5e 60"), direct=True)
    assert not display_page.bodies("/api/write")


def test_convert_tv_list_refuses_to_drop_a_capability_map(display_page):
    original = _edid(_cta("41 61 e1 0f"))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    page.get_by_role("button", name="Convert to 4:2:0 only", exact=True).click()
    dialog(page).locator(".ew-error:visible", has_text="capability map").wait_for()
    assert not dialog(page).get_by_role("button", name="Apply changes", exact=True).is_visible()
    dismiss(page)
    assert current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.parametrize("audio", [False, True], ids=["physical-video", "nested-audio"])
def test_cta_destination_picker_and_row_add_review_the_requested_list(display_page, audio):
    from tests.test_displayid_records import _record, _section
    from tests.test_organizer_browser import set_field

    def document(rows):
        if audio:
            # Preserve collection 0 and target repeated ADBs inside collection 1.
            return _edid(_section(_record(0x81, b"\x41\x01"), _record(0x81, bytes.fromhex(rows)), product=0))
        return _edid(_cta(rows))

    initial = "23 11 04 10 41 10 23 39 04 20" if audio else "41 10 e3 05 00 00 41 04 e2 0f 02"
    added = initial + (" 23 09 04 01" if audio else " 41 13")
    first = ("26 11 04 10 09 04 04 41 10 23 39 04 20 23 09 04 01" if audio
             else "42 10 1f e3 05 00 00 41 04 e2 0f 04 41 13")
    original = document(initial)
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator(".ew-block-link").first.click()

    def collection():
        if not audio:
            return panel
        area = panel.locator(".ew-record").filter(has_text="CTA collection").last
        if not area.get_by_label("CTA controls…", exact=True).is_visible():
            area.locator("summary").first.click()
        return area

    def fill(new):
        if audio:
            set_field(page, "format_code", 1)
            set_field(page, "channels", 2)
            set_field(page, "sample_rates_khz", 48)
            set_field(page, "bit_depths", 16 if new else 24)
        else:
            set_field(page, "vic", 19 if new else 31)

    def choose():
        label = "Add audio format" if audio else "Add video mode"
        browser_workspace.select_option_matching(collection().get_by_label("CTA controls…", exact=True), label)
        menu = dialog(page).get_by_label("Destination list", exact=True)
        assert menu.locator("option").evaluate_all("items => items.map(i => i.value)") == ["", "new", "0", "2"]
        return menu

    def apply(before, after):
        review(page)
        assert current(page) == before
        accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
        assert current(page) == after
        op, = display_page.bodies("/api/modify")[-1]["modifications"]
        assert op["extension"] == 1 and op.get("collection") == (1 if audio else None)
        return op["params"]

    # Canceling even after a server preview cannot change a record.
    choose().select_option("2")
    fill(False)
    review(page)
    assert display_page.bodies("/api/modify")[-1]["modifications"][0]["params"]["record_index"] == 2
    dismiss(page)
    assert current(page) == original

    menu = choose()
    assert menu.input_value() == ""
    set_field(page, "position", 1)
    menu.select_option("new")
    assert dialog(page).locator("[data-field=position]").is_hidden()
    fill(True)
    params = apply(original, document(added))
    assert params["create"] is True and "record_index" not in params and "position" not in params

    # The Add button inside an existing list pins its physical row.
    area = collection()
    area.locator("summary", has_text="Show 1").first.click()
    label = "Add audio format" if audio else "Add TV resolution"
    area.get_by_role("button", name=label, exact=True).first.click()
    assert not dialog(page).locator("[data-field=list_target], [data-field=create], [data-field=record_index]").count()
    fill(False)
    params = apply(document(added), document(first))
    assert params["record_index"] == 0 and "create" not in params
    assert not display_page.bodies("/api/write")


def test_change_of_cta_destination_during_preview_invalidates_the_reply(display_page):
    from tests.test_organizer_browser import set_field

    original = _edid(_cta("41 10 e3 05 00 00 41 04"))
    page = start(display_page, original)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Add video mode")
    set_field(page, "vic", 19)
    set_field(page, "list_target", 0)
    display_page.delay.add("/api/modify")
    with page.expect_request("**/api/modify"):
        dialog(page).get_by_role("button", name="Review changes").click()
    set_field(page, "list_target", 2)
    display_page.release()
    dialog(page).locator(".ew-error:visible", has_text="changed").wait_for()
    assert dialog(page).locator(".ew-review").is_hidden()
    dismiss(page)
    assert current(page) == original and not display_page.bodies("/api/write")


def test_fields_panel_uses_the_same_cta_list_destinations(display_page):
    def document(rows):
        payload = bytes.fromhex(rows)
        return _edid(_block(bytes([2, 3, 4 + len(payload), 64]) + payload))

    initial = "41 10 23 11 04 10 41 04 23 39 04 20"
    video = "42 10 13 23 11 04 10 41 04 23 39 04 20"
    original = document(initial)
    page = start(display_page, original)
    view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Add video mode")
    set_field(page, "vic", 19)
    set_field(page, "list_target", "0")
    review(page)
    accept(page)
    assert current(page) == document(video)
    browser_workspace.select_option_matching(menu, "Add audio format")
    set_field(page, "list_target", "new")
    set_field(page, "format_code", 1)
    set_field(page, "channels", 2)
    set_field(page, "sample_rates_khz", "44.1, 48")
    set_field(page, "bit_depths", "16")
    review(page)
    accept(page)
    assert current(page) == document(video + " 23 09 06 01")
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("audio", [False, True], ids=["physical-to-embedded-video", "embedded-to-physical-audio"])
def test_mixed_cta_destination_stays_local_after_cancel_and_late_preview(display_page, audio):
    from tests.test_displayid_records import _record, _section
    from tests.test_organizer_browser import set_field

    # Both sources use the same record numbers, but their first lists differ in size.
    direct = "42 10 04 23 11 04 10 41 20 23 39 04 20 e2 0f 20"
    inner = "41 1f 26 19 04 10 21 04 18 41 61 23 29 04 18"

    def document(rows, nested):
        payload = bytes.fromhex(rows)
        cta = _block(bytes([2, 3, 4 + len(payload), 64]) + payload)
        did = _section(_record(0x81, b"\x41\x01"), _record(0x81, bytes.fromhex(nested)), product=0)
        return _edid(cta, did)

    original = document(direct, inner)
    if audio:
        expected = document(direct.replace("23 39 04 20", "26 09 04 01 39 04 20"), inner)
    else:
        # Insert before VIC 97. Its 4:2:0 permission follows it from slot 5 to slot 6.
        expected = document(direct.replace("e2 0f 20", "e2 0f 40"), inner.replace("41 61", "42 13 61"))
    page = start(display_page, original)
    view(page, "extensions")
    panel = page.locator("#organizer")
    slot = 3 if audio else 2

    def open_menu(nested):
        panel.locator(".ew-block-link").nth(int(nested)).click()
        section = panel
        if nested:
            section = panel.locator(".ew-record").filter(has_text="CTA collection").last
            section.locator("summary").first.click()
        label = "Add audio format" if audio else "Add video mode"
        browser_workspace.select_option_matching(section.get_by_label("CTA controls…", exact=True), label)
        d = dialog(page)
        source = "Block 2 · DisplayID 2.0 · CTA in record 2" if nested else "Block 1 · CTA-861"
        assert d.locator("header small").inner_text() == source
        menu = d.get_by_label("Destination list", exact=True)
        first = "2 entries" if nested == audio else "1 entry"
        assert menu.locator("option").all_text_contents() == [
            "Automatic", "New list", f"Record {slot - 1} · {first}", f"Record {slot + 1} · 1 entry",
        ]
        assert menu.input_value() == "" and d.locator("[data-field=position]").input_value() == ""
        return menu

    def choose(nested):
        menu = open_menu(nested)
        menu.select_option(str(slot))
        set_field(page, "position", 1)
        if audio:
            for field, value in (("format_code", 1), ("channels", 2), ("sample_rates_khz", 48), ("bit_depths", 16)):
                set_field(page, field, value)
        else:
            set_field(page, "vic", 19)
        return menu

    def check_target(nested):
        op, = display_page.bodies("/api/modify")[-1]["modifications"]
        assert op["extension"] == (2 if nested else 1)
        assert op.get("collection") == (1 if nested else None)
        assert op["params"]["record_index"] == slot and op["params"]["position"] == 0
        assert "create" not in op["params"]

    choose(audio)
    display_page.delay.add("/api/modify")
    with page.expect_request("**/api/modify"):
        dialog(page).get_by_role("button", name="Review changes").click()
    dialog(page).get_by_role("button", name="Cancel", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    check_target(audio)
    display_page.delay.remove("/api/modify")
    selected = choose(not audio)
    with page.expect_response("**/api/modify") as late:
        display_page.release()
    assert late.value.ok
    late.value.finished()
    assert selected.input_value() == str(slot)
    assert dialog(page).locator(".ew-review").is_hidden() and current(page) == original
    review(page)
    check_target(not audio)
    assert current(page) == original
    accept(page, draft=dialog(page).get_by_role("button", name="Keep as offline draft").is_visible())
    assert current(page) == expected
    open_menu(audio)
    dismiss(page)
    assert current(page) == expected and not display_page.bodies("/api/write")
