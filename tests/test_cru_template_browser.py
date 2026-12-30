"""Draft-only CRU templates with unresolved extension positions in the export review."""
from __future__ import annotations

import pytest

from edid_wizard import interchange
from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests.test_cru_interchange_parity import _block, _cru_text, _cta, _edid, _reg

browser = browser_workspace.browser
display_page = browser_workspace.display_page


def test_template_export_requires_the_reviewed_candidate_and_excludes_checked_export():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    original = _edid(_cta("41 04"))
    edited = _edid(_cta("41 13"))
    review = client.post("/api/modify", json={
        "edid_hex": original.hex(),
        "modifications": [{"type": "set_video_mode", "extension": 1, "params": {"index": 0, "vic": 19}}],
    }).json
    ticket = delivery(review, original.hex())
    assert ticket["edid_hex"] == edited.hex()

    def export(**changes):
        return client.post("/api/export", json={
            **ticket, "draft": True, "format": "cru-bin", "template_extensions": [2, 3], **changes,
        })

    for changes in ({"draft": False}, {"format": "bin"}, {"format": "hex"}, {"template_extensions": []},
                    {"template_extensions": [1, 3]}, {"template_extensions": [3]}, {"default_extensions": [1]},
                    {"template_extensions": [2, 2]}, {"template_extensions": [True, 2]}, {"confirm": True}):
        assert export(**changes).status_code == 400
    assert export(review_token="old").status_code == 409
    assert export(edid_hex=original.hex()).status_code == 409
    result = export()
    assert result.status_code == 200 and result.mimetype == "application/octet-stream"
    assert result.headers["Content-Disposition"] == "attachment; filename=edid-cru-template-draft.bin"
    assert result.data == _edid(_cta("41 13"), count=3)
    assert export(template_extensions=[1, 2, 3]).data == _edid(count=3)
    same = export(template_extensions=[1])
    assert same.status_code == 200 and same.data == edited[:128]
    assert interchange.resolve_defaults(original, same.data) == (original, (1,))
    assert client.post("/api/export", json={
        **ticket, "format": "cru-bin", "default_extensions": [1],
    }).status_code == 400
    assert client.post("/api/export", json=ticket).data == edited
    with pytest.raises(ValueError):
        interchange.import_edid(result.data)
    with pytest.raises(ValueError):
        interchange.resolve_defaults(original, result.data)


@pytest.mark.parametrize("kind", ["vtb", "tile"])
def test_template_accepts_a_reviewed_draft_without_authorizing_the_reopened_bytes(kind):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.test_cru_tile_layout import _duplicate_edit
    from tests.test_cru_vtb_draft import _PAIR, _vtb
    from tests.web_helpers import authenticated_client, delivery

    if kind == "vtb":
        source, edited = _edid(_vtb()), _edid(_vtb(_PAIR))
        steps = [{"type": "set_standard_timings", "params": {
            "target": "vtb", "extension_index": 1, "timings": [[1920, "16:9", 60]], "allow_partial_base": True,
        }}]
    else:
        source, steps, edited = _duplicate_edit(False)
    client = authenticated_client(create_app())
    review = client.post("/api/modify", json={"edid_hex": source.hex(), "modifications": steps}).json
    assert review["review"]["can_draft"] and not review["review"]["valid_export"]
    expected = _block(edited[:126] + b"\x02") + edited[128:]
    options = {"draft": True, "format": "cru-bin", "template_extensions": [2]}
    packet = {**delivery(review, source.hex()), **options}
    template = client.post("/api/export", json=packet)
    assert template.status_code == 200 and template.data == expected
    assert client.post("/api/export", json={**packet, "draft": False}).status_code == 400
    with pytest.raises(ValueError):
        interchange.encode_default_template(edited, [2], "cru-bin")
    reopened = client.post("/api/parse", json={"edid_hex": edited.hex()}).json
    assert not reopened["review"]["can_draft"]
    assert client.post("/api/export", json={**delivery(reopened), **options}).status_code == 400


def _set_device(screen, raw):
    screen.devices[browser_workspace.PORT] = raw
    screen.page.evaluate("() => EDIDWIZ.workspace.refreshConnectors(true)")


def _open_export_cru(page):
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    details = page.locator("#modal-root[open] details.export-cru-details")
    details.wait_for()
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


def _template(page):
    _open_export_cru(page)
    action = page.locator("#export-download")
    mode = page.locator("#mod-export-template")
    mode.check()
    panel = page.locator("#mod-template-settings")
    assert panel.is_visible() and "matching original" in panel.inner_text()
    assert "cannot be installed on Linux" in panel.inner_text() and "Resolve defaults" in panel.inner_text()
    assert action.is_disabled() and action.text_content() == "Download template"
    assert page.locator("#mod-export-format").is_hidden()
    return panel, mode, action


@pytest.mark.e2e
@pytest.mark.parametrize("fmt", ["cru-bin", "dat", "txt", "csv", "inf"])
def test_template_browser_downloads_only_selected_defaults_and_preserves_a_live_document(display_page, fmt):
    current = _edid(_cta("41 10"), _cta("41 04"))
    complete = _edid(_cta("41 13"), _cta("41 04"), _cta("41 01"), _cta("41 1f"))
    expected = _edid(count=4) + bytes(128) + current[256:]
    _set_device(display_page, current)
    page = expert.start(display_page, current, live=True)
    before = page.evaluate("EDIDWIZ.workspace.snapshot()")
    panel, mode, action = _template(page)
    existing = panel.locator("#mod-template-default-1")
    existing.check()
    assert action.is_enabled()
    end = panel.locator("#mod-template-blocks")
    assert end.locator("option").evaluate_all("o=>o.map(i=>i.value)") == ["", "3", "4", "5", "6", "7"]
    end.select_option("4")
    assert action.is_enabled()
    mode.uncheck()
    assert panel.is_hidden() and page.locator("#mod-export-format").input_value() == "bin"
    mode.check()
    assert action.is_disabled() and end.input_value() == "" and not existing.is_checked()
    panel.locator("#mod-template-format").select_option(fmt)
    existing.check()
    end.select_option("4")
    status = panel.get_by_role("status").inner_text()
    assert "Block 4 will be omitted." in status
    assert ("Block 1 will be omitted." if fmt == "inf" else "Block 1 will be blank.") in status
    assert not display_page.bodies("/api/export")
    with page.expect_download() as download:
        action.click()
    wire = download.value.path().read_bytes()
    suffix = "bin" if fmt == "cru-bin" else fmt
    assert download.value.suggested_filename == f"edid-cru-template-draft.{suffix}"
    if fmt == "inf":
        assert [row for row in wire.splitlines() if row.startswith(b"HKR,")] == [
            _reg(0, expected[:128]), _reg(2, current[256:]),
        ]
    else:
        assert wire == (expected if fmt == "cru-bin" else _cru_text(expected, fmt))
    assert interchange.resolve_defaults(complete, wire) == (complete, (1, 3, 4))
    request, = display_page.bodies("/api/export")
    assert request["template_extensions"] == [1, 3, 4] and "default_extensions" not in request
    assert request["draft"] is True and request["format"] == fmt and request["edid_hex"] == current.hex()
    assert page.evaluate("EDIDWIZ.workspace.snapshot()") == before
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()") and not display_page.bodies("/api/write")
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    assert not mode.is_checked() and page.locator("#mod-export-format").input_value() == "bin"
    with page.expect_download() as normal:
        action.click()
    assert normal.value.path().read_bytes() == current and normal.value.suggested_filename == "edid-modified.bin"
    assert "template_extensions" not in display_page.bodies("/api/export")[-1]


@pytest.mark.e2e
@pytest.mark.parametrize("layout", ["base", "map", "hdmi"])
def test_template_count_uses_base_or_first_cta_and_requires_the_original_map(display_page, layout):
    last = _cta("41 04")
    if layout == "map":
        current = _edid(_block(b"\xf0\x02\x02"), _cta("41 10"), last, rev=3)
        expected = _edid(rev=3, count=7) + bytes(128) + current[256:]
    elif layout == "hdmi":
        current = _edid(_cta("e2 78 02"), last, count=1)
        expected = _edid(_cta("e2 78 07"), last, count=1)
    else:
        current, expected = _edid(), _edid(count=7)
    page = expert.start(display_page, current)
    panel, _, action = _template(page)
    panel.locator("#mod-template-blocks").select_option("7")
    first = panel.locator("#mod-template-default-1")
    if layout == "map":
        assert action.is_disabled() and "block map" in panel.inner_text()
        first.check()
    else:
        assert not first.count()
    assert action.is_enabled()
    with page.expect_download() as download:
        action.click()
    assert download.value.path().read_bytes() == expected
    assert expert.current(page) == current and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("layout", ["plain", "map", "hdmi", "full"])
def test_template_browser_omits_an_existing_slot_without_changing_the_count(display_page, layout):
    first, last = _cta("41 10"), _cta("41 04")
    if layout == "map":
        current = _edid(_block(b"\xf0\x02\x02"), first, last, rev=3)
    elif layout == "hdmi":
        current = _edid(_cta("e2 78 03"), first, last, count=1)
    elif layout == "full":
        current = _edid(*[_cta(f"41 {vic:02x}") for vic in (4, 5, 16, 19, 31, 32, 33)])
    else:
        current = _edid(first, last)
    page = expert.start(display_page, current)
    panel, _, action = _template(page)
    count = len(current) // 128 - 1
    slot = count - 1
    end = panel.locator("#mod-template-blocks")
    assert end.input_value() == "" and end.is_disabled() == (count == 7)
    box = panel.locator(f"#mod-template-default-{slot}")
    box.check()
    assert action.is_enabled()
    status = panel.get_by_role("status").inner_text()
    assert f"declares {count} extension blocks" in status and f"Block {slot} will be blank." in status
    if layout == "map":
        end.select_option("4")
        assert action.is_disabled() and "block map" in panel.get_by_role("status").inner_text()
        end.select_option("")
        assert action.is_enabled() and box.is_checked()
    with page.expect_download() as download:
        action.click()
    wire = download.value.path().read_bytes()
    assert wire == current[:128 * slot] + bytes(128) + current[-128:]
    assert interchange.resolve_defaults(current, wire) == (current, (slot,))
    request, = display_page.bodies("/api/export")
    assert request["template_extensions"] == [slot] and request["draft"] is True
    assert expert.current(page) == current and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_template_binary_rejects_a_mismatched_extension_count(display_page):
    current = _edid(_cta("41 10"))
    page = expert.start(display_page, current)
    page.route("**/api/export", lambda route: route.fulfill(content_type="application/octet-stream", body=current))
    downloads = []
    page.on("download", downloads.append)
    panel, _, action = _template(page)
    panel.locator("#mod-template-blocks").select_option("2")
    action.click()
    page.locator("#warning-text", has_text="did not match the reviewed EDID").wait_for()
    assert not downloads and expert.current(page) == current and not display_page.bodies("/api/write")
