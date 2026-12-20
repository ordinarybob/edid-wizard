"""The HDMI row controls edit one reviewed HDMI VSDB without changing neighboring fields."""

import pytest

from edid_wizard.editor import editor_catalog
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


def _open(page, label="HDMI resolutions"):
    closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
    if closed.count():
        closed.first.click()
    page.get_by_label("Edit…", exact=True).select_option(label=label)
    return dialog(page)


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
    view(page, "fields")
    video, audio, i_video, i_audio = [
        page.locator("#mod-lat-" + name) for name in ("video", "audio", "i-video", "i-audio")
    ]
    assert [field.input_value() for field in (video, audio, i_video, i_audio)] == ["0", "500", "", "50"]
    video.fill("")
    audio.fill("0")
    i_audio.fill("")
    page.locator("#mod-preview-btn").click()
    apply = page.locator("#diff-apply-btn")
    apply.wait_for()
    assert current(page) == source
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [{
        "type": "set_hdmi_latency", "extension": 1,
        "params": {"unknown": ["video", "interlaced_audio"], "audio_ms": 0},
    }]
    apply.click()
    page.locator("#workspace-dirty").wait_for(state="hidden")
    assert current(page) == _panel(1, 2, 4, latencies="00 01 ff 00")
    assert [field.input_value() for field in (video, audio, i_video, i_audio)] == ["", "0", "", ""]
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
def test_hdmi_resolution_add_requires_the_named_cta_mode(display_page):
    source = _panel(1, aliases=(95,))
    page = start(display_page, source)
    view(page, "extensions")
    page.locator("#organizer .ew-block-link").first.click()
    d = _open(page)
    d.get_by_label("Add HDMI resolution", exact=True).select_option("2")
    set_field(page, "allow_unassigned", "true")
    d.get_by_role("button", name="Review changes").click()
    error = d.locator(".ew-error:visible").inner_text()
    assert "matching CTA VICs" in error and "94" in error
    assert current(page) == source and not display_page.bodies("/api/write")
