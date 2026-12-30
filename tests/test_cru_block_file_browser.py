"""Exercise the copied-block download independently of editing a device."""
from __future__ import annotations

import hashlib
import io
import json

import pytest

from edid_wizard import interchange
from edid_wizard.diff import compare_documents
from edid_wizard.modifier import set_base_features, set_manufacturer_id
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_organizer_browser as expert
from tests.test_cli_model import _panel_with_slots
from tests.test_cru_interchange_parity import _block, _cta, _edid
from tests.test_cru_model_file import _forbid, _offline_profile, _profile
from tests.test_cru_override_recovery import _established, _rows

browser = browser_workspace.browser
display_page = browser_workspace.display_page

_LOCAL = _cta("65 03 0c 00 10 00 41 04")
_FOREIGN = _cta("65 03 0c 00 20 00 42 10 04")
_VTB = _block(b"\x10\x01")
_DONOR = _edid(_block(b"\xf0\x02\x10"), _FOREIGN, _VTB, foreign=True)
_SNAPSHOT = "EDIDWIZ.workspace.snapshot()"


def test_model_profile_upload_opens_an_unbound_candidate_and_copies_only_selected_bytes(monkeypatch):
    pytest.importorskip("flask")
    from edid_wizard.web import app as web
    from tests.web_helpers import authenticated_client, delivery

    monkeypatch.setattr(web, "read_edid_from_drm", _forbid)
    monkeypatch.setattr(web, "privilege", _forbid)
    monkeypatch.setattr(web.system, "validate_connector_candidate", _forbid)
    client = authenticated_client(web.create_app())
    original, candidate, wire, info = _offline_profile()

    def upload(raw=wire, route="/api/import", **parts):
        return client.post(route, data={"file": (io.BytesIO(raw), "panel.json"), **parts})

    invalid = json.dumps({**json.loads(wire), "connector": browser_workspace.PORT}).encode()
    for route in ("/api/parse", "/api/import"):
        assert upload(invalid, route).status_code == 400
        opened = upload(wire, route).json
        assert opened["model_profile"] == info and opened["edid_hex"] == candidate.hex()
        assert opened["origin"]["connector"] is None and not opened["review"]["changed"]
        assert opened["origin"]["original_sha256"] == info["candidate_sha256"]
        assert client.post("/api/export", json=delivery(opened)).data == candidate
        assert client.post("/api/export", json=delivery(opened, original.hex())).status_code == 409
        assert client.post("/api/write", json={
            **delivery(opened), "connector": browser_workspace.PORT, "confirm": True,
        }).status_code == 409

    receiver = _panel_with_slots(9, "20", "1f", "13")
    local = client.post("/api/parse", json={"edid_hex": receiver.hex()}).json
    assert "model_profile" not in local

    def part(**extra):
        return io.BytesIO(json.dumps({**delivery(local), **extra}).encode()), "working.json"

    for context, fields, expected in (
        ("cru_file_copy", {}, receiver[:128] + candidate[128:]),
        ("cru_extension_copy", {"source_index": 1, "index": 1}, receiver[:128] + candidate[128:256] + receiver[256:]),
    ):
        assert upload(invalid, **{context: part(**fields)}).status_code == 400
        result = upload(**{context: part(**fields)}).json
        assert result["model_profile"] == info and result["draft_hex"] == expected.hex()
        assert result["input_sha256"] == hashlib.sha256(wire).hexdigest()
        assert result["donor_sha256"] == info["candidate_sha256"] and not result["can_activate"]
        assert not {"origin", "review", "review_token", "connector", "edid_hex"}.intersection(result)
    assert upload(cru_indexed_copy=part()).status_code == 400
    assert client.post("/api/export", json=delivery(local)).data == receiver


@pytest.mark.parametrize("context, expected", [
    ("cru_indexed_copy", "extension-only INF or DAT file"),
    ("cru_file_copy", "file with a base EDID"),
    ("cru_extension_copy", "complete EDID file"),
])
def test_copy_rejects_a_partial_and_complete_donor_in_one_request(context, expected):
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    source = client.post("/api/parse", json={"edid_hex": _edid().hex()}).json
    packet = delivery(source)
    if context == "cru_extension_copy":
        packet["source_index"] = 2
    result = client.post("/api/import", data={
        "file": [(io.BytesIO(_DONOR), "full.bin"), (io.BytesIO(_rows("inf", _DONOR, 2)), "partial.inf")],
        context: (io.BytesIO(json.dumps(packet).encode()), "working.json"),
    })
    assert result.status_code == 400 and expected in result.json["error"]
    assert not {"draft_hex", "review_token", "edid_hex"}.intersection(result.json)
    assert client.post("/api/export", json=delivery(source)).data == _edid()


def test_model_profile_origin_survives_edits_without_authorizing_default_restoration():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    _, candidate, wire, _ = _offline_profile()
    opened = client.post("/api/parse", data={"file": (io.BytesIO(wire), "profile.json")}).json
    plain = client.post("/api/parse", json={"edid_hex": candidate.hex()}).json
    origin = opened["origin"]
    assert origin["model_profile"] is True and "model_profile" not in plain["origin"]
    assert not opened["review"]["can_activate"] and opened["review"]["default_extension_indices"] == []
    source = {"original_hex": candidate.hex(), "origin": origin}
    edit = {
        **source, "edid_hex": candidate.hex(),
        "modifications": [{"type": "set_base_features", "params": {"gamma": 2.3}}],
    }
    rebound = {**origin, "connector": browser_workspace.PORT}
    denied = client.post("/api/modify", json={**edit, "origin": rebound})
    assert denied.status_code == 409 and "model profile cannot identify" in denied.json["error"]
    assert "review_token" not in denied.json
    stripped = {k: v for k, v in origin.items() if k != "model_profile"}
    assert client.post("/api/modify", json={**edit, "origin": stripped}).status_code == 409
    changed = client.post("/api/modify", json=edit).json
    expected = set_base_features(parse_edid(candidate), gamma=2.3).raw
    assert changed["origin"] == origin and changed["edid_hex"] == expected.hex()
    assert not changed["review"]["can_activate"] and changed["review"]["default_extension_indices"] == []
    ticket = delivery(changed, candidate.hex())
    assert client.post("/api/export", json=ticket).data == expected
    assert client.post("/api/export", json={**ticket, "origin": stripped}).status_code == 409

    partial = expected[:256] + bytes(128) + expected[384:]
    unchecked = {**ticket, "draft": True, "format": "cru-bin", "template_extensions": [2]}
    assert client.post("/api/export", json=unchecked).data == partial
    checked = {"format": "cru-bin", "default_extensions": [2]}
    blocked = client.post("/api/export", json={**ticket, **checked})
    assert blocked.status_code == 400 and "independent original EDID" in blocked.json["error"]

    def upload(context, packet, data):
        return client.post("/api/import", data={
            "file": (io.BytesIO(data), "partial.bin" if context == "defaults" else "rows.inf"),
            context: (io.BytesIO(json.dumps(packet).encode()), "source.json"),
        })

    for result in (
        upload("defaults", source, partial),
        upload("replace_extensions", ticket, _rows("inf", candidate, 3)),
    ):
        assert result.status_code == 400 and "independent original EDID" in result.json["error"]

    # With every slot supplied, retain the base edit and the offline profile binding.
    donor = _panel_with_slots(middle="1f", last="13", reduced=True)
    dense = upload("replace_extensions", ticket, _rows("inf", donor, 1, 2, 3)).json
    assert dense["copied_blocks"] == [1, 2, 3] and dense["restored_blocks"] == []
    assert dense["edid_hex"] == (expected[:128] + donor[128:]).hex() and dense["origin"] == origin
    assert not dense["review"]["can_activate"] and dense["review"]["default_extension_indices"] == []

    # The same bytes opened independently as a complete binary remain an eligible source.
    ordinary = client.post("/api/modify", json={**edit, "origin": plain["origin"]}).json
    ordinary_ticket = delivery(ordinary, candidate.hex())
    assert client.post("/api/export", json={**ordinary_ticket, **checked}).data == partial


def _model_upload(wire):
    return {"name": "panel.json", "mimeType": "application/json", "buffer": wire}


def _check_profile_note(text):
    assert "Model profile · ACM1234" in text and "Default blocks · 2, 3" in text
    assert "offline" in text and "candidate" in text


def _set_device(screen, raw):
    screen.devices[browser_workspace.PORT] = raw
    screen.page.evaluate("() => EDIDWIZ.workspace.refreshConnectors(true)")


def _open_import_menu(page):
    details = page.locator("#organizer details.ew-menu").filter(
        has=page.locator("> summary", has_text="Import / Copy / Plan…"),
    )
    if details.get_attribute("open") is None:
        details.locator("> summary").click()


def _open_export_cru(page):
    browser_workspace.open_header_menu_item(page, "#mod-export-btn")
    details = page.locator("#modal-root[open] details.export-cru-details")
    details.wait_for()
    if details.get_attribute("open") is None:
        details.locator("> summary").click()
    return page.locator("#modal-root[open]")


@pytest.mark.e2e
@pytest.mark.parametrize("picker", ["file-input", "guided-file-input"])
def test_browser_opens_model_profile_without_a_display_binding(display_page, picker):
    _, candidate, wire, info = _offline_profile()
    page = display_page.page
    if picker == "file-input":
        target = _panel_with_slots(9, "20", "1f", "13")
        _set_device(display_page, target)
        expert.start(display_page, target, live=True)
    reads = len(display_page.bodies("/api/read/" + browser_workspace.PORT))
    field = page.locator("#" + picker)
    assert ".json" in field.get_attribute("accept")
    field.set_input_files(_model_upload(wire))
    note = page.locator("#model-profile-source")
    note.wait_for()
    _check_profile_note(note.inner_text())
    source = page.evaluate(_SNAPSHOT)
    assert source["original_hex"] == source["data"]["edid_hex"] == candidate.hex()
    assert source["origin"]["connector"] is None and source["data"]["model_profile"] == info
    assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/modify")
    assert len(display_page.bodies("/api/read/" + browser_workspace.PORT)) == reads
    if picker == "file-input":
        display_page.read()
        assert note.is_hidden() and expert.current(page) == target
    else:
        page.locator("#guided-preview-btn").click()
        assert page.locator("#modal-root[open] #modal-title").inner_text() == "Changes from the profile candidate"
        page.locator("#modal-footer").get_by_text("Close", exact=True).click()


@pytest.mark.e2e
def test_browser_cid_profile_shows_the_delegated_company_and_keeps_the_candidate_offline(display_page):
    panel = parse_edid(_edid(_cta("41 10 e5 21 56 34 12 00")))
    original = set_manufacturer_id(panel, "CID")
    candidate = set_base_features(original, gamma=2.25).raw
    wire = json.dumps(_profile(original.raw, candidate)).encode()
    page = display_page.page
    page.locator("#mode-toggle-expert").click()
    page.locator("#file-input").set_input_files(_model_upload(wire))
    note = page.locator("#model-profile-source")
    note.wait_for()
    assert "Model profile · CID1234-12-34-56 · Default blocks · None" in note.inner_text()
    source = page.evaluate(_SNAPSHOT)
    assert source["origin"]["model_profile"] and source["origin"]["connector"] is None
    assert source["original_hex"] == source["data"]["edid_hex"] == candidate.hex()
    assert not source["data"]["review"]["can_activate"] and not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    browser_workspace.open_header_menu_item(page, "#save-original-btn")
    with page.expect_download() as download:
        page.get_by_role("button", name="Download candidate", exact=True).click()
    assert download.value.path().read_bytes() == candidate
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/modify")


@pytest.mark.e2e
def test_browser_profile_history_keeps_checked_defaults_unavailable_and_templates_usable(display_page):
    _, candidate, wire, _ = _offline_profile()
    page = display_page.page
    page.locator("#mode-toggle-expert").click()
    page.locator("#file-input").set_input_files(_model_upload(wire))
    page.locator("#organizer .ew-nav").wait_for()
    origin = page.evaluate(_SNAPSHOT)["origin"]
    assert origin["model_profile"] and origin["connector"] is None
    _open_import_menu(page)
    assert not page.get_by_role("button", name="Resolve defaults", exact=True).count()
    page.get_by_role("button", name="Copy from file", exact=True).click()
    assert expert.dialog(page).locator("#copy-resolve-defaults").is_hidden()
    expert.dismiss(page)
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([{type:"set_base_features",params:{gamma:2.3}}]));
    }""")
    expected = set_base_features(parse_edid(candidate), gamma=2.3).raw
    assert expert.current(page) == expected
    for _ in range(2):
        page.locator("#mod-reset-btn").click()
        page.locator("#modal-footer").get_by_text("Reset", exact=True).click()
        page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
        assert expert.current(page) == candidate
        browser_workspace.open_header_menu_item(page, "#history-btn")
        page.locator("#history-drawer[open]").get_by_text("Review and restore", exact=True).first.click()
        page.locator("#diff-apply-btn").click()
        page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=expected.hex())
        restored = page.evaluate(_SNAPSHOT)
        assert restored["origin"] == restored["data"]["origin"] == origin
        page.locator("#status-text", has_text="Reset restores the profile candidate").wait_for(state="attached")
        assert not restored["data"]["review"]["can_activate"]
        assert not page.evaluate("EDIDWIZ.workspace.readyForDevice()")
        _check_profile_note(page.locator("#model-profile-source").inner_text())
        _open_import_menu(page)
        assert not page.get_by_role("button", name="Resolve defaults", exact=True).count()
    page.locator("#header-file-menu > summary").click()
    save = page.locator("#save-original-btn")
    assert "Save candidate" in save.inner_text()
    save.click()
    with page.expect_download() as binary:
        page.get_by_role("button", name="Download candidate", exact=True).click()
    assert binary.value.suggested_filename == "edid-profile-candidate.bin"
    assert binary.value.path().read_bytes() == candidate and expert.current(page) == expected

    _open_export_cru(page)
    template = page.locator("#mod-export-template")
    template.wait_for()
    assert not page.locator("#mod-export-defaults").count()
    template.check()
    page.locator("#mod-template-default-2").check()
    with page.expect_download() as download:
        page.locator("#export-download").click()
    assert download.value.path().read_bytes() == expected[:256] + bytes(128) + expected[384:]
    assert expert.current(page) == expected and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_browser_profile_donor_reviews_defaults_and_keeps_the_local_display(display_page):
    _, candidate, wire, info = _offline_profile()
    receiver = _panel_with_slots(9, "20", "1f", "13")
    _set_device(display_page, receiver)
    page = expert.start(display_page, receiver, live=True)
    before = page.evaluate(_SNAPSHOT)
    _open_export_cru(page)
    with page.expect_file_chooser() as picker:
        page.get_by_role("button", name="CRU file copy…", exact=True).click()
    picker.value.set_files(_model_upload(wire))
    save = page.locator("#download-cru-file")
    save.wait_for()
    text = page.locator("#modal-body").inner_text()
    _check_profile_note(text)
    assert info["candidate_sha256"] in text and hashlib.sha256(wire).hexdigest() in text
    with page.expect_download() as download:
        save.click()
    assert download.value.path().read_bytes() == receiver[:128] + candidate[128:]
    assert page.evaluate(_SNAPSHOT) == before

    _open_import_menu(page)
    page.get_by_role("button", name="Copy from file", exact=True).click()
    form = expert.dialog(page)
    field = form.locator('input[type="file"]')
    form.locator("details.ew-cru-details > summary").click()
    assert form.locator("#copy-resolve-defaults").is_visible()
    invalid = json.dumps({**json.loads(wire), "default_extensions": [1]}).encode()
    field.set_input_files(_model_upload(invalid))
    form.get_by_role("button", name="Review changes").click()
    form.locator(".ew-error:visible").wait_for()
    assert expert.current(page) == receiver
    field.set_input_files(_model_upload(wire))
    _check_profile_note(expert.review(page))
    assert expert.current(page) == receiver
    expert.accept(page)
    after = page.evaluate(_SNAPSHOT)
    assert after["origin"] == before["origin"] and after["original_hex"] == receiver.hex()
    assert expert.current(page) == _panel_with_slots(9, "20", reduced=True)
    assert page.evaluate("EDIDWIZ.workspace.readyForDevice()") and not display_page.bodies("/api/write")
    assert page.locator("#model-profile-source").is_hidden()


def test_exact_block_file_binds_review_and_physical_slots_without_authorizing_a_write():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    target = _edid(_block(b"\xf0\x10\x02"), _VTB, _LOCAL)
    expected = target[:384] + _FOREIGN
    working = client.post("/api/parse", json={"edid_hex": target.hex()}).json

    def request(raw=_DONOR, **changes):
        packet = {**delivery(working), "source_index": 2, "index": 3, **changes}
        return client.post("/api/import", data={
            "file": (io.BytesIO(raw), "clipboard-edid.bin"),
            "cru_extension_copy": (io.BytesIO(json.dumps(packet).encode()), "working.json"),
        })

    assert request(review_token="wrong").status_code == 409
    assert request(edid_hex=_DONOR.hex()).status_code == 409
    assert request(original_hex=_DONOR.hex()).status_code == 409
    for field in ({"source_index": 1}, {"index": 1}, {"index": None}, {"index": 4}, {"source_index": 0},
                  {"index": True}, {"source_index": "2"}, {"confirm": True}, {"retained_serial": "Other"}):
        assert request(**field).status_code == 400
    assert request(_DONOR[:-1]).status_code == 400
    report = request().json
    assert report["can_activate"] is False and report["draft_hex"] == expected.hex()
    assert report["source_index"] == 2 and report["index"] == 3
    assert not set(report).intersection({"origin", "review", "review_token", "connector", "edid_hex"})
    for name, data in (("input", _DONOR), ("donor", _DONOR), ("target", target), ("draft", expected)):
        assert report[name + "_sha256"] == hashlib.sha256(data).hexdigest()
    assert request().json == report


def _clipboard(screen, target, donor=_DONOR):
    page = expert.start(screen, donor)
    expert.view(page, "extensions")
    panel = page.locator("#organizer")
    panel.locator('select[aria-label="More…"]').first.select_option(label="Copy block")
    _set_device(screen, target)
    screen.read()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    expert.view(page, "extensions")
    return page, _open_export_cru(page).get_by_label("Copy block to offline file…", exact=True)


@pytest.mark.e2e
@pytest.mark.parametrize("replace", [False, True])
def test_exact_block_file_from_clipboard_keeps_hdmi_address_and_leaves_bound_edits_alone(display_page, replace):
    target = _edid(_LOCAL) if replace else _edid()
    page, _ = _clipboard(display_page, target)
    page.locator("#modal-close").click()
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace;
        await ws.commit(await ws.prepare([{type:"set_base_features",params:{gamma:2.3}}]));
    }""")
    edited = set_base_features(parse_edid(target), gamma=2.3).raw
    expected = set_base_features(parse_edid(_edid(_FOREIGN)), gamma=2.3).raw
    assert expert.current(page) == edited
    before = page.evaluate(_SNAPSHOT)
    count = len(display_page.bodies("/api/modify"))
    selection = 2 if replace else 1
    _open_export_cru(page).get_by_label("Copy block to offline file…", exact=True).select_option(index=selection)
    save = page.locator("#download-cru-file")
    save.wait_for()
    body = page.locator("#modal-body").inner_text()
    assert ("Replace block 1" if replace else "Insert a new block") in body
    assert "128 bytes of Block 2" in body and "HDMI physical address" in body
    for raw in (_DONOR, edited, expected):
        assert hashlib.sha256(raw).hexdigest() in body
    footer = page.locator("#modal-footer")
    assert footer.locator("button").all_text_contents() == ["Cancel", "Download offline draft"]
    footer.get_by_role("button", name="Cancel", exact=True).click()
    save.wait_for(state="detached")
    assert page.evaluate(_SNAPSHOT) == before
    _open_export_cru(page).get_by_label("Copy block to offline file…", exact=True).select_option(index=selection)
    with page.expect_download() as download:
        save.click()
    assert download.value.suggested_filename == "edid-cru-block-draft.bin"
    assert download.value.path().read_bytes() == expected
    assert page.evaluate(_SNAPSHOT) == before and page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert all(not body["modifications"] for body in display_page.bodies("/api/modify")[count:])
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("layout", ["vtb", "displayid", "map"])
def test_clipboard_file_checks_the_inserted_position_and_warns_about_sparse_vtb(display_page, layout):
    from edid_wizard.modifier import set_standard_timings
    from tests.test_cru_interchange_parity import _nested
    from tests.test_cru_vtb_draft import _BASE, _PAIR, _vtb

    donor = _DONOR
    if layout == "vtb":
        target, expected = _edid(), _edid(_vtb(_PAIR))
        donor = set_standard_timings(parse_edid(expected), _BASE).raw
    elif layout == "map":
        target = _edid(_VTB, rev=3)
        expected = _edid(_block(b"\xf0\x10\x02"), _VTB, _FOREIGN, rev=3)
    else:
        target, expected = _edid(_nested("41 04")), _edid(_FOREIGN, _nested("41 04"))
    page, menu = _clipboard(display_page, target, donor)
    menu.select_option(label="Add as new block")
    save = page.locator("#download-cru-file")
    save.wait_for()
    text = page.locator("#modal-body").inner_text()
    if layout == "vtb":
        assert "eight base standard timing slots" in text and "HDMI physical address" not in text
    with page.expect_download() as download:
        save.click()
    assert download.value.path().read_bytes() == expected
    assert expert.current(page) == target and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("with_diff", [True, False])
def test_clipboard_existing_identical_block_does_not_prove_a_later_insert(display_page, with_diff):
    target = _edid(_FOREIGN)
    wrong = _edid(_FOREIGN, _LOCAL)
    page, menu = _clipboard(display_page, target)
    report = {
        "can_activate": False, "draft_hex": wrong.hex(), "source_index": 2, "index": None,
        "input_sha256": hashlib.sha256(_DONOR).hexdigest(), "donor_sha256": hashlib.sha256(_DONOR).hexdigest(),
        "target_sha256": hashlib.sha256(target).hexdigest(), "draft_sha256": hashlib.sha256(wrong).hexdigest(),
    }
    if with_diff:
        report["diff"] = compare_documents(parse_edid(target), parse_edid(wrong))
    display_page.replies["/api/import"] = lambda _: report
    menu.select_option(label="Add as new block")
    refusal = "requested block in the reviewed layout" if with_diff else "does not match the selected files"
    page.locator("#warning-text", has_text=refusal).wait_for()
    assert not page.locator("#download-cru-file").count() and expert.current(page) == target
    assert not display_page.bodies("/api/write")


def _release_stale_copy(screen, reply):
    page = screen.page
    before = page.evaluate(_SNAPSHOT)
    warning = page.locator("#warning-text").text_content()
    if reply == "rejected":
        screen.failures["/api/import"] = (409, {"error": "The previous copy was rejected."})
    elif reply == "malformed":
        screen.replies["/api/import"] = lambda _: {"can_activate": True}
    with page.expect_response("**/api/import") as response:
        screen.release()
    assert response.value.status == (409 if reply == "rejected" else 200)
    response.value.finished()
    assert page.locator("#modal-root").is_hidden()
    expected_warning = warning or (
        "An earlier request was cancelled because the display or edits changed. Review again if needed."
    )
    assert page.locator("#warning-text").text_content() == expected_warning
    assert page.evaluate(_SNAPSHOT) == before and not screen.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("changed", ["clipboard", "display"])
@pytest.mark.parametrize("reply", ["success", "rejected"])
def test_exact_block_download_expires_with_its_clipboard_or_target(display_page, changed, reply):
    page, menu = _clipboard(display_page, _edid(_LOCAL))
    display_page.delay.add("/api/import")
    with page.expect_request("**/api/import"):
        menu.select_option(index=2)
    if changed == "display":
        page.evaluate("name => EDIDWIZ.workspace.loadConnector(name)", browser_workspace.ALT)
    else:
        page.get_by_role("button", name="Clear copy", exact=True).click()
        assert not menu.count()
    _release_stale_copy(display_page, reply)


def _choose_resolution_file(page, fmt, content):
    _open_export_cru(page)
    with page.expect_file_chooser() as picker:
        page.get_by_role("button", name="CRU file copy…", exact=True).click()
    picker.value.set_files({"name": f"donor.{fmt}", "mimeType": "application/octet-stream", "buffer": content})


@pytest.mark.e2e
@pytest.mark.parametrize("fmt", ["bin", "dat", "inf"])
def test_partial_donor_keeps_working_identity_and_preserves_physical_slots(display_page, fmt):
    target = _edid(_LOCAL, _VTB)
    donor = _established(_edid(_FOREIGN, _VTB, foreign=True), "20 00 00")
    base = _established(target, "20 00 00")[:128]
    if fmt == "bin":
        source = donor[:256]
        expected, default = base + _FOREIGN, 2
        resolved = expected + _VTB
    else:
        source = _rows(fmt, donor, 0, 2)
        expected, default = base + bytes(128) + _VTB, 1
        resolved = base + _LOCAL + _VTB
    _set_device(display_page, target)
    page = expert.start(display_page, target, live=True)
    before = page.evaluate(_SNAPSHOT)
    _choose_resolution_file(page, fmt, source)
    save = page.locator("#download-cru-file")
    save.wait_for()
    body = page.locator("#modal-body")
    text = body.inner_text()
    assert "declares 2 extensions" in text and "the supplied extensions" in text
    assert f"Copied blocks · {3 - default}" in text and f"Default blocks · {default}" in text
    assert "Resolve defaults" in text and not body.locator(".diff-byte-pane").count()
    for raw in (target, source, expected):
        assert hashlib.sha256(raw).hexdigest() in text
    with page.expect_download() as download:
        save.click()
    result = download.value.path().read_bytes()
    assert download.value.suggested_filename == "edid-cru-copy-draft.bin" and result == expected
    assert interchange.resolve_defaults(target, result) == (resolved, (default,))
    assert page.evaluate(_SNAPSHOT) == before and page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("offset", [8, 20, 22, 23, 24, 25])
def test_partial_donor_refuses_a_foreign_base_even_with_a_matching_digest(display_page, offset):
    target = _edid(_LOCAL, _VTB)
    donor = _edid(_FOREIGN, _VTB, foreign=True)[:256]
    page = expert.start(display_page, target)
    base = bytearray(target[:127])
    base[offset] ^= 2 if offset == 24 else 1
    altered = _block(bytes(base)) + _FOREIGN
    display_page.replies["/api/import"] = lambda _: {
        "can_activate": False, "draft_hex": altered.hex(), "copied_blocks": [1],
        "default_extensions": [2], "declared_count": 2, "complete": False,
        "input_sha256": hashlib.sha256(donor).hexdigest(), "target_sha256": hashlib.sha256(target).hexdigest(),
        "draft_sha256": hashlib.sha256(altered).hexdigest(),
    }
    _choose_resolution_file(page, "bin", donor)
    page.locator("#warning-text", has_text="does not match the working display").wait_for()
    assert not page.locator("#download-cru-file").count() and expert.current(page) == target
    assert not display_page.bodies("/api/write")


def _choose_indexed(page, fmt, rows):
    _open_export_cru(page)
    with page.expect_file_chooser() as picker:
        page.locator("#cru-indexed-file-copy").click()
    picker.value.set_files({"name": f"blocks.{fmt}", "mimeType": "text/plain", "buffer": rows})


@pytest.mark.e2e
@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_indexed_file_copy_keeps_donor_address_and_resolves_the_omitted_slot_later(display_page, fmt):
    target = _edid(_LOCAL, _VTB)
    expected = _edid(_FOREIGN, _VTB, _cta("41 13"))
    rows = _rows(fmt, expected, 1, 3)
    partial = expected[:256] + bytes(128) + expected[384:]
    _set_device(display_page, target)
    page = expert.start(display_page, target, live=True)
    before = page.evaluate(_SNAPSHOT)
    _choose_indexed(page, fmt, rows)
    save = page.locator("#download-cru-file")
    save.wait_for()
    text = page.locator("#modal-body").inner_text()
    assert "Copied blocks · 1, 3" in text and "Default blocks · 2" in text
    assert "HDMI physical address" in text and "Resolve defaults" in text
    for raw in (target, rows, partial):
        assert hashlib.sha256(raw).hexdigest() in text
    with page.expect_download() as download:
        save.click()
    wire = download.value.path().read_bytes()
    assert download.value.suggested_filename == "edid-cru-indexed-draft.bin" and wire == partial
    assert interchange.resolve_defaults(target, wire) == (expected, (2,))
    assert page.evaluate(_SNAPSHOT) == before and page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("complete", [True, False])
def test_indexed_file_copy_distinguishes_hdmi_count_from_all_default_dat(display_page, complete):
    target = _edid(_LOCAL, _VTB)
    donor = _edid(_cta("e2 78 02 65 03 0c 00 20 00"), _VTB, count=1) if complete else _edid(bytes(128), bytes(128))
    page = expert.start(display_page, target)
    _choose_indexed(page, "dat", _rows("dat", donor, 1, 2))
    save = page.locator("#download-cru-file")
    save.wait_for()
    body = page.locator("#modal-body")
    assert "declares 2 extensions" in body.inner_text()
    assert body.locator(".diff-byte-pane").count() == int(complete)
    if not complete:
        assert "Copied blocks · None" in body.inner_text() and "Default blocks · 1, 2" in body.inner_text()
    with page.expect_download() as download:
        save.click()
    assert download.value.path().read_bytes() == (donor if complete else target[:128])
    assert expert.current(page) == target and not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_indexed_file_copy_refuses_a_filled_default_even_with_a_matching_digest(display_page):
    target = _edid(_LOCAL, _VTB)
    filled = _edid(_FOREIGN, _VTB, _cta("41 13"))
    rows = _rows("inf", filled, 1, 3)
    page = expert.start(display_page, target)
    display_page.replies["/api/import"] = lambda _: {
        "can_activate": False, "draft_hex": filled.hex(), "copied_blocks": [1, 3],
        "default_extensions": [2], "declared_count": 3, "complete": False,
        "input_sha256": hashlib.sha256(rows).hexdigest(), "target_sha256": hashlib.sha256(target).hexdigest(),
        "draft_sha256": hashlib.sha256(filled).hexdigest(),
    }
    _choose_indexed(page, "inf", rows)
    page.locator("#warning-text", has_text="unexpected bytes").wait_for()
    assert not page.locator("#download-cru-file").count() and expert.current(page) == target
    assert not display_page.bodies("/api/write")


def _copied_set(screen, donor, target):
    page = expert.start(screen, donor)
    _open_import_menu(page)
    page.locator("#copy-resolution-set").click()
    _set_device(screen, target)
    screen.read()
    page.wait_for_function("x => EDIDWIZ.workspace.snapshot()?.data.edid_hex === x", arg=target.hex())
    return page


@pytest.mark.e2e
def test_resolution_clipboard_file_uses_frozen_edid_and_ignores_paste_filter(display_page):
    donor = _established(_edid(_FOREIGN, foreign=True), "d0 30 55")
    target = _edid(_LOCAL)
    expected = _established(_edid(_FOREIGN), "d0 30 55")
    page = _copied_set(display_page, donor, target)
    page.get_by_label("Pasted established timings").select_option("cru")
    before = page.evaluate(_SNAPSHOT)
    count = len(display_page.bodies("/api/modify"))
    _open_export_cru(page)
    page.locator("#cru-clipboard-file-copy").click()
    save = page.locator("#download-cru-file")
    save.wait_for()
    text = page.locator("#modal-body").inner_text()
    assert "EDID bytes saved when you copied" in text and "HDMI physical address" in text
    for raw in (donor, target, expected):
        assert hashlib.sha256(raw).hexdigest() in text
    with page.expect_download() as download:
        save.click()
    assert download.value.suggested_filename == "edid-cru-copy-draft.bin"
    assert download.value.path().read_bytes() == expected
    assert page.evaluate(_SNAPSHOT) == before and page.evaluate("EDIDWIZ.workspace.readyForDevice()")
    assert all(not body["modifications"] for body in display_page.bodies("/api/modify")[count:])
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("reply", ["success", "rejected", "malformed"])
def test_resolution_clipboard_file_expires_when_cleared_during_review(display_page, reply):
    page = _copied_set(display_page, _edid(_FOREIGN, foreign=True), _edid(_LOCAL))
    display_page.delay.add("/api/import")
    _open_export_cru(page)
    with page.expect_request("**/api/import"):
        page.locator("#cru-clipboard-file-copy").click()
    page.locator("#clear-resolution-set").click()
    assert not page.locator("#cru-clipboard-file-copy").count()
    _release_stale_copy(display_page, reply)
