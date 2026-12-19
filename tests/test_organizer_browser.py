"""Drive the Expert editor through the authenticated HTTP contract in an isolated browser."""

from __future__ import annotations

import hashlib

import pytest

from edid_wizard.editor import edit_document, editor_catalog, inspect_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import add_extension, edit_record, set_hdr_static
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests.persist_lab import DISPLAY
from tests.test_base_extensions import _INTERLACED
from tests.test_delivery import _display
from tests.test_displayid_records import _record, _section, _timing
from tests.test_video_references import _TYPE7, _cta, _doc, _nested

pytestmark = pytest.mark.e2e
browser = browser_workspace.browser
display_page = browser_workspace.display_page


def start(screen, raw=DISPLAY, *, live=False):
    page = screen.page
    page.locator("#mode-toggle-expert").click()
    if live:
        screen.read()
    else:
        screen.upload(raw)
    page.locator("#organizer .ew-nav").wait_for()
    assert current(page) == raw
    return page


def current(page):
    return bytes.fromhex(page.evaluate("EDIDWIZ.workspace.snapshot().data.edid_hex"))


def view(page, area):
    page.locator(f"#organizer .ew-nav [data-area={area}]").click()


def control(page, operation):
    return page.locator(f"#organizer [data-operation={operation}]")


def dialog(page):
    return page.locator(".ew-dialog[open]")


def set_field(page, name, value):
    field = dialog(page).locator(f'[data-field="{name}"]:visible').first
    if field.evaluate("el=>el.tagName") == "SELECT":
        field.select_option(str(value))
    else:
        field.fill(str(value))


def review(page, *, direct=False):
    d = dialog(page)
    if not direct:
        d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-review:visible, .ew-error:visible").first.wait_for()
    if d.locator(".ew-error").is_visible():
        raise AssertionError(d.locator(".ew-error").inner_text())
    return d.locator(".ew-review").inner_text()


def accept(page, *, draft=False):
    d = dialog(page)
    label = "Keep as offline draft" if draft else "Apply changes"
    d.get_by_role("button", name=label, exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")


def dismiss(page):
    page.keyboard.press("Escape")
    page.locator(".ew-dialog").wait_for(state="detached")


def clean(raw=DISPLAY):
    """A full base block and space to insert a chosen extension type."""
    b = bytearray(raw[:128])
    b[126] = 0
    b[127] = -sum(b[:127]) & 255
    return parse_edid(bytes(b))


def select_did(page):
    page.get_by_label("Resolution block", exact=True).select_option(label="Block 3 · DisplayID 1.2")


def test_all_automatic_timing_choices_match_reviewed_bytes(display_page):
    page = start(display_page)
    select_did(page)
    methods = editor_catalog()["timing_methods"]
    for method in methods:
        if method.startswith("manual"):
            continue
        control(page, "program_timing").first.click()
        select = page.get_by_label("Calculation", exact=True)
        assert select.input_value() == "automatic-pc"
        assert select.evaluate("x=>Object.fromEntries([...x.options].map(o=>[o.value,o.text]))") == methods
        select.select_option(method)
        for key, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60)):
            set_field(page, key, value)
        result = review(page)
        params = {"width": 1920, "height": 1080, "refresh_hz": 60, "method": method, "target": "displayid"}
        expected = edit_document(DISPLAY, [{"type": "program_timing", "extension": 3, "params": params}])
        assert hashlib.sha256(expected.raw).hexdigest() in result
        assert "1920 × 1080p" in result
        assert current(page) == DISPLAY
        dismiss(page)
        assert current(page) == DISPLAY
    assert len(display_page.bodies("/api/modify")) == len(methods) - 2


def test_manual_axes_preview_and_commit_are_identical(display_page):
    page = start(display_page)
    select_did(page)
    control(page, "program_timing").first.click()
    set_field(page, "method", "manual")
    page.get_by_label("Calculate from").select_option("pixel_clock_khz")
    values = {
        "width": 2560, "height": 1440, "pixel_clock_khz": 398640,
        "h_front_porch": 8, "h_sync_width": 32, "h_total": 2640, "h_sync_positive": "+",
        "v_front_porch": 56, "v_sync_width": 8, "v_total": 1510, "v_sync_positive": "-",
    }
    for name, value in values.items():
        set_field(page, name, value)
    set_field(page, "h_constraint", "back_porch")
    set_field(page, "v_constraint", "blanking")
    d = dialog(page)
    assert d.locator("[data-field=h_back_porch]").input_value() == "40"
    assert d.locator("[data-field=v_blanking]").input_value() == "70"
    summary = review(page)
    assert "2640 × 1510 total" in summary and "100.000 Hz" in summary
    assert current(page) == DISPLAY
    d.get_by_role("button", name="Back", exact=True).click()
    set_field(page, "method", "manual-vtotal")
    set_field(page, "refresh_hz", "100")
    assert not d.locator("[data-field=v_blanking]").is_visible()
    assert review(page) == summary
    accept(page)
    updated = current(page)
    assert hashlib.sha256(updated).hexdigest() in summary
    assert updated[:384] == DISPLAY[:384]
    assert updated != DISPLAY
    assert all(sum(updated[i:i + 128]) % 256 == 0 for i in range(0, len(updated), 128))
    assert not display_page.bodies("/api/write")
    view(page, "modes")
    page.locator("#organizer input").fill("2560x1440")
    assert "100.000" in page.locator("#organizer .ew-modes").inner_text()


def test_timing_reset_restores_the_dialog_without_reverting_other_rows(display_page):
    original = browser_workspace.display_with_cta_timing()
    page = start(display_page, original)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Edit raw fields")
    d = dialog(page)
    reset = d.get_by_role("button", name="Reset", exact=True)
    set_field(page, "pixel_clock_khz", 297000)
    reset.click()
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == ""
    set_field(page, "h_image_size_mm", 320)
    set_field(page, "v_image_size_mm", 180)
    base = bytearray(original[:128])
    base[66:69] = bytes.fromhex("40 b4 10")  # 320 × 180 mm in the first detailed timing
    staged = checksum_block(base) + original[128:]
    _check_and_apply(page, original, staged)

    page.get_by_label("Resolution block", exact=True).select_option("1")
    control(page, "program_timing").last.click()
    revision = page.evaluate("EDIDWIZ.workspace.snapshot().revision")

    def fields():
        return d.locator("input,select").evaluate_all("""controls => controls.map(c => [
            c.dataset.field, c.value, c.checked, c.getAttribute('aria-label'), !!c.closest('[hidden]')
        ])""")

    opening = fields()
    set_field(page, "h_constraint", "blanking")
    set_field(page, "v_constraint", "back_porch")
    set_field(page, "width", "")
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible").wait_for()
    reset.click()
    assert fields() == opening
    assert d.locator(".ew-error").is_hidden() and not d.locator("[aria-invalid]").count()
    # The next conversion must start from the restored total, not the old blanking unit.
    set_field(page, "h_constraint", "back_porch")
    assert d.locator("[data-field=h_back_porch]").input_value() == "148"
    set_field(page, "method", "cvt-rb2")
    d.get_by_role("checkbox", name="Use 1000/1001 video rate").check()
    set_field(page, "scan", "i")
    reset.click()
    assert fields() == opening
    assert current(page) == staged
    assert page.evaluate("EDIDWIZ.workspace.snapshot().revision") == revision
    assert len(display_page.bodies("/api/modify")) == 1
    dismiss(page)
    assert current(page) == staged


def test_timing_reset_waits_for_review_and_restores_new_row_defaults(display_page):
    page = start(display_page)
    select_did(page)
    control(page, "program_timing").first.click()
    d = dialog(page)
    reset = d.get_by_role("button", name="Reset", exact=True)
    for key, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60)):
        set_field(page, key, value)
    display_page.delay.add("/api/modify")
    with page.expect_request("**/api/modify"):
        d.get_by_role("button", name="Review changes").click()
    assert reset.is_disabled()
    display_page.release()
    review(page, direct=True)
    assert d.locator("footer button", has_text="Reset").is_hidden()
    d.get_by_role("button", name="Back", exact=True).click()
    assert d.locator("[data-field=width]").input_value() == "1920"
    reset.click()
    for key in ("width", "height", "refresh_hz"):
        assert d.locator(f"[data-field={key}]").input_value() == ""
    assert d.locator(".ew-review").is_hidden()
    assert current(page) == DISPLAY and len(display_page.bodies("/api/modify")) == 1
    assert not display_page.bodies("/api/write")


def test_full_block_fails_without_fallback_to_other_extension(display_page):
    page = start(display_page)
    control(page, "program_timing").first.click()
    for key, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60)):
        set_field(page, key, value)
    d = dialog(page)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error").wait_for()
    assert "slot" in d.locator(".ew-error").inner_text().lower()
    assert not d.locator(".ew-review").is_visible()
    assert current(page) == DISPLAY


def test_pending_response_cannot_commit_a_different_form(display_page):
    page = start(display_page)
    select_did(page)
    control(page, "program_timing").first.click()
    for key, value in (("width", 1920), ("height", 1080), ("refresh_hz", 60)):
        set_field(page, key, value)
    display_page.delay.add("/api/modify")
    with page.expect_request("**/api/modify"):
        dialog(page).get_by_role("button", name="Review changes").click()
    set_field(page, "width", 2048)
    display_page.release()
    d = dialog(page)
    d.locator(".ew-error").wait_for()
    assert "changed" in d.locator(".ew-error").inner_text()
    assert not d.locator(".ew-review").is_visible()
    dismiss(page)
    assert current(page) == DISPLAY


def test_inflated_compression_is_only_an_offline_draft(display_page):
    page = start(display_page, live=True)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").filter(has_text="CTA").first.click()
    record = page.locator("#organizer .ew-record").filter(has_text="HDMI Forum capabilities").first
    record.get_by_label("Edit…", exact=True).select_option(label="Maximum DSC chunk")
    set_field(page, "chunk_kb", 49)
    message = review(page)
    assert "Device use is blocked" in message and "DSC chunk limit" in message
    accept(page, draft=True)
    assert current(page) != DISPLAY
    # The binding still identifies the monitor for its status and recovery actions.
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    page.locator("#mod-write-debugfs-details summary").click()
    assert page.locator("#mod-write-btn").is_disabled()
    assert "DSC chunk limit" in page.locator("#mod-write-reason").inner_text()
    reason = page.evaluate("EDIDWIZ.workspace.delivery().then(()=>'allowed',error=>error.message)")
    assert "DSC chunk limit" in reason
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("kind", ["displayid-2", "cta"])
def test_type_x_switch_to_rb2_sends_only_applicable_fields(display_page, kind):
    native = kind == "displayid-2"
    page = start(display_page, add_extension(clean(), kind).raw)
    view(page, "extensions")
    menu = "DisplayID controls…" if native else "CTA controls…"
    page.get_by_label(menu, exact=True).select_option(label="Type X formula timing")
    dims = {"h_active": 1920, "v_active": 1080} if native else {"width": 1920, "height": 1080}
    alt = "alternate_rate" if native else "video_optimized"
    d = dialog(page)
    interval = d.locator("[data-field=min_vblank_us]")
    assert d.locator(f"[data-field={alt}]").is_hidden()
    for key, value in {**dims, "refresh_hz": 60, "h_blank": 160, "early_vsync": "true", "min_vblank_us": 565}.items():
        set_field(page, key, value)
    set_field(page, "method", "cvt-rb2")
    assert d.locator("[data-field=h_blank]").is_hidden()
    assert d.locator("[data-field=early_vsync]").is_hidden()
    assert interval.is_visible() == native
    expected = dict(dims, create=True, method="cvt-rb2", refresh_hz=60)
    if native:
        assert interval.input_value() == ""
        available = interval.locator('option:enabled:not([value=""])')
        assert set(available.evaluate_all("opts => opts.map(o => o.value)")) == {"300", "460"}
        set_field(page, "min_vblank_us", 300)
        expected.update(timing_type=10, index=0, min_vblank_us=300)
    set_field(page, alt, "true")
    expected[alt] = True
    review(page)
    op = "set_displayid_formula" if native else "set_cta_type10"
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [
        {"type": op, "extension": 1, "params": expected},
    ]


def test_physical_extension_add_edit_reorder_and_remove(display_page):
    base = clean()
    page = start(display_page, base.raw)
    view(page, "extensions")
    for kind in ("cta", "displayid-2"):
        page.get_by_label("New extension type").select_option(kind)
        control(page, "add_extension").first.click()
        review(page, direct=True)
        accept(page)
        base = add_extension(base, kind)
        assert current(page) == base.raw
    menu = page.get_by_label("DisplayID controls…", exact=True)
    menu.select_option(label="Type X formula timing")
    for name, value in (("h_active", 1920), ("v_active", 1080), ("method", "cvt-rb2"), ("refresh_hz", 60)):
        set_field(page, name, value)
    review(page)
    accept(page)
    frame = page.locator("#organizer .ew-record").filter(has_text="Type X formula timing")
    frame.locator("summary").first.click()
    frame.get_by_role("button", name="Edit", exact=True).click()
    assert dialog(page).locator("[data-field=alternate_rate]").is_visible()
    assert dialog(page).locator("[data-field=h_blank]").is_hidden()
    assert dialog(page).locator("[data-field=min_vblank_us]").is_visible()
    dismiss(page)
    frame.get_by_role("button", name="Add Type X formula timing").click()
    for name, value in (("h_active", 1280), ("v_active", 720), ("method", "cvt-rb3"), ("refresh_hz", 60)):
        set_field(page, name, value)
    review(page)
    accept(page)
    frame.locator("summary").first.click()
    control(page, "remove_displayid_descriptor").first.click()
    review(page, direct=True)
    accept(page)
    decoded = parse_edid(current(page)).displayid
    assert [t.h_active for t in decoded.enumerated_timings] == [1280]
    menu.select_option(label="Adaptive-Sync range")
    set_field(page, "min_hz", 0)
    set_field(page, "max_hz", 60)
    review(page)
    accept(page)
    band, = parse_edid(current(page)).displayid.adaptive_sync
    assert (band.min_hz, band.max_hz) == (0, 60)

    before = current(page)
    menu.select_option(label="Tiled display layout")
    d = dialog(page)
    assert "A single enclosure requires a pixel multiplier" in d.inner_text()
    assert "Columns *" in d.inner_text()
    identity = dict(manufacturer="01-23-45", product_code=1, serial_number=1)
    fields = dict(columns=2, rows=1, column=0, row=0, tile_width=1920, tile_height=1080,
                  single_enclosure="true", **identity)
    for key, value in fields.items():
        set_field(page, key, value)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error").wait_for()
    assert "pixel multiplier" in d.locator(".ew-error").inner_text().lower()
    assert current(page) == before
    set_field(page, "pixel_multiplier", 1)
    assert "tiled DisplayID layout requires a product identification" in review(page)
    assert d.get_by_role("button", name="Keep as offline draft", exact=True).is_visible()
    dismiss(page)
    assert current(page) == before

    # The tile group identifier cannot substitute for the display's own identity.
    menu.select_option(label="DisplayID product")
    for key, value in identity.items():
        set_field(page, key, value)
    review(page)
    accept(page)
    menu.select_option(label="Tiled display layout")
    for key, value in dict(fields, pixel_multiplier=1).items():
        set_field(page, key, value)
    review(page)
    accept(page)
    decoded = parse_edid(current(page)).displayid
    assert decoded.data_blocks[0].tag == 0x20 and decoded.product_identity.manufacturer == "01-23-45"
    tile = decoded.tiled_topology
    assert tile.single_enclosure and tile.pixel_multiplier == 1
    assert (tile.top_bezel, tile.bottom_bezel, tile.left_bezel, tile.right_bezel) == (0, 0, 0, 0)

    control(page, "remove_extension").last.click()
    review(page, direct=True)
    accept(page)
    expected = add_extension(clean(), "cta")
    assert current(page) == expected.raw

    # Build a mixed chain in reverse order. Check the selected physical row
    # after insertion and ensure keyboard cancellation leaves the draft alone.
    for kind in ("displayid-2", "displayid-1", "cta"):
        page.get_by_label("New extension type").select_option(kind)
        add = control(page, "add_extension").first
        add.focus()
        page.keyboard.press("Enter")
        review(page, direct=True)
        assert dialog(page).evaluate("dialog => dialog.contains(document.activeElement)")
        if kind == "displayid-1":
            dismiss(page)
            assert current(page) == expected.raw
            add.click()
            review(page, direct=True)
        accept(page)
        expected = add_extension(expected, kind)
        assert current(page) == expected.raw
        selected = page.locator('#organizer .ew-block-link[aria-current="true"]')
        assert selected.inner_text().startswith("Block 3 · ")
    assert [e.raw[:2].hex() for e in expected.extensions] == ["f002", "0203", "0203", "7012", "7020"]


def test_undecoded_cta_in_a_future_displayid_section_keeps_the_record_view_usable(display_page):
    # A 4:2:0-only list normally needs decoded VIC objects to open its typed editor.
    raw = add_extension(clean(), "displayid-2").raw[:128] + _section(bytes.fromhex("81 00 03 e2 0e 61"), version=0x22)
    page = start(display_page, raw)
    view(page, "extensions")
    collection = page.locator("#organizer .ew-record").filter(has_text="CTA collection")
    assert "read-only" in collection.locator("summary").first.inner_text()
    collection.locator("summary").first.click()
    assert "Unsupported DisplayID section version 2.2" in collection.inner_text()
    assert not page.get_by_label("DisplayID controls…", exact=True).count()
    assert not control(page, "set_y420_video_modes").count()
    collection.get_by_label("Record…", exact=True).select_option(label="Edit raw bytes")
    assert dialog(page).locator('[data-field="wire"]').input_value() == "810003e20e61"
    dismiss(page)
    view(page, "timings")
    assert page.get_by_label("Resolution block", exact=True).locator("option").count() == 1
    assert current(page) == raw


def test_unknown_cta_collection_header_keeps_linux_data_read_only(display_page):
    source = add_extension(clean(), "displayid-2")
    wire = bytes.fromhex("81 01 02 41 10")
    source = edit_record(source, 1, "add", wire=wire)
    source = edit_record(source, 1, "add", wire=bytes.fromhex("81 00 02 41 04"))
    page = start(display_page, source.raw)
    view(page, "extensions")
    groups = page.locator("#organizer .ew-record").filter(has_text="CTA collection")
    assert groups.count() == 2
    assert "read-only" in groups.first.locator("summary").first.inner_text()
    groups.first.locator("summary").first.click()
    assert "Unsupported DisplayID CTA collection header" in groups.first.inner_text()
    assert not groups.first.locator("[data-operation=set_video_mode]").count()
    groups.last.locator("summary").first.click()
    groups.last.locator("summary").nth(1).click()
    control(page, "set_video_mode").last.click()
    set_field(page, "vic", 31)
    review(page)
    accept(page)
    assert current(page) == edit_record(source, 1, "replace", position=1, wire=bytes.fromhex("81 00 02 41 1f")).raw


def test_nested_cta_edits_are_pinned_to_one_collection(display_page):
    first = add_extension(clean(), "displayid-2")
    for vic in (16, 4):
        first = edit_record(first, 1, "add", wire=bytes((0x81, 0, 2, 0x41, vic)))
    page = start(display_page, first.raw)
    view(page, "extensions")
    groups = page.locator("#organizer .ew-record").filter(has_text="CTA collection")
    assert groups.count() == 2
    groups.last.locator("summary").first.click()
    groups.last.locator("summary").nth(1).click()
    control(page, "set_video_mode").last.click()
    set_field(page, "vic", 31)
    review(page)
    accept(page)
    result = parse_edid(current(page)).displayid.nested_cta_records
    assert [r.payload for r in result] == [bytes([16]), bytes([31])]
    assert display_page.bodies("/api/modify")[-1]["modifications"][0]["collection"] == 1


@pytest.mark.parametrize("nested", [False, True])
def test_other_audio_keeps_neighboring_formats_and_blocks_device_use(display_page, nested):
    def document(wire):
        records = "41 10 " + wire
        return _doc(clean(), _nested("41 01", records) if nested else _cta(records)).raw

    def enter(*values):
        for index, value in enumerate(values, 1):
            set_field(page, f"byte_{index}", value)

    original = document("29 09 07 01 7a 04 4b 79 04 38")
    display_page.devices[browser_workspace.PORT] = original
    page = start(display_page, original, live=True)
    view(page, "extensions")
    if nested:
        group = page.locator("#organizer .ew-record").filter(has_text="CTA collection").last
        group.locator("summary").first.click()
    page.get_by_text("Show 3 audio formats", exact=True).click()
    assert control(page, "set_audio_format").count() == 2
    control(page, "set_audio_format").last.click()
    assert dialog(page).locator("[data-field=format_code_extension]").is_visible()
    assert dialog(page).locator("[data-field=format_flags]").is_visible()
    dismiss(page)

    page.get_by_role("button", name="Edit other format…").click()
    d = dialog(page)
    assert d.locator("[data-field=byte_1]").input_value() == "122"
    assert d.locator("[data-field=byte_2]").input_value() == "4"
    assert d.locator("[data-field=byte_3]").input_value() == "75"
    enter(135, 132, 170)
    replaced = document("29 09 07 01 87 84 aa 79 04 38")
    summary = review(page)
    assert "Unsupported CTA audio format 0" in summary
    assert hashlib.sha256(replaced).hexdigest() in summary
    d.get_by_role("button", name="Cancel").click()
    d.wait_for(state="detached")
    assert current(page) == original

    page.get_by_role("button", name="Add other format…").click()
    enter(251, 132, 253)
    added = document("2c 09 07 01 7a 04 4b 79 04 38 fb 84 fd")
    summary = review(page)
    assert "Device use is blocked" in summary and "Unsupported CTA audio extension 31" in summary
    assert hashlib.sha256(added).hexdigest() in summary
    assert current(page) == original
    accept(page, draft=True)
    assert current(page) == added
    assert not page.evaluate("EDIDWIZ.workspace.snapshot().data.review.valid_export")
    reason = page.evaluate("EDIDWIZ.workspace.delivery().then(()=>'allowed',error=>error.message)")
    assert "Unsupported CTA audio extension 31" in reason
    assert not display_page.bodies("/api/write")
    operations = [body["modifications"][0] for body in display_page.bodies("/api/modify")]
    for op, wire in zip(operations, ("290907018784aa790438", "2c0907017a044b790438fb84fd"), strict=True):
        params = {"index": 1, "position": 1, "action": "replace", "wire": wire}
        if nested:
            params["collection_index"] = 1
        assert op == {"type": "edit_record", "params": params}


def test_other_audio_refuses_overflow_invalid_bytes_and_assigned_formats(display_page):
    original = _doc(clean(), _cta("3e" + "090701" * 9 + "7a044b")).raw
    page = start(display_page, original)
    view(page, "extensions")
    page.get_by_text("Show 10 audio formats", exact=True).click()
    assert page.get_by_role("button", name="Audio list full (10 formats)").is_disabled()
    page.get_by_role("button", name="Edit other format…").click()
    d = dialog(page)
    for value, message in (("-1", "0 to 255"), ("256", "0 to 255"), ("1.5", "whole number"), ("", "required")):
        set_field(page, "byte_1", value)
        d.get_by_role("button", name="Review changes").click()
        assert message in d.locator(".ew-error:visible").inner_text()
    for index, value in enumerate((121, 4, 56), 1):
        set_field(page, f"byte_{index}", value)
    d.get_by_role("button", name="Review changes").click()
    assert "DRA" in d.locator(".ew-error:visible").inner_text()
    assert not display_page.bodies("/api/modify")
    dismiss(page)
    assert current(page) == original


def test_hdmi_audio_streams_and_legacy_formats_round_trip(display_page):
    page = start(display_page, add_extension(clean(), "cta").raw)
    view(page, "extensions")
    page.get_by_label("CTA controls…", exact=True).select_option(label="HDMI audio")
    set_field(page, "max_streams", 2)
    set_field(page, "non_mixed", "true")
    assert dialog(page).locator("[data-field=layout]").is_hidden()
    review(page)
    accept(page)
    assert current(page)[132:135] == bytes.fromhex("e2 12 05")

    control(page, "set_hdmi_audio").first.click()
    d = dialog(page)
    d.get_by_role("button", name="+ Add row").click()
    formats = d.locator("[data-field=format_code] option")
    assert [option.get_attribute("value") for option in formats.all()] == ["", "1", "9"]
    set_field(page, "format_code", 1)
    set_field(page, "channels", 12)
    d.get_by_label("48 kHz", exact=True).check()
    d.get_by_label("24 bits", exact=True).check()
    assert d.locator("[data-field=format_flags]").is_hidden()
    set_field(page, "speaker_mask", 15)
    set_field(page, "layout", 1)
    review(page)
    accept(page)
    assert current(page)[132:144] == bytes.fromhex("eb 12 05 01 01 0b 04 04 0f 00 00 10")

    control(page, "set_hdmi_audio").first.click()
    assert d.get_by_label("24 bits", exact=True).is_checked()
    set_field(page, "format_code", 9)
    assert d.get_by_label("24 bits", exact=True).is_hidden()
    set_field(page, "format_flags", 240)
    review(page)
    accept(page)
    assert current(page)[132:144] == bytes.fromhex("eb 12 05 01 09 0b 04 f0 0f 00 00 10")

    control(page, "set_hdmi_audio").first.click()
    assert d.locator("[data-field=format_flags]").input_value() == "240"
    d.get_by_label("Remove row 1").click()
    assert d.locator("[data-field=speaker_mask]").is_hidden()
    set_field(page, "max_streams", 1)
    assert d.locator("[data-field=non_mixed]").is_hidden()
    review(page)
    accept(page)
    assert current(page)[132:136] == bytes.fromhex("e3 12 00 00")


def test_infoframe_priority_and_optional_oui_round_trip(display_page):
    source = add_extension(clean(), "cta")
    page = start(display_page, source.raw)
    view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    menu.select_option(label="InfoFrame priorities")
    set_field(page, "additional_vsifs", 1)
    d = dialog(page)
    for value in ("2", "1"):
        d.get_by_role("button", name="+ Add row").click()
        d.locator("[data-field=infoframe_type]").last.select_option(value)
    d.locator("[data-field=oui]").last.fill("3075")
    d.locator("[data-field=flags_hex]").last.fill("a5")
    d.get_by_label("Move row 2 up").click()
    review(page)
    accept(page)
    updated = parse_edid(current(page))
    assert updated.cta.records[0].decoded.descriptors == [(1, 3075, b"\xa5"), (2, None, b"")]
    control(page, "set_infoframes").first.click()
    assert dialog(page).locator("[data-field=flags_hex]").first.input_value() == "a5"
    assert dialog(page).locator("[data-field=infoframe_type]").last.input_value() == "2"


def test_peak_and_average_luminance_are_physical_units(display_page):
    edid = set_hdr_static(add_extension(clean(), "cta"), eotf_pq=True, luminance_codes=[128, 96, 20])
    page = start(display_page, edid.raw)
    view(page, "fields")
    assert float(page.locator("#mod-hdr-max-lum").input_value()) == pytest.approx(800)
    assert float(page.locator("#mod-hdr-max-avg-lum").input_value()) == pytest.approx(400)
    assert float(page.locator("#mod-hdr-min-lum").input_value()) == pytest.approx(8 * (20 / 255) ** 2, abs=0.0001)
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert current(page) == edid.raw


@pytest.mark.parametrize("file_input", [False, True])
def test_transaction_plan_matches_cli_and_preserves_source_until_accept(display_page, file_input):
    from pathlib import Path

    from edid_wizard.editor import parse_operations

    plan = (Path(__file__).resolve().parents[1] / "examples/limit-vrr.json").read_bytes()
    result = edit_document(DISPLAY, parse_operations(plan.decode("utf-8")))
    page = start(display_page)
    page.get_by_role("button", name="Open plan").click()
    d = dialog(page)
    if file_input:
        d.get_by_label("Plan file").set_input_files({
            "name": "limits.json", "mimeType": "application/json", "buffer": plan,
        })
    else:
        d.get_by_label("JSON operations").fill(plan.decode("utf-8"))
    summary = review(page)
    assert "2 planned changes" in summary
    assert hashlib.sha256(result.raw).hexdigest() in summary
    assert current(page) == DISPLAY
    accept(page)
    assert current(page) == result.raw
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("plan", "reason"), [
    (b'[{"type":"set_model_code","params":{"model_code":21,"model_code":22}}]', "uplicate"),
    (b'[{"type":"set_model_code","params":{"model_code":21}},{"type":"bad_step"}]', "Operation 2"),
    (b'["\xff"]', "UTF-8"),
])
def test_plan_rejected_without_partial_commit(display_page, plan, reason):
    page = start(display_page)
    page.get_by_role("button", name="Open plan").click()
    d = dialog(page)
    d.get_by_label("Plan file").set_input_files({
        "name": "steps.json", "mimeType": "application/json", "buffer": plan,
    })
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error").wait_for()
    assert reason in d.locator(".ew-error").inner_text()
    assert not d.locator(".ew-review").is_visible()
    assert current(page) == DISPLAY


def test_displayid_copy_keeps_exact_revision_and_clock(display_page):
    page = start(display_page)
    select_did(page)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    page.get_by_role("button", name="Paste", exact=True).click()
    summary = review(page, direct=True)
    accept(page)
    result = parse_edid(current(page))
    assert hashlib.sha256(result.raw).hexdigest() in summary
    before = parse_edid(DISPLAY).displayid.data_blocks[0]
    after = result.displayid.data_blocks[0]
    assert after.revision == before.revision
    assert after.payload == before.payload + before.payload[:20]


@pytest.mark.parametrize(("source", "destination", "source_khz", "encoded_khz"), [
    (2, 3, 148500, 148500),
    (3, 2, 148500, 148500),
    (3, 2, 148501, 148510),
])
def test_paste_between_displayid_generations_reviews_clock(display_page, source, destination, source_khz, encoded_khz):
    def record(block, clock):
        # A 1920 × 1080 timing with positive sync. Type I and VII use different clock units.
        tag, unit = (3, 10) if block == 2 else (0x22, 1)
        geometry = bytes.fromhex("04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
        return _record(tag, (clock // unit - 1).to_bytes(3, "little") + geometry)

    # In EDID 1.3 block 1 is the map, block 2 is DisplayID 1.2 and block 3 is DisplayID 2.0.
    doc = add_extension(add_extension(clean(), "displayid-1"), "displayid-2")
    before = edit_record(doc, source, "add", wire=record(source, source_khz))
    expected = edit_record(before, destination, "add", wire=record(destination, encoded_khz))
    page = start(display_page, before.raw)
    selector = page.get_by_label("Resolution block", exact=True)
    selector.select_option(str(source))
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option(str(destination))
    page.get_by_role("button", name="Paste", exact=True).click()
    d = dialog(page)
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == str(encoded_khz)
    if source_khz != encoded_khz:
        assert "rounds up to 148510 kHz" in d.inner_text()
    summary = review(page)
    if source_khz != encoded_khz:
        assert "Copied clock 148501 kHz · Encoded clock 148510 kHz" in summary
    else:
        assert "Copied clock" not in summary
    assert current(page) == before.raw
    assert hashlib.sha256(expected.raw).hexdigest() in summary
    accept(page)
    assert current(page) == expected.raw


@pytest.mark.parametrize(("source", "destination"), [(2, 3), (3, 2), (0, 3)])
def test_dialog_paste_maps_stereo_across_compatible_timings(display_page, source, destination):
    # Both DisplayID timing families encode stereo in bits 6:5. In a base
    # DTD the unused right/left selector is allowed to be one even in mono.
    def section(block, stereo):
        timing = bytearray(_timing(14850 if block == 2 else 148500))
        # Include a picture aspect which cannot be inferred from the grid.
        timing[3] = (2 if source and stereo else 4) | (stereo << 5)
        if block == 2:
            return _section(_record(3, timing), _record(0x10, b"\x02\x00\x00"), version=0x12, product=0)
        return _section(_record(0x22, timing, flags=2), _record(0x27, b"\x02\x00\x00"))

    first = bytearray(add_extension(add_extension(clean(), "displayid-1"), "displayid-2").raw[:256])
    first[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1f")
    prefix = checksum_block(first[:128]) + first[128:]
    blocks = {i: section(i, 1 if i == source or not source else 0) for i in (2, 3)}
    original = prefix + blocks[2] + blocks[3]
    blocks[destination] = section(destination, 1 if source else 0)
    expected = prefix + blocks[2] + blocks[3]
    page = start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    edits = control(page, "program_timing").filter(has_text="Edit")
    selector.select_option(str(source))
    edits.first.click()
    dialog(page).get_by_role("button", name="Copy timing", exact=True).click()
    dialog(page).get_by_role("status").filter(has_text="148.500 MHz").wait_for()
    dismiss(page)
    selector.select_option(str(destination))
    edits.first.click()
    dialog(page).get_by_role("button", name="Paste timing", exact=True).click()
    _check_and_apply(page, original, expected)
    assert not display_page.bodies("/api/write")


def _interlaced_section(tag, front, sync=10, blank=45):
    # 74.25 MHz, 1920 × 1080i. DisplayID counts whole frames, including the extra line.
    data = bytearray(_timing(7425 if tag == 3 else 74250))
    data[3] = 0x14
    data[14], data[16], data[18] = blank - 1, front - 1, sync - 1
    record = _record(tag, data)
    return _section(record, version=0x13, product=0) if tag == 3 else _section(record)


@pytest.mark.parametrize("tag", [3, 0x22])
def test_interlaced_paste_rounds_only_at_the_dtd_and_expands_on_return(display_page, tag):
    base = bytearray(_display())
    base[90:108] = base[72:90]
    base[72:90] = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 48 20 42 00 00 1e")
    base[126] = 1
    original = checksum_block(base) + _interlaced_section(tag, 5)
    base[72:90] = _INTERLACED  # A front porch of two lines per field and a sync width of five.
    expected = checksum_block(base) + _interlaced_section(tag, 5)
    page = start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    rows = page.locator('#organizer select[aria-label="More…"]')
    edits = control(page, "program_timing").filter(has_text="Edit")
    d = dialog(page)
    selector.select_option("1")
    rows.first.select_option(label="Copy")
    selector.select_option("0")
    rows.nth(1).select_option(label="Paste here")
    assert "vertical front porch from 5 to 4" in d.inner_text()
    assert d.locator("[data-field=v_front_porch]").input_value() == "4"
    assert d.locator("[data-field=v_total]").input_value() == "1125"
    summary = review(page)
    assert "Copied 5 lines per frame · Encoded 4 lines per frame" in summary
    assert hashlib.sha256(expected).hexdigest() in summary
    dismiss(page)
    assert current(page) == original

    edits.nth(1).click()
    d.get_by_role("button", name="Paste timing", exact=True).click()
    assert "vertical front porch from 5 to 4" in d.inner_text()
    _check_and_apply(page, original, expected)

    rows.nth(1).select_option(label="Copy")
    selector.select_option("1")
    edits.first.click()
    d.get_by_role("button", name="Paste timing", exact=True).click()
    for field, count in (("height", 1080), ("v_front_porch", 4), ("v_sync_width", 10), ("v_total", 1125)):
        assert d.locator(f"[data-field={field}]").input_value() == str(count)
    _check_and_apply(page, expected, checksum_block(base) + _interlaced_section(tag, 4))
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("front", "sync", "blank"), [(1, 10, 45), (5, 9, 45), (5, 10, 44)])
def test_interlaced_paste_cannot_hide_unrepresentable_dtd_counts(display_page, front, sync, blank):
    base = bytearray(_display())
    base[126] = 1
    original = checksum_block(base) + _interlaced_section(0x22, front, sync, blank)
    page = start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    rows = page.locator('#organizer select[aria-label="More…"]')
    selector.select_option("1")
    rows.first.select_option(label="Copy")
    selector.select_option("0")
    rows.first.select_option(label="Paste here")
    d = dialog(page)
    assert d.locator("[data-field=v_front_porch]").input_value() == str(front)
    assert "Paste rounded" not in d.inner_text()
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="Interlaced DTD requires even").wait_for()
    dismiss(page)
    assert current(page) == original and not display_page.bodies("/api/write")


def test_dialog_paste_protects_composite_sync(display_page):
    base = bytearray(clean().raw)
    base[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1e")
    base[72:90] = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 40 b4 10 01 00 14")
    original = checksum_block(base)
    page = start(display_page, original)
    rows = page.locator('#organizer select[aria-label="More…"]')
    rows.first.select_option(label="Copy")
    assert not rows.nth(1).locator('option', has_text="Paste here").count()
    control(page, "program_timing").filter(has_text="Edit").nth(1).click()
    d = dialog(page)
    assert d.get_by_role("button", name="Paste timing", exact=True).is_disabled()
    assert "composite" in d.inner_text().lower()
    dismiss(page)
    assert current(page) == original


def test_manual_list_paste_uses_receiving_display_size(display_page):
    base = bytearray(clean().raw)
    base[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 58 54 21 00 00 1e")
    page = start(display_page, checksum_block(base))
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    base[66:69] = bytes.fromhex("40 b4 10")
    target = add_extension(parse_edid(checksum_block(base)), "cta")
    display_page.upload(target.raw)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    page.get_by_role("button", name="Paste", exact=True).click()
    d = dialog(page)
    for name in ("h_image_size_mm", "v_image_size_mm"):
        assert d.locator(f"[data-field={name}]").input_value() == ""
    review(page)
    accept(page)
    pasted, = parse_edid(current(page)).extension(1).decoded.detailed_timings
    assert (pasted.h_image_size_mm, pasted.v_image_size_mm) == (320, 180)


def test_timing_dialog_clipboard_copies_unapplied_edits_and_compatible_flags(display_page):
    # A changed clock and stereo borders are copied without committing slot 0.
    base = bytearray(clean().raw)
    base[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 02 01 3e")
    base[72:90] = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 40 b4 10 01 00 1e")
    original = checksum_block(base)
    base[72:84] = base[54:66]
    base[72] += 1
    base[87:90] = base[69:72]
    expected = checksum_block(base)
    page = start(display_page, original)
    edits = page.locator('#organizer button[data-operation="program_timing"]').filter(has_text="Edit")
    edits.nth(0).click()
    d = dialog(page)
    paste = d.get_by_role("button", name="Paste timing", exact=True)
    copy = d.get_by_role("button", name="Copy timing", exact=True)
    assert paste.is_disabled()
    set_field(page, "pixel_clock_khz", 148510)
    copy.click()
    d.get_by_role("status").filter(has_text="148.510 MHz").wait_for()
    assert paste.is_enabled()
    set_field(page, "width", "")
    copy.click()
    d.locator(".ew-error:visible").wait_for()
    dismiss(page)
    assert current(page) == original

    edits.nth(1).click()
    paste.click()
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == "148510"
    assert d.locator("[data-field=h_image_size_mm]").input_value() == "320"
    d.get_by_role("button", name="Reset", exact=True).click()
    assert d.locator("[data-field=width]").input_value() == "1280"
    paste.click()
    summary = review(page)
    assert "Stereo code 2" in summary and "Borders 2" in summary
    assert hashlib.sha256(expected).hexdigest() in summary and current(page) == original
    accept(page)
    assert current(page) == expected
    assert not display_page.bodies("/api/write")


def test_paste_here_replaces_a_full_base_slot_without_moving_references(display_page):
    # CTA prefers the second base timing, then the first. Paste a 1080p signal
    # into the 720p slot while retaining its 320 × 180 mm image, border and stereo.
    source = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1e")
    target = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 40 b4 10 01 00 3e")
    cta = checksum_block((bytes.fromhex("02 03 08 01 e3 0d 82 81") + source).ljust(128, b"\0"))
    base = bytearray(clean().raw)
    base[72:90] = target
    base[126] = 1
    original = checksum_block(base) + cta
    base[72:84] = source[:12]
    expected = checksum_block(base) + cta

    page = start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    rows = page.locator('#organizer select[aria-label="More…"]')
    selector.select_option("1")
    rows.first.select_option(label="Copy")
    selector.select_option("0")
    rows.nth(1).select_option(label="Paste here")
    d = dialog(page)
    assert d.locator("[data-field=width]").input_value() == "1920"
    assert d.locator("[data-field=h_image_size_mm]").input_value() == "320"
    assert hashlib.sha256(expected).hexdigest() in review(page)
    dismiss(page)
    assert current(page) == original
    rows.nth(1).select_option(label="Paste here")
    _check_and_apply(page, original, expected)
    (op,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert op["type"] == "program_timing" and op["params"]["replace_index"] == 1
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [1]
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("source", "destination", "flag"), [(3, 2, "preferred"), (2, 3, "ycbcr420")])
def test_paste_here_uses_destination_clock_and_flag_meaning(display_page, source, destination, flag):
    # Bit 7 is preferred in Type I, but 4:2:0 in Type VII revision 2.
    def section(block, khz, marked):
        value = _timing(khz // 10 if block == 2 else khz)
        if not marked:
            value = value[:3] + b"\x04" + value[4:]
        if block == 2:
            return _section(_record(3, value), version=0x12, product=0)
        return _section(_record(0x22, value, flags=2))

    prefix = add_extension(add_extension(clean(), "displayid-1"), "displayid-2").raw[:256]
    blocks = {source: section(source, 148501 if source == 3 else 148510, False),
              destination: section(destination, 148500, True)}
    original = prefix + blocks[2] + blocks[3]
    blocks[destination] = section(destination, 148510, True)
    expected = prefix + blocks[2] + blocks[3]
    page = start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    rows = page.locator('#organizer select[aria-label="More…"]')
    selector.select_option(str(source))
    rows.first.select_option(label="Copy")
    selector.select_option(str(destination))
    rows.first.select_option(label="Paste here")
    d = dialog(page)
    assert d.locator(f"[data-field={flag}]").input_value() == "true"
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == "148510"
    if source == 3:
        assert "rounds up to 148510 kHz" in d.inner_text()
    _check_and_apply(page, original, expected)
    assert page.evaluate("EDIDWIZ.workspace.snapshot().data.blockOrigins") == [None, 2, 3]


def test_copied_timing_survives_another_load_without_reusing_its_slot(display_page):
    page = start(display_page)
    select_did(page)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    # Even an identical timing at the same index belongs to a different source.
    display_page.read()
    select_did(page)
    page.get_by_role("button", name="Paste", exact=True).click()
    d = dialog(page)
    assert d.locator("#ew-title").inner_text() == "Paste as a manual resolution"
    clock = parse_edid(DISPLAY).displayid.timings[0].pixel_clock_khz
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == str(clock)
    dismiss(page)
    assert current(page) == DISPLAY


def _displayid_bytes(*records):
    # Keep the fixture's base timings and build the expected extension without the editor.
    return add_extension(clean(), "displayid-2").raw[:128] + _section(*records)


def _check_and_apply(page, before, expected, *, direct=False):
    summary = review(page, direct=direct)
    assert current(page) == before
    assert hashlib.sha256(expected).hexdigest() in summary
    accept(page)
    assert current(page) == expected


def _nested_cta_pair(*vics):
    # The first collection is a sentinel. All edits must target the second one.
    content = b"".join(bytes((0x41, vic)) for vic in vics)
    return _displayid_bytes(_record(0x81, b"\x41\x01"), _record(0x81, content))


def test_interlaced_cta_type7_shows_only_raw_repair_for_the_affected_timing(display_page):
    progressive = bytes.fromhex(_TYPE7)
    interlaced = bytearray(progressive)
    interlaced[6] |= 0x10
    original = _displayid_bytes(_record(0x81, bytes(interlaced) + progressive))
    page = start(display_page, original)
    view(page, "extensions")
    parent = page.locator("#organizer .ew-record").filter(has_text="CTA collection")
    parent.locator("summary").first.click()
    rows = parent.locator(".ew-record")
    assert "requires progressive timing" in rows.first.inner_text()
    assert not rows.first.locator("[data-operation=set_cta_type7]").count()
    assert rows.last.locator("[data-operation=set_cta_type7]").count() == 1
    rows.first.get_by_label("Record…", exact=True).select_option(label="Edit raw bytes")
    assert dialog(page).locator("[data-field=wire]").input_value() == interlaced.hex()
    set_field(page, "wire", progressive.hex())
    _check_and_apply(page, original, _displayid_bytes(_record(0x81, progressive * 2)))
    assert control(page, "set_cta_type7").count() == 2


def _displayid_timing_pair():
    first, last = _timing(148500), _timing(149000)
    return _displayid_bytes(_record(0x22, first), _record(0x81, b"\x41\x10"), _record(0x22, last))


def _fill_list_timing(page):
    for field, value in (("method", "cvt-rb2"), ("width", 1920), ("height", 1080), ("refresh_hz", 60)):
        set_field(page, field, value)


def test_displayid_record_shortcut_pins_review_and_cancel_to_the_selected_list(display_page):
    original = _displayid_timing_pair()
    page = start(display_page, original)
    view(page, "extensions")
    lists = page.locator("#organizer .ew-record").get_by_role("button", name="Resolutions", exact=True)
    assert lists.count() == 2
    lists.first.click()
    selector = page.get_by_label("DisplayID timing list", exact=True)
    assert selector.input_value() == "0"
    rows = page.locator("#organizer .ew-section .ew-row")
    assert rows.count() == 1 and "148.500 MHz" in rows.first.inner_text()
    control(page, "add_displayid_timing").click()
    assert not dialog(page).locator("[data-field=list_target], [data-field=create], [data-field=record_index]").count()
    dismiss(page)
    add = control(page, "program_timing").first
    add.click()
    assert not dialog(page).locator("[data-field=list_target]").count()
    _fill_list_timing(page)
    review(page)
    encoded = dialog(page).locator(".ew-review .ew-section").first.inner_text()
    assert "Record 1" in encoded and "133.320 MHz" in encoded
    dismiss(page)
    assert current(page) == original and selector.input_value() == "0"
    add.click()
    _fill_list_timing(page)
    params = dict(target="displayid", record_index=0, method="cvt-rb2", width=1920, height=1080, refresh_hz=60)
    expected = edit_document(original, [{"type": "program_timing", "extension": 1, "params": params}]).raw
    _check_and_apply(page, original, expected)
    assert selector.input_value() == "0" and rows.count() == 2
    page.get_by_role("button", name="Edit data blocks", exact=True).click()
    lists.last.click()
    assert selector.input_value() == "2"
    assert rows.count() == 1 and "149.000 MHz" in rows.first.inner_text()
    assert not display_page.bodies("/api/write") and not display_page.errors


def test_displayid_new_list_and_copy_keep_physical_destinations(display_page):
    original = _displayid_timing_pair()
    page = start(display_page, original)
    view(page, "extensions")
    page.get_by_label("DisplayID controls…", exact=True).select_option(label="New Type VII resolution list")
    _fill_list_timing(page)
    params = dict(target="displayid", create=True, method="cvt-rb2", width=1920, height=1080, refresh_hz=60)
    expected = edit_document(original, [{"type": "program_timing", "extension": 1, "params": params}]).raw
    _check_and_apply(page, original, expected)
    selector = page.get_by_label("DisplayID timing list", exact=True)
    assert selector.input_value() == "3"
    selector.select_option("2")
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option("0")
    page.get_by_role("button", name="Paste", exact=True).click()
    blocks = parse_edid(expected).displayid.data_blocks
    copied = _displayid_bytes(
        _record(0x22, _timing(148500) + _timing(149000)), _record(0x81, b"\x41\x10"),
        _record(0x22, _timing(149000)), _record(0x22, blocks[3].payload, flags=blocks[3].revision),
    )
    _check_and_apply(page, expected, copied, direct=True)
    op = display_page.bodies("/api/modify")[-1]["modifications"][0]
    assert op["type"] == "move_displayid_timing" and op["params"]["destination_record_index"] == 0
    assert selector.input_value() == "0" and not display_page.errors


def test_displayid_add_destination_survives_paste_and_rejects_stale_review(display_page):
    original = _displayid_timing_pair()
    page = start(display_page, original)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    control(page, "add_displayid_timing").click()
    raw = dialog(page)
    destination = raw.get_by_label("Destination list", exact=True)
    destination.select_option("new")
    assert raw.locator("[data-field=index]").is_hidden()
    destination.select_option("2")
    assert raw.locator("[data-field=index]").is_visible()
    dismiss(page)
    page.locator('#organizer select[aria-label="More…"]').last.select_option(label="Copy")
    control(page, "program_timing").first.click()
    d = dialog(page)
    select = d.get_by_label("Destination list", exact=True)
    select.select_option("0")
    d.get_by_role("button", name="Paste timing", exact=True).click()
    assert select.input_value() == "0"
    display_page.delay.add("/api/modify")
    with page.expect_request("**/api/modify"):
        d.get_by_role("button", name="Review changes").click()
    select.select_option("2")
    display_page.release()
    d.locator(".ew-error").wait_for()
    assert "changed" in d.locator(".ew-error").inner_text()
    assert not d.locator(".ew-review").is_visible()
    dismiss(page)
    assert current(page) == original
    assert display_page.bodies("/api/modify")[-1]["modifications"][0]["params"]["record_index"] == 0
    assert not display_page.bodies("/api/write") and not display_page.errors


def test_second_cta_collection_duplicate_replace_move_and_restore(display_page):
    original = _nested_cta_pair(16)
    page = start(display_page, original)
    view(page, "extensions")

    def open_second_collection():
        section = page.locator("#organizer .ew-record").filter(has_text="CTA collection").last
        section.locator("summary").first.click()
        return section.locator(".ew-record")

    def record(index, label):
        open_second_collection().nth(index).get_by_label("Record…", exact=True).select_option(label=label)

    record(0, "Duplicate")
    copied = _nested_cta_pair(16, 16)
    _check_and_apply(page, original, copied, direct=True)

    record(1, "Edit raw bytes")
    assert dialog(page).locator("[data-field=wire]").input_value() == "4110"
    set_field(page, "wire", "410")
    dialog(page).get_by_role("button", name="Review changes").click()
    dialog(page).locator(".ew-error:visible").wait_for()
    assert "pairs of hexadecimal digits" in dialog(page).locator(".ew-error").inner_text()
    assert len(display_page.bodies("/api/modify")) == 1
    assert current(page) == copied
    set_field(page, "wire", "41 04")
    replaced = _nested_cta_pair(16, 4)
    _check_and_apply(page, copied, replaced)

    open_second_collection().last.get_by_role("button", name="Move TV resolutions (record 2) up", exact=True).click()
    moved = _nested_cta_pair(4, 16)
    _check_and_apply(page, replaced, moved, direct=True)
    record(0, "Remove")
    _check_and_apply(page, moved, original, direct=True)
    edits = [body["modifications"][0] for body in display_page.bodies("/api/modify")]
    assert all(op["type"] == "edit_record" and op["params"]["collection_index"] == 1 for op in edits)
    assert [op["params"]["position"] for op in edits] == [0, 1, 1, 0]
    assert not display_page.bodies("/api/write")


def test_misplaced_displayid_rows_never_redirect_edits_to_a_native_record(display_page):
    # A legacy Type IV code list, range and interface in a 2.0 section.
    legacy = [
        bytes.fromhex("06 01 01 04"),
        bytes.fromhex("09 00 0f 000000 2f7500 0f aa 2000 18 90 0a00 60"),
        bytes.fromhex("0f 00 0a") + bytes(10),
    ]
    native = [
        bytes.fromhex("23 00 01 3b"),
        bytes.fromhex("25 00 09 ff 00 00 ff ff 0f 30 78 00"),
        bytes.fromhex("26 00 09 06 00 00 00 00 00 00 00 00"),
    ]
    original = _displayid_bytes(*legacy, *native)
    page = start(display_page, original)
    view(page, "extensions")
    for operation in ("set_displayid_codes", "set_displayid_range", "set_displayid_interface"):
        assert control(page, operation).count() == 1
    control(page, "set_displayid_codes").click()
    assert dialog(page).locator('[data-field="codes"]').input_value() == "59"
    set_field(page, "codes", "60")
    review(page)
    accept(page, draft=True)
    native[0] = bytes.fromhex("23 00 01 3c")
    assert current(page) == _displayid_bytes(*legacy, *native)


def test_displayid_range_and_interface_preserve_each_other(display_page):
    timing = bytes.fromhex("25 00 09 ff 00 00 ff ff 0f 30 78 00")
    interface = bytes.fromhex("26 00 09 06 00 00 00 00 00 00 00 00")
    original = _displayid_bytes(timing, interface)
    page = start(display_page, original)
    view(page, "extensions")
    page.get_by_label("DisplayID controls…", exact=True).select_option(label="DisplayID timing range")
    assert dialog(page).locator("[data-field=max_hz]").get_attribute("placeholder") == "Current 120"
    set_field(page, "max_hz", 100)
    narrowed = timing[:-2] + bytes([100, 0])
    updated = _displayid_bytes(narrowed, interface)
    _check_and_apply(page, original, updated)
    control(page, "set_displayid_interface").click()
    assert dialog(page).locator("[data-field=rgb]").input_value() == "8, 10"
    set_field(page, "rgb", "8")
    reduced = interface[:3] + bytes([2]) + interface[4:]
    _check_and_apply(page, updated, _displayid_bytes(narrowed, reduced))
    control(page, "set_displayid_interface").click()
    assert dialog(page).locator("[data-field=rgb]").input_value() == "8"
    set_field(page, "rgb", "8, 10")
    dialog(page).get_by_role("button", name="Cancel", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    assert current(page) == _displayid_bytes(narrowed, reduced)
    operations = [body["modifications"][0] for body in display_page.bodies("/api/modify")]
    assert [op["params"]["record_index"] for op in operations] == [0, 1]
    assert all(op["extension"] == 1 and not op["params"]["create"] for op in operations)
    assert not display_page.bodies("/api/write")


def test_displayid_brightness_reviews_each_independent_limit(display_page):
    timing = bytes.fromhex("25 00 09 ff 00 00 ff ff 0f 30 78 00")
    original = _displayid_bytes(timing)
    page = start(display_page, original)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    menu.select_option(label="SDR brightness range")
    limits = dict(min_sdr_luminance=0.125, max_suggested_sdr_luminance=256.5, max_boost_sdr_luminance=512.5)
    for key, value in limits.items():
        set_field(page, key, value)
    # Exact little-endian binary16 values, independently of the editor's encoder.
    payload = bytes.fromhex("00 30 02 5c 01 60")
    before = _displayid_bytes(timing, _record(0x2E, payload))
    _check_and_apply(page, original, before)
    assert "SDR brightness range" not in menu.locator("option").all_text_contents()
    requests = [{"create": True, **limits}]

    previous = None
    for index, (key, value) in enumerate(limits.items()):
        control(page, "set_displayid_brightness").click()
        d = dialog(page)
        field = d.locator(f"[data-field={key}]")
        assert field.get_attribute("placeholder") == f"Current {value}"
        params = {"create": False, "record_index": 1, f"clear_{key}": True}
        if previous:
            assert d.locator(f"[data-field={previous}]").get_attribute("placeholder") == "Unspecified"
            set_field(page, previous, limits[previous])
            params[previous] = limits[previous]
        # An explicit clear must exclude any typed value for the same limit.
        set_field(page, key, 1.5)
        d.locator(f"[data-field=clear_{key}]").check()
        assert field.is_disabled()
        pos = index * 2
        cleared = payload[:pos] + b"\x00\x80" + payload[pos + 2:]
        after = _displayid_bytes(timing, _record(0x2E, cleared))
        _check_and_apply(page, before, after)
        requests.append(params)
        previous, before = key, after

    assert [body["modifications"] for body in display_page.bodies("/api/modify")] == [
        [{"type": "set_displayid_brightness", "extension": 1, "params": params}] for params in requests
    ]
    assert not display_page.bodies("/api/write")
    assert not display_page.errors


@pytest.mark.parametrize("kind", ["opaque-revision", "displayid-1"])
def test_displayid_brightness_controls_require_a_supported_layout(display_page, kind):
    wire = _record(0x2E, bytes.fromhex("00 30 02 5c 01 60"), flags=1)
    original = _displayid_bytes(wire) if kind == "opaque-revision" else add_extension(clean(), kind).raw
    page = start(display_page, original)
    view(page, "extensions")
    menu = page.get_by_label("DisplayID controls…", exact=True)
    assert menu.is_visible()
    assert "SDR brightness range" not in menu.locator("option").all_text_contents()
    assert control(page, "set_displayid_brightness").count() == 0
    if kind == "opaque-revision":
        page.get_by_label("Record…", exact=True).select_option(label="Edit raw bytes")
        assert dialog(page).locator("[data-field=wire]").input_value() == wire.hex()
        dismiss(page)
    assert current(page) == original
    assert not display_page.bodies("/api/modify")
    assert not display_page.errors


def test_mode_filter_finds_the_second_clock_in_the_same_slot(display_page):
    timing = _record(0x2A, bytes.fromhex("12 7f07 3704 3b 00 01"), 0x20)
    page = start(display_page, _displayid_bytes(timing))
    view(page, "modes")
    page.get_by_label("Search modes", exact=True).fill("131.868")
    result = page.locator("#organizer .ew-modes .ew-description")
    assert result.count() == 1
    detail = result.inner_text()
    assert "Record 1 · Slot 1" in detail and "60.000 Hz" in detail
    assert "59.940 Hz at 131.868 MHz" in detail
    assert "300 µs requested, 303.030 µs calculated" in detail


def test_mode_pages_keep_record_locations_and_reset_on_filter(display_page):
    page = start(display_page)
    view(page, "modes")
    modes = inspect_document(parse_edid(DISPLAY))["modes"]
    assert len(modes) == 48
    area = page.locator("#organizer .ew-modes")
    previous = area.get_by_role("button", name="Previous", exact=True)
    following = area.get_by_role("button", name="Next", exact=True)
    search = page.get_by_label("Search modes", exact=True)

    def check_rows(expected):
        assert area.locator(".ew-description strong").all_text_contents() == [m["signal"]["label"] for m in expected]
        assert area.locator(".ew-description span").all_text_contents() == [
            f"Block {m['block']} · {m['source']}" + (f" {m['code']}" if m["code"] is not None else "")
            + f" · Record {m['record'] + 1} · Slot {m['slot'] + 1}" for m in expected
        ]

    check_rows(modes[:40])
    assert previous.is_disabled() and following.is_enabled()
    following.click()
    check_rows(modes[40:])
    assert previous.is_enabled() and following.is_disabled()
    assert search.evaluate("el => el === document.activeElement")
    previous.click()
    check_rows(modes[:40])
    following.click()
    page.get_by_label("Filter by block", exact=True).select_option("3")
    check_rows([m for m in modes if m["block"] == 3])
    assert not following.count()
    search.fill("3840x2160")
    check_rows([m for m in modes if m["block"] == 3 and m["signal"]["width"] == 3840])
    page.get_by_label("Filter by block", exact=True).select_option("")
    check_rows([m for m in modes if m["signal"]["width"] == 3840])
    search.fill("")
    check_rows(modes[:40])

    # Follow this timing's record and block shortcuts in both directions.
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").filter(has_text="DisplayID").click()
    for location in (".ew-record", ".ew-heading"):
        page.locator(f"#organizer {location}").get_by_role("button", name="Resolutions", exact=True).click()
        assert page.get_by_label("Resolution block", exact=True).input_value() == "3"
        page.get_by_role("button", name="Edit data blocks", exact=True).click()
        assert "Block 3" in page.locator("#organizer .ew-selected .ew-block-link").inner_text()
    assert current(page) == DISPLAY
    assert not display_page.bodies("/api/modify")
