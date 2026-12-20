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
    dialog.get_by_role("button", name="Paste as CRU 1.5.3", exact=True).click()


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
    expert.control(page, "program_timing").filter(has_text="Edit").first.click()
    expert.set_field(page, "v_sync_positive", "+")
    d = expert.dialog(page)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error:visible", has_text="composite sync").wait_for()
    assert d.locator(".ew-review").is_hidden()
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
    page.locator("#wiz-timing-list").select_option("0")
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
    edits = expert.control(page, "program_timing").filter(has_text="Edit")
    d = expert.dialog(page)
    copy = d.get_by_role("button", name="Copy timing", exact=True)
    converted = bytearray(_DTD[:12] + bytes.fromhex("e0 0e 11 00 00") + bytes([0x18 | (source & 6)]))
    notice = "CRU conversion replaces composite sync with digital separate sync."
    if edit:
        edits.first.click()
        assert copy.is_disabled()
        expert.dismiss(page)
        rows.first.select_option(label="Edit as CRU 1.5.3")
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
    edits.nth(1).click()
    if receiver == 0x14:
        assert d.get_by_role("button", name="Paste timing", exact=True).is_disabled()
        _paste(d)
        assert copy.is_enabled()
        d.get_by_role("button", name="Reset", exact=True).click()
        assert copy.is_disabled()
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
    expert.view(page, "fields")
    page.locator("#mod-gamma").fill("2.30")
    pending = page.evaluate("async () => (await EDIDWIZ.workspace.prepare()).data.edid_hex")
    assert pending != original.hex()
    assert page.evaluate("document.activeElement.id") == "mod-gamma"
    guided._launch(display_page, "custom-resolution")
    page.locator("#wiz-timing-list").select_option("1")
    page.locator("#wiz-timing-action").select_option("replace-0")
    page.locator(".wiz-chip").first.click()
    page.locator("#wiz-method").select_option("automatic-pc")
    page.locator("#wiz-method").select_option("manual")
    page.locator("#wiz-h-size:visible").wait_for()
    assert display_page.bodies(_PREVIEW)[-1]["edid_hex"] == pending
    page.locator("#wiz-cancel").click()
    assert expert.current(page) == original and page.evaluate("EDIDWIZ.workspace.hasPending()")
    assert page.evaluate("document.activeElement.id") == "mod-gamma"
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
        page.locator("#wiz-timing-list").select_option("1")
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
    assert expert.current(page) == original and not display_page.bodies("/api/modify")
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
    assert expert.current(page) == original and not display_page.bodies("/api/modify")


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
    destination = page.locator("#wiz-timing-list")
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
    page.locator(".wiz-chip").nth(1).click()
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
