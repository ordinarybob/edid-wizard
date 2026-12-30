"""CRU 1.5.3 signal transfers and linked manual constraints, with no display access."""

from __future__ import annotations

import hashlib

import pytest

from edid_wizard.editor import edit_document, preview_timing
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import add_extension, program_timing
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests import test_wizards_browser as guided
from tests.test_cru_timing_parity import _open_cta_timing
from tests.test_displayid_records import _record, _section, _timing

browser = browser_workspace.browser
display_page = browser_workspace.display_page
_PREVIEW = "/api/timing-preview"
_DTD = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 80 68 21 00 00 1e")


def _manual(width=4096, clock=700000):
    return dict(
        target="base", width=width, height=1080, method="manual",
        manual=dict(
            h_blanking=280, h_front_porch=88, h_sync_width=44, h_sync_positive=True,
            v_blanking=45, v_front_porch=4, v_sync_width=5, v_sync_positive=True,
            pixel_clock_khz=clock,
        ),
    )


def _border_display(revision=4):
    raw = bytearray(expert.clean().raw)
    raw[18:20] = bytes([1, revision])
    raw[54:72] = _DTD
    return checksum_block(raw)


@pytest.mark.parametrize(("method", "inputs"), [
    ("gtf", {"h_rate_khz": 60}), ("gtf", {"pixel_clock_khz": 74250, "interlaced": True}),
    ("gtf", {"refresh_hz": 60}), ("cvt", {"refresh_hz": 60}), ("cvt-rb", {"refresh_hz": 60}),
])
def test_vesa_margin_calculator_preview_matches_encoded_base_dtd(method, inputs):
    raw = _border_display()
    params = dict(method=method, target="base", replace_index=0, width=1920, height=1080, margins=True, **inputs)
    op = {"type": "program_timing", "params": params}
    preview = preview_timing(raw, op)
    changed = program_timing(parse_edid(raw), **params)
    dtd = changed.base.detailed_timings[0]
    for name in ("h_active", "h_border", "v_border", "h_total", "frame_v_total", "pixel_clock_khz",
                 "refresh_rate", "frame_rate", "h_rate_khz"):
        assert preview[name] == getattr(dtd, name)
    assert dtd.h_border and dtd.v_border
    assert changed.raw[:54] == raw[:54] and changed.raw[72:127] == raw[72:127]
    if "h_rate_khz" in inputs:
        assert (dtd.h_border, dtd.v_border, dtd.h_total, dtd.frame_v_total) == (32, 19, 2640, 1152)
        inherited = preview_timing(changed.raw, {"type": "program_timing",
                                                "params": dict(_manual(1920, 148500), replace_index=0)})
        assert (inherited["h_total"], inherited["frame_v_total"]) == (2264, 1163)
        assert inherited["edit_refresh_hz"] == 60


@pytest.mark.parametrize(("extra", "revision", "reason"), [
    ({}, 3, "base EDID 1.4"), ({"h_border": 0}, 4, "explicit borders"),
    ({"v_border": 3}, 4, "explicit borders"), ({"refresh_hz": 60}, 4, "exactly one"),
    ({"pixel_clock_khz": 148500}, 4, "exactly one"), ({"method": "cvt"}, 4, "Only GTF"),
])
def test_margin_plan_and_preview_reject_competing_inputs(extra, revision, reason):
    raw = _border_display(revision)
    params = dict(target="base", replace_index=0, width=1920, height=1080, method="gtf", margins=True, h_rate_khz=60)
    params.update(extra)
    with pytest.raises(ValueError, match=reason):
        preview_timing(raw, {"type": "program_timing", "params": params})
    with pytest.raises(ValueError, match=reason):
        program_timing(parse_edid(raw), **params)


@pytest.mark.parametrize("border", ["h_border", "v_border"])
def test_direct_rb2_rejects_explicit_borders_in_preview_and_programming(border):
    raw = _border_display()
    params = dict(width=1920, height=1080, refresh_hz=60, method="cvt-rb2", replace_index=0)
    params[border] = 1
    op = {"type": "program_timing", "params": params}
    with pytest.raises(ValueError, match="CVT-RB2 requires zero borders"):
        preview_timing(raw, op)
    with pytest.raises(ValueError, match="CVT-RB2 requires zero borders"):
        program_timing(parse_edid(raw), **params)


def test_direct_rb2_clears_inherited_cta_borders_in_preview_and_programming():
    raw = bytearray(browser_workspace.display_with_cta_timing())
    raw[128 + 4 + 15:128 + 4 + 17] = bytes([3, 2])
    original = bytes(raw[:128]) + checksum_block(raw[128:])
    doc = parse_edid(original)
    old = doc.cta.detailed_timings[0]
    assert (old.h_border, old.v_border) == (3, 2)
    params = dict(target="cta", width=1920, height=1080, refresh_hz=60, method="cvt-rb2", replace_index=0)
    preview = preview_timing(original, {"type": "program_timing", "params": params})
    timing = program_timing(doc, **params).cta.detailed_timings[0]
    assert (timing.h_border, timing.v_border) == (preview["h_border"], preview["v_border"]) == (0, 0)
    assert (timing.h_total, timing.frame_v_total, timing.refresh_rate) == (2000, 1111, 60)


@pytest.mark.parametrize("method", ["gtf", "cvt", "cvt-rb", "cvt-rb2-standard"])
def test_explicit_borders_still_apply_to_margin_capable_formulas_and_cru(method):
    raw = _border_display()
    params = dict(width=1920, height=1080, refresh_hz=60, method=method, replace_index=0, h_border=3, v_border=2)
    preview = preview_timing(raw, {"type": "program_timing", "params": params})
    timing = program_timing(parse_edid(raw), **params).base.detailed_timings[0]
    assert (timing.h_border, timing.v_border) == (preview["h_border"], preview["v_border"]) == (3, 2)
    assert (timing.h_total, timing.frame_v_total) == (preview["h_total"], preview["frame_v_total"])


def test_unrepresentable_fixed_gtf_clock_is_not_rounded_to_a_different_request():
    params = dict(target="base", replace_index=0, width=1920, height=1080, method="gtf", pixel_clock_khz=148503)
    raw = _border_display()
    with pytest.raises(ValueError, match="multiple of 10"):
        preview_timing(raw, {"type": "program_timing", "params": params})
    with pytest.raises(ValueError, match="multiple of 10"):
        program_timing(parse_edid(raw), **params)


def _open_timing_list(page):
    details = page.locator("#wizard-dialog details.wiz-advanced")
    if details.get_attribute("open") is None:
        details.locator("> summary").click()
    return page.locator("#wiz-timing-list")


def _bordered_gtf_calculator(display_page, original, wizard):
    page = expert.start(display_page, original)
    if wizard:
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("0")
        page.locator("#wiz-timing-action").select_option("replace-0")
        page.locator("#wiz-width").fill("1920")
        page.locator("#wiz-height").fill("1080")
        page.locator("#wiz-method").select_option("gtf")
        page.locator("#wiz-rate-source").select_option("h_rate_khz")
        page.locator("#wiz-h-rate").fill("60")
        page.locator("#wiz-margins").check()
    else:
        expert.control(page, "program_timing").filter(has_text="Edit").first.click()
        dialog = expert.dialog(page)
        dialog.locator("[data-field=method]").select_option("gtf")
        dialog.get_by_label("Calculate from", exact=True).select_option("h_rate_khz")
        dialog.locator("[data-field=h_rate_khz]").fill("60")
        dialog.locator("[data-field=margins]").check()
    return page


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "guided"])
def test_user_can_calculate_gtf_from_horizontal_rate_with_margins(display_page, wizard):
    original = _border_display()
    page = _bordered_gtf_calculator(display_page, original, wizard)
    output = _calculate(page)
    assert "2640 × 1152" in output.inner_text() and "2576 × 1114" in output.inner_text()
    assert not display_page.bodies("/api/modify")
    if wizard:
        steps = guided._review(display_page)
    else:
        expert.review(page)
        steps = display_page.bodies("/api/modify")[-1]["modifications"]
    params = steps[0]["params"]
    assert params["margins"] and params["h_rate_khz"] == 60
    assert not params.keys() & {"refresh_hz", "manual", "pixel_clock_khz"}
    assert "2640 × 1152" in page.locator(".ew-signal:visible").inner_text()
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "guided"])
def test_bordered_gtf_manual_and_qft_keep_the_clock_and_wire_totals(display_page, wizard):
    original = _border_display()
    page = _bordered_gtf_calculator(display_page, original, wizard)

    def field(key, control):
        return page.locator("#wiz-" + control) if wizard else expert.dialog(page).locator(f"[data-field={key}]")

    method = field("method", "method")
    driver = page.get_by_label("Calculate from", exact=True)
    horizontal = field("h_rate_khz", "h-rate")
    pixel = field("pixel_clock_khz", "pixel-clock")

    # QFT solves the raw 2576 × 1114 geometry, then adds the borders once.
    method.select_option("manual-vtotal")
    field("adjust_pixel_clock", "clock-mode").wait_for()
    assert field("refresh_hz", "refresh").input_value() == "55.198"
    assert pixel.input_value() == "158400"
    assert "2640 × 1152" in _calculate(page).inner_text()

    method.select_option("gtf")
    horizontal.wait_for()
    assert horizontal.input_value() == "60"
    driver.select_option("pixel_clock_khz")
    pixel.wait_for()
    assert pixel.input_value() == "158400"

    # Shift one line from back to front to force a fresh manual calculation.
    method.select_option("manual")
    front = field("v_front_porch", "v-front")
    front.wait_for()
    driver.select_option("h_rate_khz")
    horizontal.wait_for()
    assert horizontal.input_value() == "61.49"
    front.fill("2")
    field("v_back_porch", "v-size").fill("29")
    if wizard:
        steps = guided._review(display_page)
    else:
        expert.review(page)
        steps = display_page.bodies("/api/modify")[-1]["modifications"]
    params = steps[0]["params"]
    assert params["manual"]["h_rate_khz"] == 61.49
    assert (params["h_border"], params["v_border"]) == (32, 19)
    signal = page.locator(".ew-signal:visible").inner_text()
    assert "158400 kHz pixel clock" in signal and "2640 × 1152" in signal
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("wizard", "next_method"), [(False, "manual"), (True, "manual-vtotal")])
def test_manual_keeps_cleared_gtf_borders_on_replacement(display_page, wizard, next_method):
    raw = bytearray(_border_display())
    raw[69:71] = bytes([32, 19])
    original = checksum_block(raw)
    page = _bordered_gtf_calculator(display_page, original, wizard)
    page.locator("#wiz-margins" if wizard else ".ew-dialog [data-field=margins]").uncheck()
    method = page.locator("#wiz-method" if wizard else ".ew-dialog [data-field=method]")
    before = _calculate(page).inner_text()
    assert "2560 × 1114 total" in before and "153600 kHz pixel clock" in before
    method.select_option(next_method)
    assert _calculate(page).inner_text() == before
    if wizard:
        steps = guided._review(display_page)
    else:
        expert.review(page)
        steps = display_page.bodies("/api/modify")[-1]["modifications"]
    params = steps[0]["params"]
    assert params["h_border"] == params["v_border"] == 0
    assert "Wire totals" not in page.locator(".ew-signal:visible").inner_text()
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["horizontal", "clock"])
def test_return_to_gtf_recomputes_hidden_rate_after_cvt_edit(display_page, wizard):
    page = _bordered_gtf_calculator(display_page, _border_display(), wizard)
    if wizard:
        page.locator("#wiz-rate-source").select_option("pixel_clock_khz")
        driver = page.locator("#wiz-pixel-clock")
        method, refresh = page.locator("#wiz-method"), page.locator("#wiz-refresh")
    else:
        dialog = expert.dialog(page)
        driver = dialog.locator("[data-field=h_rate_khz]")
        method, refresh = dialog.locator("[data-field=method]"), dialog.locator("[data-field=refresh_hz]")
    driver.wait_for()
    assert driver.input_value() == ("158400" if wizard else "60")
    method.select_option("cvt-rb2")
    refresh.fill("60")
    method.select_option("gtf")
    driver.wait_for()
    # 1920×1080 CVT-RB2 at 60 Hz uses 2000 × 1111, with no separate borders.
    assert driver.input_value() == ("133320" if wizard else "66.66")
    assert not display_page.bodies("/api/modify")


def test_calculation_only_preview_needs_no_source_slot_or_descriptor_capacity():
    doc = expert.clean()
    params = _manual()
    signal = preview_timing(doc.raw, {"type": "program_timing", "params": params})
    assert (signal["h_active"], signal["pixel_clock_khz"]) == (4096, 700000)
    assert signal["refresh_rate"] == pytest.approx(700000000 / (4376 * 1125))
    with pytest.raises(ValueError, match="DisplayID"):
        program_timing(doc, **params)
    with pytest.raises(ValueError):
        program_timing(doc, **_manual(1920, 148500))
    assert preview_timing(doc.raw, {"type": "program_timing", "params": _manual(1920, 148500)})["edit_refresh_hz"] == 60


def test_preview_limits_keep_the_source_tick_and_reject_bad_geometry():
    raw = expert._displayid_bytes(_record(0x22, _timing(148501)))
    operation = {"type": "program_timing", "extension": 1,
                 "params": dict(_manual(1920, 167772159), target="displayid", replace_index=0)}
    assert preview_timing(raw, operation)["pixel_clock_khz"] == 167772159
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        program_timing(parse_edid(raw), **operation["params"])
    operation["params"]["manual"]["pixel_clock_khz"] = 167772161
    with pytest.raises(ValueError, match="pixel_clock_khz"):
        preview_timing(raw, operation)
    with pytest.raises(ValueError, match="multiple of 10"):
        preview_timing(raw, {"type": "program_timing", "params": _manual(1920, 148501)})
    invalid = _manual()
    invalid["manual"]["h_blanking"] = 130
    with pytest.raises(ValueError, match="exceeds blanking"):
        preview_timing(raw, {"type": "program_timing", "params": invalid})


def test_timing_preview_cannot_ignore_a_nested_collection_selector():
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)))
    params = dict(_manual(1920, 148500), target="displayid", replace_index=0)
    step = {"type": "program_timing", "params": params, "extension": 1, "collection": 0}
    with pytest.raises(ValueError, match="program_timing"):
        preview_timing(raw, step)
    with pytest.raises(ValueError, match="collection"):
        edit_document(raw, [step])


@pytest.mark.parametrize(("fields", "reason"), [
    ({"target": "unknown"}, "timing"),
    ({"position": 0, "replace_index": 0}, "replace"),
    ({"record_index": 0}, "DisplayID target"),
    ({"preferred": False}, "EDID"),
    ({"target": "displayid", "h_border": 0}, "EDID"),
    ({"target": "displayid", "create": True, "record_index": 0}, "existing record"),
    ({"target": "displayid", "record_index": 0, "replace_index": 1}, "index out of range"),
])
def test_preview_and_commit_reject_incompatible_timing_destinations(fields, reason):
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)), _record(0x22, _timing(148501)))
    step = {"type": "program_timing", "params": _manual(1920, 148500) | fields}
    with pytest.raises(ValueError, match=reason):
        preview_timing(raw, step)
    with pytest.raises(ValueError, match=reason):
        edit_document(raw, [step])


@pytest.mark.parametrize("flag", ["preferred", "ycbcr420", "cru_type_i", "cru_image_size"])
def test_timing_insert_rejects_numeric_zero_as_a_boolean(flag):
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)))
    doc = parse_edid(raw)
    params = dict(_manual(1920, 148501), target="displayid")
    with pytest.raises(ValueError, match=flag + " must be a boolean"):
        program_timing(doc, **params, **{flag: 0})
    assert doc.raw == raw


@pytest.mark.parametrize(("revision", "wrong_flag"), [(0, "ycbcr420"), (2, "preferred")])
def test_type_vii_replacement_cannot_reinterpret_bit_seven(revision, wrong_flag):
    raw = expert._displayid_bytes(_record(0x22, _timing(148500), flags=revision))
    params = dict(_manual(1920, 148500), target="displayid", replace_index=0)
    step = {"type": "program_timing", "params": params}
    params[wrong_flag] = True
    with pytest.raises(ValueError, match="revision"):
        preview_timing(raw, step)
    with pytest.raises(ValueError, match="revision"):
        edit_document(raw, [step])
    params[wrong_flag] = False
    preview = preview_timing(raw, step)
    assert (preview["preferred"], preview["ycbcr420"]) == (revision == 0, revision == 2)
    assert edit_document(raw, [step]).raw == raw


def test_preview_uses_the_selected_record_for_exact_polarity_and_flags():
    source = bytearray(_timing(148501))
    source[3] = 0xA2  # 4:3 aspect, stereo 1 and 4:2:0 for revision 2.
    source[9] &= 0x7F
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)), _record(0x22, source, flags=2))
    params = dict(target="displayid", width=1920, height=1080, refresh_hz=60, method="exact",
                  replace_index=0, record_index=1)
    timing = preview_timing(raw, {"type": "program_timing", "params": params, "extension": 1})
    assert (timing["h_sync_positive"], timing["v_sync_positive"]) == (False, True)
    assert (timing["preferred"], timing["ycbcr420"], timing["stereo"], timing["aspect_code"]) == (False, True, 1, 2)
    assert "record_index" not in timing and "slot" not in timing


@pytest.mark.parametrize(("placement", "revision"), [
    ({}, 2), ({"position": 0}, 0), ({"record_index": 1}, 2),
    ({"preferred": True}, 0), ({"create": True}, 0), ({"position": 0, "ycbcr420": True}, 2),
])
def test_unsaved_timing_uses_the_same_bit_seven_as_the_selected_list(placement, revision):
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)), _record(0x22, _timing(148501), flags=2))
    params = dict(_manual(1920, 148502), target="displayid", **placement)
    operation = {"type": "program_timing", "params": params, "extension": 1}
    clip = preview_timing(raw, operation)
    saved = edit_document(raw, [operation])
    added, = (t for t in saved.displayid.timings if t.pixel_clock_khz == 148502)
    assert clip["revision"] == added.revision == revision
    assert clip["preferred"] == added.preferred and clip["ycbcr420"] == added.ycbcr420


@pytest.mark.parametrize(("method", "width"), [("cvt", 1360), ("cvt-rb", 1360), ("gtf", 1368)])
def test_cru_size_uses_the_final_encoded_width_after_formula_rounding(method, width):
    raw = bytearray(expert.clean().raw)
    raw[54:72] = _DTD
    doc = parse_edid(checksum_block(raw))
    default = program_timing(doc, 1366, 768, 60, method=method, replace_index=0)
    assert default.base.raw[66:69] == _DTD[12:15]
    result = program_timing(doc, 1366, 768, 60, method=method, replace_index=0, cru_image_size=True)
    timing = result.base.detailed_timings[0]
    assert (timing.h_active, timing.h_image_size_mm, timing.v_image_size_mm) == (width, width // 4, 192)


@pytest.mark.parametrize("extra", [{"h_image_size_mm": 400}, {"v_image_size_mm": 200}, {"target": "displayid"}])
def test_cru_size_rejects_conflicting_dimensions_or_displayid(extra):
    raw = expert._displayid_bytes(_record(0x22, _timing(148500)))
    params = dict(_manual(1920, 148500), replace_index=0, cru_image_size=True, **extra)
    operation = {"type": "program_timing", "params": params}
    with pytest.raises(ValueError, match="cru_image_size"):
        preview_timing(raw, operation)
    with pytest.raises(ValueError, match="cru_image_size"):
        edit_document(raw, [operation])


def test_preview_http_accepts_only_one_timing_and_returns_no_delivery_authority():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())
    edid_hex = expert.clean().raw.hex()
    operation = {"type": "program_timing", "params": _manual()}
    packet = {"edid_hex": edid_hex, "operation": operation}
    response = client.post(_PREVIEW, json=packet)
    assert response.status_code == 200 and set(response.get_json()) == {"timing"}
    assert response.get_json()["timing"]["pixel_clock_khz"] == 700000
    for bad in (
        dict(packet, origin="live"), dict(packet, operation={"type": "remove_extension", "params": {"index": 1}}),
        dict(packet, operation=dict(operation, collection=0)), dict(packet, operation=dict(operation, extension=True)),
        dict(packet, operation=dict(operation, params=dict(_manual(), width=False))),
        dict(packet, operation=dict(operation, params=dict(_manual(), cru_image_size=1))),
        dict(packet, operation=dict(operation, params=dict(_manual(), unknown=1))),
    ):
        assert client.post(_PREVIEW, json=bad).status_code == 400


def _paste(dialog):
    dialog.get_by_role("button", name="Paste with CRU metadata", exact=True).click()


def _calculate(page):
    page.get_by_role("button", name="Calculate timing", exact=True).click()
    output = page.get_by_role("region", name="Calculated timing", exact=True)
    output.wait_for()
    return output


_EMPTY_SLOT = bytes.fromhex("00 00 00 10") + bytes(14)
_NATIVE_INTERLACE = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 e0 87 10 00 00 9e")
_NATIVE_EMPTY = bytes.fromhex("64 19 00 40 41 00 26 30 18 88 36 00 00 c0 10 00 00 18")


def _starting_base(first=_EMPTY_SLOT):
    raw = bytearray(expert.clean().raw)
    raw[19:21] = bytes([2, 128])  # EDID 1.2 without a required preferred DTD.
    raw[24] = 0
    raw[54:126] = first + _EMPTY_SLOT * 3
    return checksum_block(raw)


@pytest.mark.parametrize("target", ["base", "cta", "vtb", "displayid"])
def test_cru_starting_timing_uses_the_native_table_and_rejects_other_fields(target):
    # 720 × 480 is a 59.940 Hz input even if the loaded timing runs at a different rate.
    first = bytes.fromhex("02 3a d0 18 21 e0 2d 10 58 2c 45 00 80 68 21 02 01 3e")
    raw = _starting_base(first)
    request = {"type": "cru_starting_timing", "params": {"target": target}}
    start = preview_timing(raw, request)
    assert start["pixel_clock_khz"] == 27000 and start["edit_refresh_hz"] == 59.94
    assert (start["h_front_porch"], start["frame_v_front_porch"]) == (16, 9)
    assert (start["h_border"], start["v_border"], start["stereo_mode"]) == (0, 0, 0)
    for invalid in (dict(request, extension=1), dict(request, params={}), dict(request, params={"target": "unknown"}),
                    dict(request, params={"target": target, "replace_index": 0})):
        with pytest.raises(ValueError, match="target timing list"):
            preview_timing(raw, invalid)


@pytest.mark.e2e
@pytest.mark.parametrize("source", ["empty", "current", "original"])
def test_cru_starting_timing_uses_current_then_original_then_empty_fallback(display_page, source):
    # Change the input clock and borders so the opening signal cannot be a straight copy.
    first = bytes.fromhex("05 1e 80 18 71 1c 16 20 58 2c 25 00 80 68 21 02 01 9c")
    raw = _starting_base(_EMPTY_SLOT if source == "empty" else first)
    page = expert.start(display_page, raw)
    if source == "original":
        page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Remove")
        expert.review(page, direct=True)
        expert.accept(page)
        assert expert.current(page) == _starting_base()
    before = expert.current(page)
    expert.control(page, "program_timing").first.click()
    d = expert.dialog(page)
    start = d.get_by_role("button", name="CRU starting timing", exact=True)
    assert d.locator("[data-field=width]").input_value() == ""
    start.click()
    d.locator("[data-field=h_front_porch]:visible").wait_for()
    assert d.locator("[data-field=width]").input_value() == ("1024" if source == "empty" else "1920")
    assert d.locator("[data-field=scan]").input_value() == ("p" if source == "empty" else "i")
    assert display_page.bodies(_PREVIEW)[-1]["edid_hex"] == raw.hex()
    expected = bytearray(before)
    pos = 72 if source == "current" else 54
    expected[pos:pos + 18] = _NATIVE_EMPTY if source == "empty" else _NATIVE_INTERLACE
    summary = expert.review(page)
    assert "CRU starting timing" in summary and hashlib.sha256(checksum_block(expected)).hexdigest() in summary
    assert expert.current(page) == before
    d.get_by_role("button", name="Back", exact=True).click()
    d.get_by_role("button", name="Reset", exact=True).click()
    assert d.locator("[data-field=width]").input_value() == ""
    expert.dismiss(page)
    assert expert.current(page) == before and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_cru_starting_timing_ignores_a_late_answer_after_an_edit(display_page):
    raw = _starting_base()
    page = expert.start(display_page, raw)
    expert.control(page, "program_timing").first.click()
    d = expert.dialog(page)
    display_page.delay.add(_PREVIEW)
    with page.expect_request("**/api/timing-preview"):
        d.get_by_role("button", name="CRU starting timing", exact=True).click()
    expert.set_field(page, "width", 1600)
    display_page.release()
    d.locator(".ew-error:visible", has_text="changed").wait_for()
    assert d.locator("[data-field=width]").input_value() == "1600"
    assert expert.current(page) == raw and not display_page.bodies("/api/modify")


def test_composite_preview_requires_an_explicit_cru_edit():
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD[:-1] + b"\x14"
    original = checksum_block(base)
    params = dict(_manual(1920, 148500), replace_index=0)
    params["manual"]["h_sync_positive"] = False
    operation = {"type": "program_timing", "params": params}
    with pytest.raises(ValueError, match="composite sync"):
        preview_timing(original, operation)
    with pytest.raises(ValueError, match="composite sync"):
        program_timing(parse_edid(original), **params)
    with pytest.raises(ValueError, match="composite sync"):
        edit_document(original, [operation])
    params["cru_image_size"] = True
    signal = preview_timing(original, operation)
    assert signal["sync_type"] == 3 and not signal["h_sync_positive"] and signal["v_sync_positive"]
    assert edit_document(original, [operation]).raw[71] == 0x1C
    assert original[71] == 0x14


@pytest.mark.parametrize("flags", [0x00, 0x06, 0x0A, 0x14])
def test_composite_exact_replacement_uses_original_bits_unless_overridden(flags):
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD[:-1] + bytes([flags])
    raw = checksum_block(base)
    params = dict(width=1920, height=1080, refresh_hz=60, method="exact", replace_index=0, cru_image_size=True)
    operation = {"type": "program_timing", "params": params}
    signal = preview_timing(raw, operation)
    assert (signal["h_sync_positive"], signal["v_sync_positive"]) == (bool(flags & 2), bool(flags & 4))
    assert edit_document(raw, [operation]).raw[71] == (0x18 | (flags & 6))
    override = (not bool(flags & 2), not bool(flags & 4))
    assert program_timing(parse_edid(raw), **params, polarity=override).raw[71] == (0x18 | (~flags & 6))


@pytest.mark.e2e
def test_composite_review_requires_the_same_explicit_conversion_as_calculation(display_page):
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD[:-1] + b"\x14"
    original = checksum_block(base)
    page = expert.start(display_page, original)
    row = page.locator('#organizer .ew-row[data-timing-index="0"]')
    row.get_by_role("button", name="Edit", exact=True).click()
    d = expert.dialog(page)
    assert "composite-sync" in d.locator("#ew-title").inner_text()
    expert.set_field(page, "v_sync_positive", "true")
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="separate sync").wait_for()
    assert d.locator(".ew-review").is_hidden()
    expert.dismiss(page)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(
        label="Convert to separate sync (CRU rules)",
    )
    expert.set_field(page, "v_sync_positive", "+")
    summary = expert.review(page)
    assert "CRU conversion replaces composite sync with digital separate sync." in summary
    expert.dismiss(page)
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_guided_composite_conversion_is_specific_to_the_chosen_slot(display_page):
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD[:-1] + b"\x14"
    base[72:90] = _DTD
    original = checksum_block(base)
    page = expert.start(display_page, original)
    guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("0")
    action = page.locator("#wiz-timing-action")
    action.select_option("replace-0")
    convert = page.locator("#wiz-convert-sync")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("exact")
    page.locator("#wiz-next").click()
    page.locator("#wiz-error:visible", has_text="composite sync").wait_for()
    assert not display_page.bodies("/api/modify")
    convert.check()
    action.select_option("replace-1")
    assert convert.is_hidden() and page.locator("#wiz-image-width").is_visible()
    page.locator("#wiz-image-width").fill("333")
    action.select_option("replace-0")
    assert not convert.is_checked() and page.locator("#wiz-image-width").is_hidden()
    convert.check()
    assert "−H · +V" in _calculate(page).inner_text()
    step, = guided._review(display_page)
    params = step["params"]
    assert params["cru_image_size"] and "h_image_size_mm" not in params
    summary = page.locator(".wiz-summary").inner_text()
    assert "digital separate sync" in summary and "480 × 270 mm" in summary and "−H · +V" in summary
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("source", "receiver", "edit"), [
    (0x00, 0x1E, False), (0x06, 0x1E, False), (0x0A, 0x1E, False), (0x14, 0x1E, False),
    (0x14, 0x1E, True), (0x1E, 0x14, False),
])
def test_explicit_cru_composite_copy_maps_raw_bits_and_reviews_conversion(display_page, source, receiver, edit):
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD[:-1] + bytes([source])
    base[72:90] = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 40 b4 10 01 00") + bytes([receiver])
    original = checksum_block(base)
    page = expert.start(display_page, original)
    rows = page.locator('#organizer select[aria-label="More…"]')

    def row_edit(index):
        return page.locator(f'#organizer .ew-row[data-timing-index="{index}"]').get_by_role(
            "button", name="Edit", exact=True,
        )

    d = expert.dialog(page)
    copy = d.get_by_role("button", name="Copy timing", exact=True)
    converted = bytearray(_DTD[:12] + bytes.fromhex("e0 0e 11 00 00") + bytes([0x18 | (source & 6)]))
    notice = "CRU conversion replaces composite sync with digital separate sync."
    if edit:
        row_edit(0).click()
        assert "composite-sync" in d.locator("#ew-title").inner_text() and not copy.count()
        expert.dismiss(page)
        rows.first.select_option(label="Convert to separate sync (CRU rules)")
        d.get_by_label("Calculate from").select_option("pixel_clock_khz")
        expert.set_field(page, "pixel_clock_khz", 148510)
        converted[0] += 1
        copy.click()
        d.get_by_role("status").filter(has_text="148.510 MHz").wait_for()
        summary = expert.review(page)
        source_edit = checksum_block(base[:54] + converted + base[72:])
        assert notice in summary and hashlib.sha256(source_edit).hexdigest() in summary
        expert.dismiss(page)
    else:
        rows.first.select_option(label="Copy")
    if receiver == 0x14:
        row_edit(1).click()
        assert "composite-sync" in d.locator("#ew-title").inner_text() and not copy.count()
        assert not d.get_by_role("button", name="Paste timing", exact=True).count()
        expert.dismiss(page)
        rows.nth(1).select_option(label="Convert to separate sync (CRU rules)")
        assert d.get_by_role("button", name="Paste timing", exact=True).is_disabled()
        _paste(d)
        assert copy.is_enabled()
        d.get_by_role("button", name="Reset", exact=True).click()
        assert copy.is_enabled()
    else:
        row_edit(1).click()
    _paste(d)
    for axis, mask in (("h", 2), ("v", 4)):
        assert d.locator(f"[data-field={axis}_sync_positive]").input_value() == ("+" if source & mask else "-")
    summary = expert.review(page)
    expected = checksum_block(base[:72] + converted + base[90:])
    if not edit:
        assert notice in summary
    assert hashlib.sha256(expected).hexdigest() in summary and expert.current(page) == original
    expert.dismiss(page)
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_dialog_copies_oversize_signal_and_ignores_late_preview(display_page):
    raw = bytearray(expert._displayid_bytes(_record(0x22, _timing(148500))))
    raw[54:72] = _DTD
    original = checksum_block(raw[:128]) + raw[128:]
    page = expert.start(display_page, original)
    edits = expert.control(page, "program_timing").filter(has_text="Edit")
    edits.first.click()
    d = expert.dialog(page)
    # Change the source *after* exceeding the descriptor width. The conversion
    # and copy both need the signal, neither needs an encodable base slot.
    expert.set_field(page, "width", 4096)
    d.get_by_label("Calculate from").select_option("pixel_clock_khz")
    d.locator("[data-field=pixel_clock_khz]:visible").wait_for()
    assert d.locator("[data-field=pixel_clock_khz]").input_value() == "295380"
    expert.set_field(page, "pixel_clock_khz", 700000)
    signal = _calculate(page)
    assert "4096 × 1080p" in signal.inner_text() and "700.000 MHz" in signal.inner_text()
    assert d.get_by_role("button", name="Paste timing", exact=True).is_disabled()
    assert not display_page.bodies("/api/modify")
    copy = d.get_by_role("button", name="Copy timing", exact=True)
    copy.click()
    d.get_by_role("status").filter(has_text="700.000 MHz").wait_for()
    assert not display_page.bodies("/api/modify")
    display_page.delay.add(_PREVIEW)
    expert.set_field(page, "width", 4120)
    with page.expect_request("**/api/timing-preview"):
        copy.click()
    expert.set_field(page, "width", 4130)
    display_page.release()
    d.locator(".ew-error:visible", has_text="changed").wait_for()
    expert.dismiss(page)
    page.get_by_label("Resolution block", exact=True).select_option("1")
    edits.first.click()
    d.get_by_label("Link axis constraints").check()
    expert.set_field(page, "v_constraint", "total")
    _paste(d)
    assert d.get_by_label("Link axis constraints").is_checked()
    assert d.locator("[data-field=h_total]").input_value() == "4376"
    assert d.locator("[data-field=v_total]").input_value() == "1125"
    assert not display_page.bodies("/api/modify")
    expected = program_timing(parse_edid(original), **dict(
        _manual(), target="displayid", replace_index=0, preferred=False, aspect_code=0,
    )).raw
    review = expert.review(page)
    assert "Preferred off" in review and "Picture aspect 1:1" in review
    assert hashlib.sha256(expected).hexdigest() in review and expert.current(page) == original
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("action", ["cancel", "recalculate", "accept"])
def test_cancelled_or_superseded_timing_cannot_overwrite_a_document(display_page, action):
    page, d, original = _open_cta_timing(display_page)
    expert.set_field(page, "width", 1940)
    if action == "accept":
        expert.review(page)
    else:
        display_page.delay.add(_PREVIEW)
        with page.expect_request("**/api/timing-preview"):
            d.get_by_label("Calculate from").select_option("pixel_clock_khz")
    if action == "cancel":
        d.get_by_role("button", name="Cancel", exact=True).click()
        page.locator(".ew-dialog").wait_for(state="detached")
        expert.control(page, "program_timing").last.click()
        with page.expect_response("**/api/timing-preview"):
            display_page.release()
        assert d.locator("[data-field=width]").input_value() == "1920"
        assert d.get_by_label("Calculate from").input_value() == "refresh_hz"
        assert expert.current(page) == original
    else:
        # An independently reviewed browser edit changes the workspace revision.
        page.evaluate("""async () => {
            const ws = EDIDWIZ.workspace;
            const next = await ws.prepare([{type:"program_timing", extension:1, params:{
                target:"cta", replace_index:0, method:"automatic-hdtv", width:1280, height:720, refresh_hz:60,
            }}]);
            await ws.commit(next);
        }""")
        changed = expert.current(page)
        assert changed != original
        if action == "accept":
            d.locator("footer button.ew-primary:visible").click()
        else:
            display_page.release()
        d.locator(".ew-error:visible", has_text="changed").wait_for()
        assert expert.current(page) == changed
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_guided_calculation_uses_pending_fields_without_applying_them(display_page):
    original = browser_workspace.display_with_cta_timing()
    page = expert.start(display_page, original)
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    page.locator('#organizer [data-prop="features"]').get_by_role("button", name="Edit", exact=True).click()
    d = expert.dialog(page)
    expert.set_field(page, "gamma", "2.30")
    assert expert.current(page) == original
    assert not page.evaluate("EDIDWIZ.workspace.hasPending()")
    d.get_by_role("button", name="Cancel", exact=True).click()
    page.locator(".ew-dialog").wait_for(state="detached")
    guided._launch(display_page, "custom-resolution")
    _open_timing_list(page).select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("automatic-pc")
    page.locator("#wiz-method").select_option("manual")
    page.locator("#wiz-h-size:visible").wait_for()
    assert display_page.bodies(_PREVIEW)[-1]["edid_hex"] == original.hex()
    page.locator("#wiz-cancel").click()
    assert expert.current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("source", "destination", "source_stereo"), [(2, 3, 1), (3, 2, 1), (3, 2, 0)])
def test_cru_paste_retains_receiver_stereo_unless_mono_and_separates_bit_seven(
    display_page, source, destination, source_stereo,
):
    def section(block, khz, stereo, aspect, flag):
        timing = bytearray(_timing(khz // 10 if block == 2 else khz))
        timing[3] = (flag << 7) | (stereo << 5) | aspect
        if block == 2:
            return _section(_record(3, timing), _record(0x10, b"\x02\x00\x00"), version=0x12, product=0)
        return _section(_record(0x22, timing, flags=2), _record(0x27, b"\x02\x00\x00"))

    prefix = add_extension(add_extension(expert.clean(), "displayid-1"), "displayid-2").raw[:256]
    blocks = {
        source: section(source, 148510 if source == 2 else 148501, source_stereo, 2, 0),
        destination: section(destination, 148500, 2, 1, 1),
    }
    original = prefix + blocks[2] + blocks[3]
    blocks[destination] = section(destination, 148510, 2 if source_stereo else 0, 0, 1)
    expected = prefix + blocks[2] + blocks[3]
    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    selector.select_option(str(source))
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option(str(destination))
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    _paste(expert.dialog(page))
    review = expert.review(page)
    assert ("4:2:0 on" if destination == 3 else "Preferred on") in review
    assert "Picture aspect 1:1" in review and hashlib.sha256(expected).hexdigest() in review
    assert expert.current(page) == original and not display_page.bodies("/api/write")


def _bordered_copy_source(extension="cta"):
    raw = bytearray(_border_display())
    raw[69:71] = bytes([32, 19])
    return add_extension(parse_edid(checksum_block(raw)), extension).raw


@pytest.mark.e2e
def test_paste_here_reviews_the_borders_retained_by_the_destination(display_page):
    doc = parse_edid(_bordered_copy_source())
    original = program_timing(doc, 1920, 1080, 60, method="cvt-rb2", target="cta").raw
    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    rows = page.locator('#organizer select[aria-label="More…"]')
    selector.select_option("1")
    rows.first.select_option(label="Copy")
    selector.select_option("0")
    rows.first.select_option(label="Paste here")
    summary = expert.review(page)
    assert "Copied clock" not in summary
    assert "Copied totals 2000 × 1111 at 60 Hz · Encoded totals 2064 × 1149 at 56.21673 Hz" in summary
    params = display_page.bodies("/api/modify")[-1]["modifications"][0]["params"]
    assert params["replace_index"] == 0 and not params.keys() & {"h_border", "v_border"}
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_manual_list_paste_reviews_the_borders_lost_on_displayid(display_page):
    original = _bordered_copy_source("displayid-2")
    page = expert.start(display_page, original)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    page.get_by_label("Resolution block", exact=True).select_option("1")
    page.get_by_role("button", name="Paste", exact=True).click()
    assert expert.dialog(page).locator("#ew-title").inner_text() == "Paste as a manual resolution"
    summary = expert.review(page)
    assert "Copied clock" not in summary
    assert "Copied totals 2264 × 1163 at 56.39886 Hz · Encoded totals 2200 × 1125 at 60 Hz" in summary
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_copy_bordered_base_timing_to_cta_explains_why_the_rate_would_change(display_page):
    original = _bordered_copy_source()
    page = expert.start(display_page, original)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    page.get_by_label("Resolution block", exact=True).select_option("1")
    page.get_by_role("button", name="Paste", exact=True).click()
    dialog = expert.dialog(page)
    dialog.locator(".ew-error:visible", has_text="totals and refresh rate would change").wait_for()
    assert dialog.locator(".ew-review").is_hidden()
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("extension", "from_base"), [
    ("cta", True), ("vtb", True), ("displayid-2", True), ("cta", False),
])
def test_dialog_paste_checks_border_convention_before_replacing_inputs(display_page, extension, from_base):
    base = bytearray(_border_display())
    if not from_base:
        base[72:90] = b"\0\0\0\x10" + bytes(14)
    doc = add_extension(parse_edid(checksum_block(base)), extension)
    source = dict(target="base", replace_index=0, h_border=3) if from_base else dict(target="cta", v_border=2)
    original = program_timing(doc, 1920, 1080, 60, method="gtf", **source).raw
    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    selector.select_option("0" if from_base else "1")
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option("1" if from_base else "0")
    expert.control(page, "program_timing").filter(has_text="+ Add").first.click()
    expert.set_field(page, "width", 1280)
    dialog = expert.dialog(page)
    dialog.get_by_role("button", name="Paste timing", exact=True).click()
    dialog.locator(".ew-error:visible", has_text="change the totals and refresh rate").wait_for()
    assert dialog.locator("[data-field=width]").input_value() == "1280"
    _paste(dialog)
    assert dialog.locator(".ew-error").is_hidden()
    assert dialog.locator("[data-field=width]").input_value() == "1920"
    assert "1920 × 1080p" in _calculate(page).inner_text()
    assert expert.current(page) == original and not display_page.bodies("/api/modify")


@pytest.mark.e2e
@pytest.mark.parametrize(("paste", "target"), [("Paste timing", "0"), ("Paste with CRU metadata", "1")])
def test_pasted_borders_do_not_override_a_new_direct_formula(display_page, paste, target):
    raw = bytearray(_bordered_copy_source())
    if target == "0":
        raw[72:90] = b"\0\0\0\x10" + bytes(14)
    original = checksum_block(raw[:128]) + bytes(raw[128:])
    page = expert.start(display_page, original)
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    page.get_by_label("Resolution block", exact=True).select_option(target)
    expert.control(page, "program_timing").filter(has_text="+ Add").first.click()
    dialog = expert.dialog(page)
    dialog.get_by_role("button", name=paste, exact=True).click()
    _calculate(page)
    params = display_page.bodies(_PREVIEW)[-1]["operation"]["params"]
    assert (params["h_border"], params["v_border"]) == (32, 19)
    for method in ("cvt", "gtf", "cvt-rb", "cvt-rb2"):
        expert.set_field(page, "method", method)
        expert.set_field(page, "refresh_hz", 60)
        output = _calculate(page).inner_text()
        params = display_page.bodies(_PREVIEW)[-1]["operation"]["params"]
        assert params["method"] == method
        assert not params.keys() & {"h_border", "v_border", "margins"}
        assert "Wire totals" not in output
    assert "2000 × 1111 total" in output and "60.000 Hz" in output
    expert.set_field(page, "method", "manual" if target == "0" else "manual-vtotal")
    dialog.locator("[data-field=h_front_porch]:visible").wait_for()
    assert _calculate(page).inner_text() == output
    params = display_page.bodies(_PREVIEW)[-1]["operation"]["params"]
    assert params["h_border"] == params["v_border"] == 0
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "guided"])
def test_direct_interlaced_rb2_explains_compatibility_in_preview_and_review(display_page, wizard):
    original = _border_display()
    page = expert.start(display_page, original)
    if wizard:
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("0")
        page.locator("#wiz-timing-action").select_option("replace-0")
        page.locator(".wiz-chip").first.click()
        method = page.locator("#wiz-method")
        scan = page.locator("#wiz-interlaced")
    else:
        expert.control(page, "program_timing").filter(has_text="Edit").first.click()
        method = expert.dialog(page).locator("[data-field=method]")
        scan = expert.dialog(page).locator("[data-field=scan]")
        method.select_option("cvt-rb2")
        expert.set_field(page, "refresh_hz", 60)
    rb2 = method.locator('option[value="cvt-rb2"]')
    assert rb2.text_content() == ("VESA CVT-RB2 — modern LCD/OLED default" if wizard else "VESA CVT-RB2")
    if wizard:
        scan.check()
    else:
        scan.select_option("i")
    assert "compatibility only" in rb2.text_content()
    notice = "CVT 2.0 and 2.1 require progressive scan for RB2."
    output = _calculate(page).inner_text()
    assert notice in output and "66780 kHz pixel clock" in output
    method.select_option("cvt-rb2-standard")
    assert notice not in _calculate(page).inner_text()
    method.select_option("cvt-rb2")
    if wizard:
        guided._review(display_page)
    else:
        expert.review(page)
    assert notice in page.locator(".ew-signal:visible").inner_text()
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_cru_paste_reviews_the_image_size_after_changing_calculation(display_page):
    raw = bytearray(browser_workspace.display_with_cta_timing())
    raw[54:72] = _DTD
    original = checksum_block(raw[:128]) + raw[128:]
    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    selector.select_option("1")
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option("0")
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    _paste(expert.dialog(page))
    expert.set_field(page, "method", "cvt")
    expert.set_field(page, "width", 1366)
    expert.set_field(page, "height", 768)
    expert.set_field(page, "refresh_hz", 60)
    result = expert.review(page)
    expected = program_timing(
        parse_edid(original), 1366, 768, 60, method="cvt", replace_index=0,
        h_image_size_mm=340, v_image_size_mm=192,
    )
    assert "Image size 340 × 192 mm" in result and hashlib.sha256(expected.raw).hexdigest() in result
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("front", "sync", "blank"), [(5, 10, 45), (1, 10, 45), (5, 9, 45), (5, 10, 44)])
def test_cru_interlace_paste_checks_parity_before_replacing_the_form(display_page, front, sync, blank):
    base = bytearray(expert.clean().raw)
    base[54:72] = _DTD
    base[126] = 1
    section = expert._interlaced_section(0x22, front, sync, blank)
    original = checksum_block(base) + section
    page = expert.start(display_page, original)
    selector = page.get_by_label("Resolution block", exact=True)
    selector.select_option("1")
    page.locator('#organizer select[aria-label="More…"]').first.select_option(label="Copy")
    selector.select_option("0")
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    d = expert.dialog(page)
    _paste(d)
    if (front, sync, blank) == (5, 10, 45):
        assert d.locator("[data-field=v_front_porch]").input_value() == "4"
        # CRU writes 1920 / 4 by 540 / 4 mm, using the encoded field height.
        base[54:72] = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 e0 87 10 00 00 9e")
        review = expert.review(page)
        assert "Image size 480 × 135 mm" in review
        assert hashlib.sha256(checksum_block(base) + section).hexdigest() in review
    else:
        d.locator(".ew-error:visible").wait_for()
        assert d.locator("[data-field=scan]").input_value() == "p"
        assert not display_page.bodies("/api/modify")
    assert expert.current(page) == original and not display_page.bodies("/api/write")


def _manual_calculator(display_page, original, wizard):
    if wizard:
        page = expert.start(display_page, original)
        guided._launch(display_page, "custom-resolution")
        _open_timing_list(page).select_option("1")
        page.locator("#wiz-timing-action").select_option("replace-0")
        page.locator(".wiz-chip").first.click()
        page.locator("#wiz-method").select_option("automatic-pc")
        page.locator("#wiz-method").select_option("manual")
        page.locator("#wiz-h-size:visible").wait_for()
    else:
        page, _, _ = _open_cta_timing(display_page, original)

    def field(key, control):
        return page.locator("#wiz-" + control) if wizard else expert.dialog(page).locator(f"[data-field={key}]")

    return page, field


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_interlaced_field_lines_round_trip_and_review_in_frame_units(display_page, wizard):
    original = browser_workspace.display_with_cta_timing()
    page, field = _manual_calculator(display_page, original, wizard)
    toggle = field("field_lines", "field-lines")
    scan = field("scan", "interlaced")
    height = field("height", "height")
    front = field("v_front_porch", "v-front")
    sync = field("v_sync_width", "v-sync")
    unit = field("v_constraint", "v-shape")
    method = field("method", "method")

    def change_scan(mode):
        if wizard:
            scan.click()
            page.locator('#wiz-content[aria-busy="false"]').wait_for()
        else:
            scan.select_option(mode)
            expert.dialog(page).locator("[data-field=scan]:enabled").wait_for()
        assert toggle.is_visible() == (mode == "i")

    def geometry():
        amount = field("v_" + unit.input_value(), "v-size")
        return tuple(int(control.input_value()) for control in (height, front, sync, amount))

    assert toggle.is_hidden()
    change_scan("i")
    assert not toggle.is_checked() and geometry() == (1080, 4, 10, 31)
    toggle.check()
    assert geometry() == (540, 2, 5, 15)
    unit.select_option("blanking")
    assert geometry() == (540, 2, 5, 22)
    toggle.uncheck()
    assert geometry() == (1080, 4, 10, 45)
    unit.select_option("total")
    toggle.check()
    assert geometry() == (540, 2, 5, 562)
    # Scan history must retain frame geometry even when captured in field units.
    change_scan("p")
    assert geometry() == (1080, 4, 5, 1125)
    change_scan("i")
    assert geometry() == (1080, 4, 10, 1125)
    toggle.check()
    method.select_option("manual-vtotal")
    field("adjust_pixel_clock", "clock-mode").wait_for()
    assert toggle.is_checked() and height.input_value() == "540"
    toggle.uncheck()
    assert height.input_value() == "1080" and sync.input_value() == "10"
    toggle.check()
    front.fill("3")
    method.select_option("manual")
    field("v_total", "v-size").wait_for()
    assert toggle.is_checked() and geometry() == (540, 3, 5, 562)
    request = display_page.bodies(_PREVIEW)[-1]["operation"]["params"]
    assert request["method"] == "manual-vtotal" and request["height"] == 1080
    assert request["manual"]["v_front_porch"] == 6 and "v_total" not in request["manual"]
    signal = _calculate(page)
    details = signal.inner_text()
    assert "60.000 Hz field rate" in details and "30.000 Hz frame rate" in details
    assert "33.750 kHz horizontal" in details and "74250 kHz pixel clock" in details
    rows = signal.locator("tbody tr").evaluate_all("rows => rows.map(row => [...row.cells].map(c => c.textContent))")
    assert rows == [
        ["Active", "1920", "1080", "540"], ["Front porch", "88", "6", "3"], ["Sync width", "44", "10", "5"],
        ["Back porch", "148", "29", "14"], ["Blanking", "280", "45", "22"], ["Total", "2200", "1125", "562"],
    ]
    calculated = signal.locator(".ew-signal").text_content()
    if wizard:
        assert not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    else:
        assert not display_page.bodies("/api/modify")
    if wizard:
        steps = guided._review(display_page)
        summary = page.locator("#wiz-review").inner_text()
    else:
        summary = expert.review(page)
        steps = display_page.bodies("/api/modify")[-1]["modifications"]
    assert "1920 × 1080i" in summary
    assert page.locator(".ew-signal:visible").text_content() == calculated
    p = steps[0]["params"]
    assert p["height"] == 1080 and p["interlaced"] and "field_lines" not in p
    assert p["manual"]["v_total"] == 1125 and p["manual"]["pixel_clock_khz"] == 74250
    assert p["manual"]["v_front_porch"] == 6 and p["manual"]["v_sync_width"] == 10
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_calculated_signal_is_read_only_and_cannot_reappear_after_an_edit(display_page, wizard):
    original = browser_workspace.display_with_cta_timing()
    page, field = _manual_calculator(display_page, original, wizard)
    output = _calculate(page)
    assert "1920 × 1080p" in output.inner_text() and "67.500 kHz horizontal" in output.inner_text()
    assert "Lines per field" not in output.inner_text()
    width = field("width", "width")
    width.fill("1960")
    assert output.is_hidden()
    display_page.delay.add(_PREVIEW)
    with page.expect_request("**/api/timing-preview"):
        page.get_by_role("button", name="Calculate timing", exact=True).click()
    if wizard:
        # Simulate a form edit delivered while the wizard is temporarily inert.
        width.evaluate("el => {el.value = '1968'; el.dispatchEvent(new Event('input', {bubbles:true}));}")
    else:
        width.fill("1968")
    display_page.release()
    page.locator("#wiz-error:visible" if wizard else ".ew-error:visible", has_text="changed").wait_for()
    assert output.is_hidden() and width.input_value() == "1968"
    assert expert.current(page) == original
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits()") if wizard else not display_page.bodies("/api/modify")
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_field_line_toggle_is_atomic_and_rejects_rounding(display_page, wizard):
    original = browser_workspace.display_with_cta_timing()
    page, field = _manual_calculator(display_page, original, wizard)
    if wizard:
        page.locator("#wiz-interlaced").click()
    else:
        expert.set_field(page, "scan", "i")
    toggle = field("field_lines", "field-lines")
    toggle.wait_for()
    controls = [
        field("height", "height"), field("v_front_porch", "v-front"),
        field("v_sync_width", "v-sync"), field("v_back_porch", "v-size"),
    ]
    for control, bad in zip(controls, ("1081", "5", "11", "30"), strict=True):
        correct = control.input_value()
        control.fill(bad)
        before = [el.input_value() for el in controls]
        toggle.click()
        assert not toggle.is_checked() and [el.input_value() for el in controls] == before
        control.fill(correct)
    controls[3].fill("1")
    toggle.check()
    assert controls[3].input_value() == "0"
    controls[1].fill("1.5")
    toggle.click()
    assert toggle.is_checked() and controls[0].input_value() == "540"
    controls[1].fill("")
    toggle.uncheck()
    assert [el.input_value() for el in controls] == ["1080", "", "10", "1"]
    assert expert.current(page) == original
    assert not page.evaluate("EDIDWIZ.workspace.hasEdits()") if wizard else not display_page.bodies("/api/modify")


@pytest.mark.e2e
def test_interlaced_field_copy_paste_and_reset_keep_units_and_exact_clock(display_page):
    original = _starting_base(_NATIVE_INTERLACE)
    page = expert.start(display_page, original)
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    d = expert.dialog(page)
    d.get_by_label("Calculate from").select_option("pixel_clock_khz")
    d.get_by_label("Lines per field", exact=True).check()
    expert.set_field(page, "v_constraint", "total")
    expert.set_field(page, "height", 544)
    expert.set_field(page, "v_front_porch", 3)
    d.get_by_role("button", name="Copy timing", exact=True).click()
    d.get_by_role("status").filter(has_text="74.250 MHz").wait_for()
    d.get_by_role("button", name="Reset", exact=True).click()
    assert d.get_by_label("Lines per field", exact=True).is_checked()
    assert d.locator("[data-field=height]").input_value() == "540"
    _paste(d)
    assert d.get_by_label("Lines per field", exact=True).is_checked()
    assert d.locator("[data-field=height]").input_value() == "544"
    assert d.locator("[data-field=v_front_porch]").input_value() == "3"
    assert d.locator("[data-field=v_total]").input_value() == "562"
    expected = bytearray(original)
    expected[59:61] = bytes((32, 18))  # 544 active lines and 18 blanking lines per field.
    expected[64], expected[67] = 0x35, 136
    summary = expert.review(page)
    assert "1920 × 1088i" in summary and hashlib.sha256(checksum_block(expected)).hexdigest() in summary
    assert expert.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_guided_field_units_leave_full_frame_values_for_displayid_and_presets(display_page):
    original = expert._displayid_bytes(_record(0x22, _timing(148500)))
    page = expert.start(display_page, original)
    guided._launch(display_page, "custom-resolution")
    destination = _open_timing_list(page)
    destination.select_option("0")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("automatic-hdtv")
    page.locator("#wiz-method").select_option("manual")
    page.locator("#wiz-v-size:visible").wait_for()
    page.locator("#wiz-interlaced").click()
    toggle = page.locator("#wiz-field-lines")
    toggle.check()
    assert page.locator("#wiz-height").input_value() == "540"
    destination.select_option("1")
    assert toggle.is_hidden() and not toggle.is_checked()
    assert page.locator("#wiz-height").input_value() == "1080"
    assert page.locator("#wiz-v-size").input_value() == "31"
    destination.select_option("0")
    toggle.check()
    page.locator(".wiz-chip", has_text="2560×1440 · 144 Hz").click()
    assert toggle.is_hidden() and not toggle.is_checked()
    assert page.locator("#wiz-height").input_value() == "1440"
    assert page.locator("#wiz-v-size").input_value() == "31"
    assert expert.current(page) == original and not display_page.bodies("/api/modify")


@pytest.mark.e2e
@pytest.mark.parametrize("wizard", [False, True], ids=["expert", "wizard"])
def test_linked_axis_units_convert_both_or_neither_and_survive_qft(display_page, wizard):
    original = browser_workspace.display_with_cta_timing()
    page, field = _manual_calculator(display_page, original, wizard)

    def amounts(unit, horizontal, vertical):
        for axis, value in (("h", horizontal), ("v", vertical)):
            assert field(axis + "_constraint", axis + "-shape").input_value() == unit
            assert field(axis + "_" + unit, axis + "-size").input_value() == str(value)

    method = field("method", "method")
    h = field("h_constraint", "h-shape")
    v = field("v_constraint", "v-shape")
    linked = field("link_constraints", "link-constraints")
    linked.check()
    v.select_option("total")
    amounts("total", 2200, 1125)
    h.select_option("blanking")
    amounts("blanking", 280, 45)
    field("v_front_porch", "v-front").fill("")
    h.select_option("back_porch")
    amounts("blanking", 280, 45)
    field("v_front_porch", "v-front").fill("4")
    h.select_option("back_porch")
    amounts("back_porch", 148, 36)
    method.select_option("manual-vtotal")
    field("adjust_pixel_clock", "clock-mode").wait_for()
    h.select_option("total")
    method.select_option("manual")
    field("v_total", "v-size").wait_for()
    amounts("total", 2200, 1125)
    linked.uncheck()
    v.select_option("blanking")
    assert h.input_value() == "total"
    linked.check()
    amounts("total", 2200, 1125)
    assert expert.current(page) == original and not display_page.bodies("/api/write")
