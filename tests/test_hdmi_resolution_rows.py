"""The HDMI row controls edit one reviewed HDMI VSDB without changing neighboring fields."""

import pytest

from edid_wizard.editor import edit_document, editor_catalog
from tests import browser_workspace
from tests.test_cru_interchange_parity import _cta, _edid, _nested
from tests.test_organizer_browser import accept, current, dialog, review, set_field, start, view

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def test_hdmi_resolution_catalog_uses_cta_aliases():
    catalog = editor_catalog()
    assert catalog["hdmi_vics"] == {"1": 95, "2": 94, "3": 93, "4": 98}
    modes = [catalog["cta_modes"][str(vic)] for vic in catalog["hdmi_vics"].values()]
    assert [(mode["width"], mode["height"], mode["refresh_hz"]) for mode in modes] == [
        (3840, 2160, 30), (3840, 2160, 25), (3840, 2160, 24), (4096, 2160, 24),
    ]


def _panel(*codes, embedded=False, aliases=(95, 94, 93, 98), latencies="01 02 03 04"):
    # Preserve CEC address, clock, both latency pairs and image size across every list edit.
    prefix = bytes.fromhex(f"03 0c 00 10 00 00 44 e0 {latencies} 10")
    payload = prefix + bytes([len(codes) << 5, *codes])
    rows = (bytes([0x40 | len(aliases), *aliases, 0x60 | len(payload)]) + payload).hex()
    return _edid(_nested(rows, use=0) if embedded else _cta(rows))


def _set_vics(source, vics, *, index=1, embedded=False, **options):
    step = {"type": "set_hdmi_vics", "extension": 1, "params": {"record_index": index, "vics": vics, **options}}
    if embedded:
        step["collection"] = 0
    return edit_document(source, [step]).raw


@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_add_missing_tv_is_explicit_and_only_adds_assigned_modes_once(embedded):
    source = _panel(1, aliases=(95,), embedded=embedded)
    codes = [4, 1, 2, 4, 0, 3]
    flags = {"embedded": embedded, "allow_unassigned": True, "allow_repeats": True}
    with pytest.raises(ValueError, match="matching CTA VICs"):
        _set_vics(source, codes, **flags)
    with pytest.raises(ValueError, match="add_missing_tv.*bool"):
        _set_vics(source, codes, add_missing_tv=1, **flags)
    expected = _panel(*codes, aliases=(95, 98, 94, 93), embedded=embedded)
    assert _set_vics(source, codes, add_missing_tv=True, **flags) == expected
    assert _set_vics(expected, codes, add_missing_tv=True, **flags) == expected


def test_hdmi_add_missing_tv_preserves_global_420_and_selected_hdmi_3d():
    # The later collection owns VIC 4 (the target of both positional links)
    # and already supplies HDMI 2's CTA VIC 94.
    later = _nested("42 04 5e", use=0)
    source = _edid(_cta("41 10 6b 03 0c 00 10 00 00 44 20 80 01 16 e2 0f 02"), later)
    expected = _edid(_cta("43 10 5f 62 6e 03 0c 00 10 00 00 44 20 80 61 01 02 04 36 e2 0f 08"), later)
    assert _set_vics(source, [1, 2, 4], add_missing_tv=True) == expected


def test_hdmi_add_missing_tv_creates_a_regular_list_without_new_link_claims():
    original = _cta("65 03 0c 00 10 00")
    sibling = _nested("41 5f", use=0)
    expected = _cta("6c 03 0c 00 10 00 00 00 20 00 40 01 02 41 5e")
    assert _set_vics(_edid(original, sibling), [1, 2], index=0, add_missing_tv=True) == _edid(expected, sibling)
    with pytest.raises(ValueError, match="4:2:0-only.*95"):
        _set_vics(_edid(original, _nested("e2 0e 5f", use=0)), [1], index=0, add_missing_tv=True)


def test_hdmi_add_missing_tv_uses_only_space_in_the_selected_collection():
    # A full CTA can trade one HDMI byte for one regular TV byte.
    fill = " e3 05 00 00" * 26 + " e2 00 40"
    spare = _cta("")
    source = _edid(_cta("42 5f 5e 6c 03 0c 00 10 00 00 44 20 00 40 01 02" + fill), spare)
    expected = _edid(_cta("43 5f 5e 5d 6b 03 0c 00 10 00 00 44 20 00 20 03" + fill), spare)
    assert _set_vics(source, [3], add_missing_tv=True) == expected
    with pytest.raises(ValueError, match="Not enough space"):
        _set_vics(source, [1, 3], add_missing_tv=True)


@pytest.mark.parametrize("duplicate", [False, True])
def test_hdmi_add_missing_tv_refuses_a_shifted_hdmi_owner(duplicate):
    # With no original TV modes, remapping drops the empty map before the
    # selected HDMI record. An identical second HDMI record can take its slot.
    hdmi = "65 03 0c 00 10 00 "
    source = _edid(_cta("e1 0f " + hdmi * (2 if duplicate else 1)))
    with pytest.raises(ValueError, match="moved the selected HDMI record"):
        _set_vics(source, [1], add_missing_tv=True)


def _legacy_fields(tail, *, embedded=False):
    # The final CEC address byte is mandatory even when zero.
    data = bytes.fromhex("03 0c 00 12 00 " + tail)
    rows = (bytes([0x41, 95, 0x60 | len(data)]) + data + bytes.fromhex("e2 00 40")).hex()
    return _edid(_nested(rows, use=0) if embedded else _cta(rows))


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("operation,params,initial,ordinary,packed", [
    ("set_hdmi_physical_address", {"address": "1.2.0.0"}, "00 00 00", "00 00 00", ""),
    ("set_hdmi_tmds_clock", {"clock_mhz": 0}, "00 44", "00 00", ""),
    ("set_hdmi_tmds_clock", {"clock_mhz": 0}, "12 44", "12 00", "12"),
    ("set_hdmi_deep_color", {"dc_30bit": False}, "10", "00", ""),
    ("set_hdmi_content_types", {"game": False}, "00 44 08", "00 44 00", "00 44"),
    ("set_hdmi_latency", {"include": False}, "00 44 80 00 ff", "00 44 00", "00 44"),
    ("set_hdmi_vics", {"vics": []}, "00 44 20 00 20 01", "00 44 20 00 00", "00 44"),
    ("set_hdmi_vics", {"vics": []}, "00 44 a0 00 00 00 20 01", "00 44 a0 00 00 00 00", "00 44 80 00 00"),
    ("set_hdmi_3d", {"entries": [], "enabled": False}, "00 44 20 80 01 00", "00 44 20 00 00", "00 44"),
])
def test_cru_legacy_packing_reclaims_only_empty_tail_fields(operation, params, initial, ordinary, packed, embedded):
    source = _legacy_fields(initial, embedded=embedded)

    def edit(**extra):
        step = {"type": operation, "extension": 1, "params": {"record_index": 1, **params, **extra}}
        if embedded:
            step["collection"] = 0
        return edit_document(source, [step]).raw

    assert edit() == _legacy_fields(ordinary, embedded=embedded)
    assert edit(cru_packing=True) == _legacy_fields(packed, embedded=embedded)
    with pytest.raises(ValueError, match="cru_packing.*bool"):
        edit(cru_packing=1)


@pytest.mark.parametrize("tail", [
    "00 44 10", "00 44 00 00", "00 44 20 10 00", "00 44 20 00 00 00",
    "00 44 20 80 01 00", "00 44 20 00 20 01", "00 44 c0 00 00 00 00",
])
def test_cru_legacy_packing_keeps_reserved_bits_latency_image_stereo_and_tails(tail):
    source = _legacy_fields(tail)
    step = {"type": "set_hdmi_latency", "params": {"record_index": 1, "cru_packing": True}}
    assert edit_document(source, [step]).raw == source


def _open(page, label="HDMI resolutions"):
    closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
    if closed.count():
        closed.first.click()
    page.get_by_label("Edit section…", exact=True).select_option(label=label)
    return dialog(page)


def _open_details(d, summary_text):
    summary = d.locator("details:not([open]) > summary", has_text=summary_text)
    if summary.count():
        summary.first.click()


@pytest.mark.e2e
@pytest.mark.parametrize("embedded", [False, True])
def test_expert_unknown_latency_edits_selected_slots_and_preserves_video(display_page, embedded):
    source = _panel(1, 2, 4, embedded=embedded, latencies="01 fb ff 1a")
    page = start(display_page, source)
    view(page, "extensions")
    d = _open(page, "HDMI latency")
    for name in ("video", "audio", "interlaced_video", "interlaced_audio"):
        support = d.locator(f"[data-field={name}_supported]")
        assert support.locator('option[value="unknown"]').text_content() == "Unknown latency"
    set_field(page, "video_supported", "unknown")
    set_field(page, "interlaced_audio_supported", "unknown")
    review(page)
    assert current(page) == source
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "set_hdmi_latency" and step["extension"] == 1
    assert step.get("collection") == (0 if embedded else None)
    assert step["params"].keys() == {"record_index", "unknown"}
    assert step["params"]["record_index"] == 1
    assert sorted(step["params"]["unknown"]) == ["interlaced_audio", "video"]
    accept(page)
    assert current(page) == _panel(1, 2, 4, embedded=embedded, latencies="00 fb ff 00")
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_fields_clearing_latency_distinguishes_zero_ms_and_unsupported(display_page):
    source = _panel(1, 2, 4, latencies="01 fb ff 1a")
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    page.locator("#organizer .ew-record").filter(has_text="HDMI").get_by_role("button", name="Edit", exact=True).click()
    d = dialog(page)
    keys = ("video", "audio", "interlaced_video", "interlaced_audio")
    modes = [d.locator(f"[data-field={name}_latency_mode]") for name in keys]
    values = [d.locator(f"[data-field={name}_ms]") for name in keys]
    assert [m.input_value() for m in modes] == ["value", "value", "unsupported", "value"]
    assert [v.input_value() for v in values] == ["0", "500", "", "50"]
    modes[0].select_option("unknown")
    values[1].fill("0")
    modes[3].select_option("unknown")
    review(page)
    assert current(page) == source
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "set_hdmi_latency", "extension": 1,
        "params": {
            "record_index": 1, "include": True, "include_interlaced": True,
            "audio_ms": 0, "unknown": ["video", "interlaced_audio"],
        },
    }]
    accept(page)
    assert current(page) == _panel(1, 2, 4, latencies="00 01 ff 00")
    page.locator("#organizer .ew-record").filter(has_text="HDMI").get_by_role("button", name="Edit", exact=True).click()
    d = dialog(page)
    assert [d.locator(f"[data-field={name}_latency_mode]").input_value() for name in keys] == [
        "unknown", "value", "unsupported", "unknown",
    ]
    assert [d.locator(f"[data-field={name}_ms]").input_value() for name in keys] == ["", "0", "", ""]
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_resolution_rows_edit_and_move_without_losing_video_fields(display_page, embedded):
    source = _panel(1, 2, 4, embedded=embedded)
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    add = d.get_by_label("Add HDMI resolution", exact=True)
    whole = d.locator("[data-field=vics]")
    first = d.get_by_label("HDMI resolution 1", exact=True)
    assert first.locator("option:checked").text_content() == "HDMI 1 · 3840 × 2160p 30 Hz · CTA 95"
    assert add.locator('option[value="1"]').is_disabled()
    assert d.get_by_label("Move HDMI resolution 1 up").is_disabled()
    assert d.get_by_label("Move HDMI resolution 3 down").is_disabled()
    d.get_by_label("Remove HDMI resolution 3").click()
    add.select_option("3")
    assert whole.input_value() == "1, 2, 3"
    d.get_by_label("HDMI resolution 3", exact=True).select_option("4")
    d.get_by_label("Move HDMI resolution 3 up").click()
    assert whole.input_value() == "1, 4, 2"
    d.get_by_label("Move HDMI resolution 1 down").click()
    assert whole.input_value() == "4, 1, 2"
    assert first.locator("option:checked").text_content() == "HDMI 4 · 4096 × 2160p 24 Hz · CTA 98"
    review(page)
    assert current(page) == source
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "set_hdmi_vics" and step.get("collection") == (0 if embedded else None)
    assert step["params"] == {"record_index": 1, "vics": [4, 1, 2]}
    accept(page)
    assert current(page) == _panel(4, 1, 2, embedded=embedded)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_hdmi_resolution_rows_keep_manual_codes_and_require_draft_consent(display_page):
    source = _panel(1, 2, 3, 4)
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    add = d.get_by_label("Add HDMI resolution", exact=True)
    _open_details(d, "Edit numeric code list")
    whole = d.locator("[data-field=vics]")
    whole.fill("1, ")
    assert not add.count() and whole.input_value() == "1, "
    whole.fill("1, 2, 3, 4, 0")
    assert d.get_by_label("HDMI resolution 5", exact=True).input_value() == "0"
    add.select_option("5")
    add.select_option("255")
    assert add.is_disabled() and whole.input_value() == "1, 2, 3, 4, 0, 5, 255"
    d.get_by_role("button", name="Review changes").click()
    assert "codes 1-4" in d.locator(".ew-error:visible").inner_text()
    assert current(page) == source
    _open_details(d, "Compatibility / offline draft options")
    set_field(page, "allow_unassigned", "true")
    assert "Unknown HDMI VIC 0" in review(page)
    accept(page, draft=True)
    assert current(page) == _panel(1, 2, 3, 4, 0, 5, 255)
    d = _open(page)
    assert d.locator("[data-field=allow_unassigned]").input_value() == ""
    for position in (7, 6, 5):
        d.get_by_label(f"Remove HDMI resolution {position}").click()
    review(page)
    accept(page)
    assert current(page) == source
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_resolution_repeats_require_consent_and_repair_by_slot(display_page, embedded):
    source = _panel(1, embedded=embedded)
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    add = d.get_by_label("Add HDMI resolution", exact=True)
    assert add.locator('option[value="1"]').is_disabled()
    _open_details(d, "Compatibility / offline draft options")
    set_field(page, "allow_repeats", "true")
    add.select_option("1")
    add.select_option("255")
    set_field(page, "allow_repeats", "false")
    set_field(page, "allow_unassigned", "true")
    d.get_by_role("button", name="Review changes").click()
    assert "Duplicate HDMI VIC" in d.locator(".ew-error:visible").inner_text()
    set_field(page, "allow_repeats", "true")
    assert "Duplicate HDMI VIC" in review(page)
    assert current(page) == source
    accept(page, draft=True)
    assert current(page) == _panel(1, 1, 255, embedded=embedded)
    d = _open(page)
    assert d.locator("[data-field=allow_repeats]").input_value() == ""
    d.get_by_label("Remove HDMI resolution 3").click()
    d.get_by_label("Remove HDMI resolution 2").click()
    review(page)
    accept(page)
    assert current(page) == source
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_hdmi_resolution_packing_is_a_separate_choice_on_each_edit(display_page):
    source = _legacy_fields("00 44 20 00 20 01")
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    _open_details(d, "Compatibility / offline draft options")
    assert "Pack optional HDMI fields for CRU" in d.inner_text() and "DSC group" not in d.inner_text()
    assert d.locator("[data-field=cru_packing]").input_value() == ""
    d.get_by_label("Remove HDMI resolution 1").click()
    set_field(page, "cru_packing", "true")
    review(page)
    assert current(page) == source
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"] == {"record_index": 1, "vics": [], "cru_packing": True}
    accept(page)
    assert current(page) == _legacy_fields("00 44")
    assert _open(page).locator("[data-field=cru_packing]").input_value() == ""
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_add_missing_tv_reviews_both_lists_in_one_edit(display_page, embedded):
    source = _panel(1, aliases=(95,), embedded=embedded)
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    assert d.locator("[data-field=add_missing_tv]").input_value() == ""
    d.get_by_label("Add HDMI resolution", exact=True).select_option("2")
    set_field(page, "add_missing_tv", "true")
    review(page)
    assert current(page) == source
    step, = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["type"] == "set_hdmi_vics" and step["extension"] == 1
    assert step.get("collection") == (0 if embedded else None)
    assert step["params"] == {"record_index": 1, "vics": [1, 2], "add_missing_tv": True}
    accept(page)
    assert current(page) == _panel(1, 2, aliases=(95, 94), embedded=embedded)
    assert _open(page).locator("[data-field=add_missing_tv]").input_value() == ""
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_hdmi_resolution_add_requires_the_named_cta_mode(display_page):
    source = _panel(1, aliases=(95,))
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    d.get_by_label("Add HDMI resolution", exact=True).select_option("2")
    _open_details(d, "Compatibility / offline draft options")
    set_field(page, "allow_unassigned", "true")
    d.get_by_role("button", name="Review changes").click()
    error = d.locator(".ew-error:visible").inner_text()
    assert "matching CTA VICs" in error and "94" in error
    assert current(page) == source and not display_page.bodies("/api/write")
