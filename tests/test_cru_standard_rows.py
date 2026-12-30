"""CRU standard resolution entry in the organizer and the eight base fields."""

import pytest

from tests import test_organizer_browser as expert
from tests.test_cru_interchange_parity import _NAME, _SERIAL, _block, _edid

pytestmark = pytest.mark.e2e
browser = expert.browser
display_page = expert.display_page


def _standard(page, index=0):
    if page.get_by_label("Resolution block", exact=True).input_value() != "0":
        expert.control(page, "set_standard_timings").nth(index).click()
    elif index == 0:
        page.get_by_label("Standard list actions", exact=True).select_option(label="Edit base 8 only…")
    elif index == 1:
        page.get_by_label("Standard list actions", exact=True).select_option(label="Edit additional only…")
    else:
        expert.control(page, "set_standard_timings").click()
    return expert.dialog(page)


def _add(form):
    form.get_by_role("button", name="+ Add row", exact=True).click()
    return form.locator(".ew-data-row").last


def _sizes():
    # StandardResolutionClass.cpp lists sizes in this exact order.
    return [
        "640 × 480 (4:3)", "720 × 576 (5:4)", "800 × 600 (4:3)", "1024 × 768 (4:3)",
        "1152 × 864 (4:3)", "1280 × 720 (16:9)", "1280 × 800 (16:10)", "1280 × 960 (4:3)",
        "1280 × 1024 (5:4)", "1440 × 900 (16:10)", "1600 × 900 (16:9)", "1600 × 1200 (4:3)",
        "1680 × 1050 (16:10)", "1792 × 1344 (4:3)", "1800 × 1440 (5:4)", "1856 × 1392 (4:3)",
        "1920 × 1080 (16:9)", "1920 × 1200 (16:10)", "1920 × 1440 (4:3)", "2048 × 1536 (4:3)",
    ]


def test_standard_size_presets_and_other_retain_the_pending_rate(display_page):
    raw = _edid()
    page = expert.start(display_page, raw)
    form = _standard(page)
    row = _add(form)
    picker = row.locator("[data-field=standard_mode]")
    width = row.locator("[data-field=h_active]")
    height = row.locator("[data-field=standard_height]")
    aspect = row.locator("[data-field=aspect_ratio]")
    rate = row.locator("[data-field=refresh_rate]")
    assert picker.locator("option").all_text_contents() == [*_sizes(), "Other"]
    assert [c.input_value() for c in (width, height, aspect, rate)] == ["640", "480", "4:3", "60"]
    rate.fill("73")
    picker.select_option(label="Other")
    width.fill("1368")
    height.fill("770")
    form.get_by_role("button", name="Review changes").click()
    assert "Height must match" in form.locator(".ew-error").inner_text()
    assert not display_page.bodies("/api/modify")
    height.fill("769")
    assert aspect.input_value() == "16:9"
    picker.select_option(label="1280 × 800 (16:10)")
    assert [c.input_value() for c in (width, height, aspect, rate)] == ["1280", "800", "16:10", "73"]
    picker.select_option(label="Other")
    assert [c.input_value() for c in (width, height, aspect, rate)] == ["1368", "769", "16:9", "73"]
    # This file advertises only 1080p60 and no frequency range. A custom
    # 73 Hz timing can be saved as a draft, but cannot pass checked export.
    assert "exceeds the modes of a display with no declared range" in expert.review(page)
    assert not form.get_by_role("button", name="Apply changes", exact=True).count()
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"]["timings"] == [[1368, "16:9", 73]]
    assert expert.current(page) == raw
    expert.accept(page, draft=True)
    assert page.locator("#mod-write-btn").is_disabled()
    assert expert.current(page) == _block(raw[:38] + bytes.fromhex("8c cd") + raw[40:127])
    assert not display_page.bodies("/api/write")


def test_standard_fields_presets_and_custom_height_share_the_encoded_pair(display_page):
    raw = _edid()
    page = expert.start(display_page, raw)
    form = _standard(page, 0)
    row = _add(form)
    picker = row.locator("[data-field=standard_mode]")
    assert picker.locator("option").all_text_contents() == [*_sizes(), "Other"]
    picker.select_option(label="1280 × 800 (16:10)")
    assert row.locator("[data-field=refresh_rate]").input_value() == "60"
    height = row.locator("[data-field=standard_height]")
    assert height.input_value() == "800"
    height.fill("720")
    assert row.locator("[data-field=aspect_ratio]").input_value() == "16:9"
    assert picker.input_value() == "1280/16:9"
    expert.review(page)
    expert.accept(page)
    assert expert.current(page) == _block(raw[:38] + bytes.fromhex("81 c0") + raw[40:127])
    form = _standard(page, 0)
    form.get_by_role("button", name="Remove row 1", exact=True).click()
    expert.review(page)
    expert.accept(page)
    assert expert.current(page) == raw and not display_page.bodies("/api/write")


def test_legacy_standard_size_choices_follow_the_base_revision(display_page):
    page = expert.start(display_page, _edid(rev=2))
    row = _add(_standard(page))
    presets = [s for s in _sizes() if "(16:10)" not in s]
    assert row.locator("[data-field=standard_mode] option").all_text_contents() == [*presets, "Other"]
    row.locator("[data-field=standard_height]").fill("640")
    assert row.locator("[data-field=aspect_ratio]").input_value() == "1:1"
    expert.dismiss(page)
    assert expert.current(page) == _edid(rev=2) and not display_page.bodies("/api/modify")


@pytest.mark.parametrize(("index", "available"), [(0, 8), (1, 6), (2, 14)])
def test_standard_capacity_tracks_base_and_available_descriptor_rows(display_page, index, available):
    page = expert.start(display_page, _edid())
    form = _standard(page, index)
    add = form.get_by_role("button", name="+ Add row", exact=True)
    form.get_by_text(f"{available} rows available", exact=True).wait_for()
    for _ in range(available):
        add.click()
    assert add.is_disabled()
    form.get_by_role("button", name="Remove row 1", exact=True).click()
    assert add.is_enabled()
    form.get_by_text("1 row available", exact=True).wait_for()
    expert.dismiss(page)
    assert expert.current(page) == _edid() and not display_page.bodies("/api/modify")


def test_standard_vtb_size_chooser_writes_only_the_selected_block(display_page):
    ext = _block(bytes.fromhex("10 01 00 00 00"))
    # Give the selected 1920 × 1200 DMT an advertised range above 1080p60.
    limits = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 1e 01 0a") + b" " * 6
    raw = _edid(ext, descriptors=limits + _NAME + _SERIAL)
    base = _block(raw[:38] + b"".join(bytes([0x81, 0xc0 + i]) for i in range(8)) + raw[54:127])
    page = expert.start(display_page, base + ext)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    row = _add(_standard(page))
    row.locator("[data-field=standard_mode]").select_option(label="1920 × 1200 (16:10)")
    expert.review(page)
    assert expert.current(page) == base + ext
    expert.accept(page)
    assert expert.current(page) == base + _block(bytes.fromhex("10 01 00 00 01 d1 00"))
    assert not display_page.bodies("/api/write")
