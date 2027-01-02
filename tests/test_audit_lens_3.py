"""End-to-end user choices, reviewed bytes and destination ownership on isolated fixtures."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from edid_wizard import cli
from edid_wizard import modifier as mod
from edid_wizard.layout import checksum_block
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_guided_browser as guide
from tests import test_organizer_browser as expert
from tests import test_web_workspace as forms
from tests import test_wizards_browser as wizard
from tests.persist_lab import DISPLAY, PORT

browser = browser_workspace.browser
display_page = browser_workspace.display_page
ALT = browser_workspace.ALT


def _small(*extensions: bytes) -> bytes:
    base = bytearray(DISPLAY[:128])
    base[126] = len(extensions)
    return checksum_block(base) + b"".join(extensions)


def _cta(records: bytes = b"") -> bytes:
    return checksum_block((bytes([2, 3, 4 + len(records), 0]) + records).ljust(128, b"\0"))


def _file(path: Path, data: bytes = DISPLAY) -> str:
    path.write_bytes(data)
    return str(path)


def _json(capsys, *args: str, valid: bool = True, expected_code: int | None = None) -> dict:
    code = cli.main([*args, "--json"])
    captured = capsys.readouterr()
    expected = (0 if valid else 1) if expected_code is None else expected_code
    assert code == expected, captured
    return json.loads(captured.out)


@pytest.fixture
def client():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    return authenticated_client(create_app())


def _modify(client, raw: bytes, kind: str, **params):
    return client.post("/api/modify", json={
        "edid_hex": raw.hex(), "modifications": [{"type": kind, "params": params}],
    })


def test_cli_byte_identity_and_structured_names(tmp_path, capsys, lg_g4):
    source = _file(tmp_path / "source.bin")
    assert _json(capsys, "diff", source, source)["identical"]
    for changed, offsets in [
        (mod.set_hdr_static(lg_g4, metadata_type1=False), [352, 383]),
        (mod.set_displayid_timing(lg_g4, 0, h_front_porch=49), [400, 510]),
    ]:
        target = _file(tmp_path / "target.bin", changed.raw)
        result = _json(capsys, "diff", source, target)
        assert not result["identical"]
        assert [int(row["offset"], 16) for row in result["byte_changes"]] == offsets
        assert cli.main(["diff", source, target]) == 0
        message = capsys.readouterr().out.strip()
        assert message and "identical" not in message
    names = ["A -> B", "C: D -> E"]
    files = [_file(tmp_path / f"name{i}.bin", mod.set_monitor_name(lg_g4, name).raw) for i, name in enumerate(names)]
    [change] = _json(capsys, "diff", *files)["field_diffs"]
    assert [change["original"], change["modified"]] == names
    a = _file(tmp_path / "a.bin", _small())
    b = _file(tmp_path / "b.bin", _small(_cta()))
    for pair in ((a, b), (b, a)):
        assert _json(capsys, "diff", *pair)["total_byte_changes"] == 130
    missing = _json(capsys, "validate", str(tmp_path / "absent.bin"), valid=False)
    assert missing["issues"] and not missing["ok"]


def test_cli_rejects_malformed_recognized_extensions(tmp_path, capsys):
    bad_cta = checksum_block(b"\x02\x03\x03".ljust(128, b"\0"))
    bad_did = bytearray(DISPLAY[-128:])
    bad_did[3] ^= 1
    for case in (_small(bad_cta), _small(_cta(), bad_cta), _small(checksum_block(bad_did))):
        assert all(sum(case[i:i + 128]) % 256 == 0 for i in range(0, len(case), 128))
        path = _file(tmp_path / "bad.bin", case)
        result = _json(capsys, "validate", path, valid=False)
        assert not result["ok"] and result["issues"]
    assert _json(capsys, "validate", _file(tmp_path / "valid.bin"))["ok"]


@pytest.mark.parametrize(("raw", "options", "kind", "params", "valid"), [
    (DISPLAY[:128], ["--serial", "123"], "set_serial_number", {"serial": 123}, False),
    (DISPLAY, ["--vrr-min", "48", "--vrr-max", "48"], "set_vrr_range", {"min_hz": 48, "max_hz": 48}, False),
    (DISPLAY, ["--tmds-rate", "100"], "set_max_tmds_character_rate", {"rate_mhz": 100}, False),
    (DISPLAY, ["--vrr-min", "48", "--vrr-max", "120"], "set_vrr_range", {"min_hz": 48, "max_hz": 120}, True),
], ids=["absent-extensions", "collapsed-range", "tmds-conflict", "narrowed-range"])
def test_cli_and_signed_web_exports_agree(tmp_path, capsys, client, raw, options, kind, params, valid):
    from tests.web_helpers import delivery

    path = _file(tmp_path / "input.bin", raw)
    out = tmp_path / "output.bin"
    command = ["modify", path, *options, "--confirm", "-o", str(out)]
    if not valid:
        command += ["--backup", "--backup-dir", str(tmp_path / "backups")]
    result = _json(capsys, *command, valid=valid, expected_code=0 if valid else 65)
    assert Path(path).read_bytes() == raw
    assert out.exists() == valid and not (tmp_path / "backups").exists()
    reviewed = _modify(client, raw, kind, **params)
    if not valid:
        assert result.get("error")
        if reviewed.status_code == 400:
            assert reviewed.json["error"] and "edid_hex" not in reviewed.json
            return
        assert reviewed.status_code == 200 and not reviewed.json["review"]["valid_export"]
        rejected = client.post("/api/export", json=delivery(reviewed.json, raw.hex()))
        assert rejected.status_code == 400 and rejected.json["error"]
        return
    assert result["written"] and reviewed.status_code == 200
    exported = client.post("/api/export", json=delivery(reviewed.json, raw.hex()))
    assert exported.status_code == 200
    assert exported.data == out.read_bytes() == bytes.fromhex(reviewed.json["edid_hex"])
    assert _json(capsys, "validate", str(out))["ok"]


@pytest.mark.parametrize("case", ["full", "sparse", "audio", "displayid"])
def test_replacement_flags_use_input_positions_in_either_order(tmp_path, capsys, lg_g4, case):
    if case == "audio":
        remove, add = ["--remove-audio", "0"], ["--add-audio", "1", "2", "48", "--bit-depths", "16"]
    elif case == "displayid":
        remove = ["--remove-dtd", "1", "--target", "displayid", "--extension", "3"]
        add = ["--add-resolution", "1920x1080@60", "--target", "displayid", "--extension", "3"]
    else:
        if case == "sparse":
            lg_g4 = mod.remove_detailed_timing(lg_g4, 0)
        remove = ["--remove-dtd", "0" if case == "sparse" else "1"]
        add = ["--add-resolution", "1920x1080@60"]
    src = _file(tmp_path / "source.bin", lg_g4.raw)
    for i, flags in enumerate(((remove + add), (add + remove))):
        out = tmp_path / f"combined{i}.bin"
        _json(capsys, "modify", src, *flags, "-o", str(out), "--draft", "--confirm")
        edited = parse_edid(out.read_bytes())
        assert edited.raw != lg_g4.raw and edited.raw == (tmp_path / "combined0.bin").read_bytes()
        if case == "audio":
            assert edited.cta.audio_data_block[-1].max_channels == 2
            assert edited.cta.audio_data_block[-1].bit_depths == [16]
            assert len(edited.cta.audio_data_block) == len(lg_g4.cta.audio_data_block)
            assert edited.raw[:256] == lg_g4.raw[:256] and edited.raw[384:] == lg_g4.raw[384:]
        elif case == "displayid":
            new = edited.displayid.timings
            assert len(new) == 3
            # The retained third row moves to slot two, without changing its 20-byte payload.
            assert edited.raw[392:432] == DISPLAY[392:412] + DISPLAY[432:452]
            assert (new[-1].h_active, new[-1].v_active) == (1920, 1080)
            assert edited.raw[:384] == lg_g4.raw[:384]
        else:
            row = edited.base.detailed_timings[-1]
            assert (row.h_active, row.v_active) == (1920, 1080)
            assert len(edited.base.detailed_timings) == len(lg_g4.base.detailed_timings)
            start = 54 if case == "sparse" else 72
            for section in (slice(0, start), slice(start + 18, 127), slice(128, None)):
                assert edited.raw[section] == lg_g4.raw[section]


def test_different_timing_lists_use_explicit_plan_order(tmp_path, capsys, lg_g4):
    path = _file(tmp_path / "input.bin")
    target = tmp_path / "out.bin"
    plan = tmp_path / "edits.json"
    plan.write_text(json.dumps([
        {"type": "remove_detailed_timing", "params": {"target": "base", "index": 1}},
        {"type": "program_timing", "extension": 3, "params": {
            "width": 1920, "height": 1080, "refresh_hz": 60, "target": "displayid",
        }},
    ]))
    _json(capsys, "modify", path, "-o", str(target), "--plan", str(plan), "--draft", "--confirm")
    changed = parse_edid(target.read_bytes())
    assert changed.base.detailed_timings == lg_g4.base.detailed_timings[:1]
    assert changed.displayid.timings[:-1] == lg_g4.displayid.timings
    assert changed.displayid.timings[-1].h_active == 1920
    assert changed.raw[128:384] == DISPLAY[128:384]


@pytest.mark.parametrize("flags", [
    ["--target", "base", "--remove-dtd", "1", "--target", "displayid", "--extension", "3"],
    ["--target", "displayid", "--extension", "2", "--remove-dtd", "1", "--extension", "3"],
])
def test_conflicting_locations_cannot_redirect_an_earlier_removal(tmp_path, capsys, flags):
    source = _file(tmp_path / "source.bin")
    target = tmp_path / "target.bin"
    with pytest.raises(SystemExit) as refusal:
        cli.main(["modify", source, *flags, "--add-resolution", "1920x1080@60",
                  "-o", str(target), "--confirm", "--draft"])
    assert refusal.value.code == 2 and "--plan" in capsys.readouterr().err
    assert not target.exists() and Path(source).read_bytes() == DISPLAY


def test_last_required_base_timing_still_rejects_invalid_removal(tmp_path, capsys, lg_g4):
    raw = mod.remove_detailed_timing(lg_g4, 0).raw
    source = _file(tmp_path / "input.bin", raw)
    target = tmp_path / "out.bin"
    for flags in (["0"], ["1", "--add-resolution", "1920x1080@60"], ["0", "--add-resolution", "bad"]):
        result = _json(
            capsys, "modify", source, "--remove-dtd", *flags, "-o", str(target),
            "--confirm", valid=False, expected_code=65,
        )
        assert result["error"] and not target.exists() and Path(source).read_bytes() == raw


def test_mixed_cli_preview_preserves_exact_values_and_limit_warning(tmp_path, capsys):
    path = _file(tmp_path / "original.bin")
    out = tmp_path / "target.bin"
    changes = ["--gamma", "2.21", "--serial", "1234", "--hdr-metadata-type1", "off"]
    preview = ["modify", path, "-o", str(out), "--dry-run"]
    assert cli.main([*preview, *changes]) == 0
    text = capsys.readouterr().out
    assert "2.21" in text and "1234" in text and "Metadata Type 1" in text and "False" in text
    assert cli.main([*preview, "--frl-rate", "6", "--vrr-min", "45", "--draft"]) == 0
    warning = capsys.readouterr().out
    assert "FRL" in warning and "5" in warning and "6" in warning and "exceed" in warning.lower()
    assert not out.exists()


def test_extended_audio_and_profile_match_cli_and_http(tmp_path, capsys, client):
    raw = _small(_cta())
    path = _file(tmp_path / "source.bin", raw)
    target = tmp_path / "extended.bin"
    args = ["modify", path, "-o", str(target), "--add-audio", "15", "2", "48",
            "--format-code-extension", "4", "--confirm", "--draft", "--profile"]
    reserved = _json(capsys, *args, "1", valid=False, expected_code=65)
    assert "Reserved" in reserved["error"] and not target.exists()
    assert _modify(client, raw, "add_audio_format", format_code=15, channels=2, sample_rates_khz=[48],
                   format_code_extension=4, profile=1).status_code == 400
    assert _json(capsys, *args, "2")["written"]
    reviewed = _modify(client, raw, "add_audio_format", format_code=15, channels=2, sample_rates_khz=[48],
                       format_code_extension=4, profile=2)
    assert reviewed.status_code == 200
    assert target.read_bytes() == bytes.fromhex(reviewed.json["edid_hex"])
    assert target.read_bytes()[132:136] == bytes.fromhex("23 79 04 22")


def test_web_strict_types_and_invalid_envelopes(client):
    raw = _small(_cta(b"\x41\x10"))
    for kind, params in [
        ("add_video_mode", {"vic": 4, "native": "false"}),
        ("add_video_mode", {"vic": 4.5, "native": False}),
        ("set_base_features", {"digital_bit_depth": True}),
        ("set_base_features", {"digital_bit_dept": 1}),
    ]:
        failed = _modify(client, raw, kind, **params)
        assert failed.status_code == 400 and failed.json["error"] and not failed.json["committed"]
    ok = _modify(client, raw, "add_video_mode", vic=4, native=False)
    assert ok.status_code == 200 and bytes.fromhex(ok.json["edid_hex"])[132:135] == b"\x42\x10\x04"
    for route, values in [
        ("parse", {"edid_hex": 123}),
        ("modify", {"edid_hex": 123, "modifications": []}),
        ("diff", {"original_hex": raw.hex(), "modified_hex": 123}),
        ("export", {"edid_hex": 123}),
    ]:
        for malformed in ([values], values):
            error = client.post("/api/" + route, json=malformed)
            assert error.status_code == 400 and error.json["error"]


def _apply_review(page):
    page.locator("#diff-apply-btn").click()
    page.locator("#modal-footer #diff-apply-btn").wait_for(state="detached")


def _binary(page) -> bytes:
    export_btn = page.locator("#mod-export-btn")
    if not export_btn.is_visible():
        page.locator("#header-file-menu > summary").click()
    export_btn.click()
    with page.expect_download() as download:
        page.locator("#export-download").click()
    return download.value.path().read_bytes()


def _open_more_menu(page):
    if not page.locator("#record-btn").is_visible():
        page.locator("#header-more-menu > summary").click()


@pytest.mark.e2e
class TestDocumentControls:
    def test_switch_clears_pending_rows_and_reset_does_not_reparse(self, display_page):
        screen = display_page
        page = expert.start(screen)
        expert.view(page, "extensions")
        page.locator("#organizer .ew-block-link").filter(has_text="DisplayID").first.click()
        source = forms.compact()
        if not page.locator("#file-label").is_visible():
            page.locator("#header-file-menu > summary").click()
        with page.expect_file_chooser() as picker:
            page.locator("#file-label").click()
        picker.value.set_files({
            "name": "small.bin", "mimeType": "application/octet-stream", "buffer": source,
        })
        if page.locator("#replace-document").is_visible():
            page.locator("#replace-document").click()
        page.locator("#status-loaded", has_text="128 bytes").wait_for(state="attached")
        expert.view(page, "timings")
        assert "DisplayID" not in page.get_by_label("Resolution block", exact=True).inner_text()
        assert "No declared limits" in page.locator('#organizer [data-prop="range"]').inner_text()
        assert _binary(page) == source
        assert all(not body["modifications"] for body in screen.bodies("/api/modify"))
        forms.apply_field(page, "model-code", "123")
        assert "Model 123" in page.locator('#organizer [data-prop="identity"]').inner_text()
        screen.failures["/api/parse"] = (400, {"error": "Simulated parse failure"})
        page.locator("#mod-reset-btn").click()
        page.locator("#modal-footer").get_by_text("Reset", exact=True).click()
        page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
        assert "Model 33485" in page.locator('#organizer [data-prop="identity"]').inner_text()
        assert _binary(page) == source
        assert len(screen.bodies("/api/parse")) == 2

    def test_delivery_routes_use_the_applied_export_bytes(self, display_page):
        screen = display_page
        guide._installer(screen)
        page = expert.start(screen, live=True)
        assert page.locator("#mod-write-btn").is_disabled()
        assert page.locator("#mod-persist-btn").is_disabled()
        assert not screen.bodies("/api/write") and not screen.bodies(guide.PERSIST)
        forms.apply_field(page, "gamma", "2.3")
        saved = _binary(page)
        assert saved != DISPLAY and expert.current(page) == saved
        page.locator("#mod-persist-btn").click()
        page.locator("#persist-check").click()
        page.locator("#persist-confirm").wait_for()
        page.keyboard.press("Escape")
        page.locator("#guided-feedback").wait_for(state="hidden")
        page.locator("#mod-write-btn").click()
        page.locator("#start-display-trial").click()
        page.locator("#trial-dialog[open]").wait_for()
        install, = screen.bodies(guide.PERSIST)
        write, = screen.bodies("/api/write")
        assert install["dry_run"] and install["connector"] == write["connector"] == PORT
        assert install["edid_hex"] == write["edid_hex"] == saved.hex()
        assert install["original_hex"] == write["original_hex"] == DISPLAY.hex()
        page.locator("#trial-dialog [data-decision=undo]").click()
        page.locator("#trial-dialog [role=status]", has_text="restored").wait_for()

    def test_standard_timing_can_be_added_and_retained_across_editors(self, display_page):
        page = expert.start(display_page)
        expert.view(page, "timings")
        expert.control(page, "set_standard_timings").first.click()
        d = expert.dialog(page)
        d.get_by_role("button", name="+ Add row", exact=True).click()
        row = d.locator(".ew-data-row").last
        row.locator('[data-field="h_active"]').fill("256")
        row.locator('[data-field="aspect_ratio"]').select_option("16:9")
        row.locator('[data-field="refresh_rate"]').fill("60")
        text = expert.review(page)
        assert "256" in text and "16:9" in text and "[object Object]" not in text
        expert.accept(page, draft=True)
        assert expert.current(page)[50:54] == b"\x01\xc0\x01\x01"
        expert.control(page, "set_standard_timings").first.click()
        expert.set_field(page, "refresh_rate", "61")
        assert "[object Object]" not in expert.review(page)
        expert.accept(page, draft=True)
        assert expert.current(page)[50:54] == b"\x01\xc0\x01\x01"
        assert expert.current(page)[39] & 63 == 1

    def test_zero_pair_clears_image_size_without_an_unrelated_patch(self, display_page):
        page = expert.start(display_page)
        page.get_by_label("More…", exact=True).first.select_option(label="Edit wire fields")
        expert.set_field(page, "h_image_size_mm", 0)
        expert.dialog(page).get_by_role("button", name="Review changes").click()
        expert.dialog(page).locator(".ew-error", has_text="both image dimensions").wait_for()
        assert expert.current(page) == DISPLAY
        expert.set_field(page, "v_image_size_mm", 0)
        summary = expert.review(page)
        assert "H image size (mm)" in summary and "V image size (mm)" in summary
        (op,) = display_page.bodies("/api/modify")[-1]["modifications"]
        assert op == {"type": "set_detailed_timing", "params": {
            "target": "base", "index": 0, "h_image_size_mm": 0, "v_image_size_mm": 0,
        }}
        expert.accept(page)
        result = expert.current(page)
        assert result[66:69] == bytes(3)
        assert result[:66] == DISPLAY[:66] and result[69:127] == DISPLAY[69:127] and result[128:] == DISPLAY[128:]

    def test_final_video_removal_still_allows_old_and_extended_vics(self, display_page):
        source = _small(_cta(b"\x41\x10"))
        page = expert.start(display_page, source)
        expert.view(page, "extensions")
        video = page.locator("#organizer .ew-record").filter(has_text="TV resolutions").first
        video.locator("summary").first.click()
        expert.control(page, "remove_video_mode").first.click()
        expert.review(page, direct=True)
        expert.accept(page)
        assert not page.locator("#organizer .ew-record").filter(has_text="TV resolutions").count()
        assert not expert.control(page, "remove_video_mode").count()
        for vic in (16, 219):
            expert.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Add video mode")
            d = expert.dialog(page)
            d.locator('[data-field="vic"]').select_option(str(vic))
            native = d.locator('[data-field="native"]')
            assert native.is_disabled() == (vic == 219)
            expert.review(page)
            expert.accept(page, draft=(vic == 219))
            if vic == 16:
                assert expert.current(page) == source
        assert expert.current(page)[132:135] == b"\x42\x10\xdb"

    def test_checkbox_log_records_directions_once_and_keeps_data_local(self, display_page):
        page = expert.start(display_page)
        _open_more_menu(page)
        record = page.locator("#record-btn")
        assert "checkbox states" in record.get_attribute("title")
        record.click()
        assert "checkbox states" in page.locator("#status-text").text_content()
        expert.view(page, "extensions")
        page.locator("#organizer .ew-block-link").filter(has_text="CTA").first.click()
        page.locator("#organizer .ew-record").filter(has_text="HDMI Forum capabilities").first.get_by_role(
            "button", name="Edit", exact=True
        ).click()
        allm = expert.dialog(page).locator('[data-field="allm"]')
        for state in (False, True):
            allm.set_checked(state)
        expert.dismiss(page)
        expert.view(page, "timings")
        page.get_by_label("Resolution block", exact=True).select_option("0")
        page.locator('#organizer [data-prop="identity"] select').select_option(label="Numeric serial")
        serial = expert.dialog(page).locator('[data-field="serial"]')
        serial.fill("3917286045")
        serial.blur()
        expert.dismiss(page)
        _open_more_menu(page)
        record.click()
        with page.expect_download() as download:
            browser_workspace.open_header_menu_item(page, "#record-download-btn")
        raw = download.value.path().read_bytes()
        assert b"3917286045" not in raw
        log = json.loads(raw)
        serial_events = [row for row in log["events"] if row.get("kind") == "change" and "checked" not in row]
        assert serial_events and all(set(row) == {"elapsed_ms", "kind", "control"} for row in serial_events)
        events = [row for row in log["events"] if row.get("kind") == "change" and "checked" in row]
        assert [row["checked"] for row in events] == [False, True]
        assert not display_page.bodies("/api/_trace")

    def test_copy_from_file_preserves_local_identity_and_review(self, display_page, lg_g4):
        screen = display_page
        page = expert.start(screen, live=True)
        donor = mod.set_model_code(lg_g4, 88)
        donor = mod.set_hdmi_physical_address(donor, "2.0.0.0")
        donor = mod.program_timing(donor, 2560, 1440, 100, target="displayid")
        import_menu = page.locator("#organizer details.ew-menu").filter(
            has=page.locator("summary", has_text="Import / Copy / Plan…")
        ).first
        import_menu.locator("> summary").click()
        expert.control(page, "copy_resolutions").click()
        expert.dialog(page).locator('input[type="file"]').set_input_files({
            "name": "donor.bin", "mimeType": "application/octet-stream", "buffer": donor.raw,
        })
        summary = expert.review(page)
        assert expert.current(page) == DISPLAY
        expert.accept(page)
        copied = expert.current(page)
        assert hashlib.sha256(copied).hexdigest() in summary
        assert copied[:384] == DISPLAY[:384] and copied[384:] == donor.raw[384:]
        assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == DISPLAY.hex()
        assert page.evaluate("EDIDWIZ.workspace.snapshot().origin.connector") == PORT
        assert not screen.bodies("/api/write") and not screen.bodies(guide.PERSIST)

    def test_cross_list_paste_reviews_converted_timing_and_preserves_source(self, display_page, lg_g4):
        page = expert.start(display_page)
        page.get_by_label("More…", exact=True).first.select_option(label="Copy")
        expert.select_did(page)
        page.get_by_role("button", name="Paste", exact=True).click()
        assert "copied geometry" in expert.dialog(page).inner_text()
        summary = expert.review(page)
        assert "Block 3" in summary
        expert.accept(page)
        result = parse_edid(expert.current(page))
        assert result.raw[:384] == DISPLAY[:384]
        assert hashlib.sha256(result.raw).hexdigest() in summary
        assert result.displayid.timings[:-1] == lg_g4.displayid.timings
        old, new = lg_g4.base.detailed_timings[0], result.displayid.timings[-1]
        for key in ("pixel_clock_khz", "h_active", "v_active", "h_front_porch", "v_front_porch",
                    "h_sync_width", "v_sync_width", "h_sync_positive", "v_sync_positive", "interlaced"):
            assert getattr(old, key) == getattr(new, key)


@pytest.mark.e2e
class TestGuidedControls:
    def test_failed_read_cannot_reopen_old_document_or_edit_old_display(self, display_page, lg_g4):
        screen, page = display_page, display_page.page
        screen.read(PORT)
        page.locator("#guided-connector-select").select_option(ALT)
        assert page.locator("#guided-source-section").is_visible()
        screen.devices[ALT] = b""
        page.locator("#guided-read-btn").click()
        page.locator("#guided-step1-error").wait_for()
        page.locator("#guided-feedback").wait_for(state="hidden")
        assert not page.locator("#hex-viewer [data-offset]").count()
        assert page.locator('[data-wizard-id="cap_refresh"]').is_disabled()
        assert page.locator("#guided-persist-btn").is_disabled()
        page.evaluate("window.launchWizard('cap_refresh')")
        assert page.locator("#guided-inline-panel").is_hidden()
        assert not screen.bodies("/api/modify") and not screen.bodies(guide.PERSIST)
        second = mod.set_model_code(lg_g4, 88).raw
        screen.devices[ALT] = second
        page.evaluate("EDIDWIZ.workspace.refreshConnectors(true)")
        page.locator("#guided-read-btn").click()
        page.locator('[data-wizard-id="cap_refresh"]').click()
        page.locator("#wiz-max-hz").fill("120")
        page.locator("#guided-inline-apply:enabled").wait_for()
        page.locator("#guided-inline-apply").click()
        page.locator("#guided-inline-panel").wait_for(state="hidden")
        (request,) = screen.bodies("/api/modify")
        assert request["origin"]["connector"] == ALT
        assert request["original_hex"] == request["edid_hex"] == second.hex()
        result = parse_edid(expert.current(page))
        assert result.base.model_code == 88
        assert result.base.display_range_limits.max_v_rate_hz == 120
        assert result.cta.amd_vsdb.max_refresh_rate_hz == result.cta.hf_vsdb.vrr_max_hz == 120
        assert not result.displayid.timings
        assert not screen.bodies(guide.PERSIST) and not screen.bodies("/api/write")

    @pytest.mark.parametrize("remove", [False, True])
    def test_recovery_uses_a_separate_installation_selector(self, display_page, remove):
        screen = display_page
        guide._installer(screen)
        second_id = "ba" * 16
        screen.status[ALT] = guide._record(installation_id=second_id)
        page = guide._edit(screen)
        page.locator("#guided-persist-btn").click()
        page.locator("#persist-mode").select_option("oneshot")
        page.locator("#persist-check").click()
        page.locator("#persist-confirm").click()
        page.locator("#modal-title", has_text="Installed for " + PORT).wait_for()
        page.keyboard.press("Escape")
        page.locator("#guided-feedback").wait_for(state="hidden")
        page.locator("#status-manage-btn").click()
        page.locator("#installations-dialog[open]").wait_for()
        recovery = page.locator("#guided-recovery-select")
        assert recovery.input_value() == PORT
        page.locator("#installations-dialog-close").click()
        page.locator("#guided-connector-select").select_option(ALT)
        page.locator("#status-manage-btn").click()
        page.locator("#installations-dialog[open]").wait_for()
        page.locator("#guided-confirm-btn:enabled").wait_for()
        assert recovery.input_value() == PORT and recovery.locator("option:enabled").count() == 2
        route = "/api/unpersist" if remove else "/api/confirm"
        trigger = page.locator("#guided-revert-btn" if remove else "#guided-confirm-btn")
        trigger.click()
        page.locator("#modal-title", has_text=PORT).wait_for()
        page.locator("#modal-body details.guided-tech-details > summary").click()
        assert guide.RECORD in page.locator("#modal-body").inner_text()
        page.keyboard.press("Escape")
        page.locator("#guided-feedback").wait_for(state="hidden")
        assert not screen.bodies(route)
        recovery.select_option(ALT)
        trigger.click()
        page.locator("#modal-title", has_text=ALT).wait_for()
        page.locator("#modal-body details.guided-tech-details > summary").click()
        assert second_id in page.locator("#modal-body").inner_text()

        def recover(body):
            if remove:
                del screen.status[ALT]
            else:
                screen.status[ALT]["pending_confirmation"] = False
            return {"success": True, **body}

        screen.replies[route] = recover
        page.locator("#modal-footer .mod-btn-write").click()
        page.locator("#guided-feedback").wait_for(state="hidden")
        assert screen.bodies(route) == [{"connector": ALT, "installation_id": second_id, "confirm": True}]
        assert screen.status[PORT]["pending_confirmation"]
        if remove:
            assert recovery.input_value() == "" and page.locator("#guided-revert-btn").is_disabled()

    @pytest.mark.parametrize("change", ["replaced", "removed"])
    def test_changed_installation_requires_fresh_selection(self, display_page, change):
        screen, page = display_page, display_page.page
        screen.status[PORT] = guide._record()
        screen.status[ALT] = guide._record(installation_id="af" * 16)
        page.evaluate("EDIDWIZ.statusBar.refresh()")
        page.locator("#status-manage-btn").click()
        page.locator("#installations-dialog[open]").wait_for()
        selector = page.locator("#guided-recovery-select")
        assert selector.input_value() == "" and page.locator("#guided-confirm-btn").is_disabled()
        selector.select_option(PORT)
        page.locator("#guided-revert-btn").click()
        page.locator("#modal-title", has_text=PORT).wait_for()
        if change == "replaced":
            screen.status[PORT]["installation_id"] = "a1" * 16
        else:
            del screen.status[PORT]
        page.evaluate("EDIDWIZ.statusBar.refresh()")
        page.locator("#modal-footer .mod-btn-write").click()
        page.locator("#warning-text", has_text="changed").wait_for()
        assert not screen.bodies("/api/unpersist")
        assert selector.input_value() == "" and page.locator("#guided-revert-btn").is_disabled()
        page.evaluate("EDIDWIZ.statusBar.refresh()")
        assert selector.input_value() == "" and page.locator("#guided-confirm-btn").is_disabled()
        selector.select_option(ALT)
        page.locator("#guided-confirm-btn").click()
        page.locator("#modal-title", has_text=ALT).wait_for()
        page.locator("#modal-body details > summary", has_text="Technical details").click()
        assert "af" * 16 in page.locator("#modal-body").inner_text()
        page.keyboard.press("Escape")
        assert not screen.bodies("/api/confirm")

    def test_rejected_guided_upload_stays_on_source_step(self, display_page):
        screen, page = display_page, display_page.page
        screen.read()
        with page.expect_file_chooser() as chooser:
            page.locator("#guided-open-btn").click()
        chooser.value.set_files({"name": "bad.bin", "mimeType": "application/octet-stream", "buffer": b"invalid"})
        page.locator("#guided-step1-error").wait_for()
        assert page.locator("#guided-source-section").is_visible()
        assert page.locator('[data-wizard-id="cap_refresh"]').is_disabled()
        assert page.locator("#status-manage-btn").is_enabled()
        assert page.evaluate("EDIDWIZ.workspace.snapshot()") is None
        page.reload()
        page.locator("#status-manage-btn").click()
        assert page.locator("#installations-dialog[open]").is_visible()

    def test_all_five_cards_are_reachable_and_escape_dismisses_help_first(self, display_page):
        screen, page = display_page, display_page.page
        page.set_viewport_size({"width": 1366, "height": 768})
        page.locator("#guided-read-btn").click()
        cards = page.locator("#guided-home [data-wizard-id]")
        assert cards.count() == 11
        for card in cards.all():
            card.click()
            page.locator("#guided-inline-panel").wait_for(state="visible")
            page.locator("#guided-inline-cancel").click()
            page.locator("#guided-inline-panel").wait_for(state="hidden")
        page.locator('[data-wizard-id="fix-vrr-range"]').click()
        before_vrr = len(screen.bodies("/api/modify"))
        low = page.locator("#wiz-vrr-min")
        low.scroll_into_view_if_needed()
        low.blur()
        low.focus()
        tip = page.locator("#workspace-tooltip")
        tip.wait_for()
        assert "workspace-tooltip" in low.get_attribute("aria-describedby")
        page.keyboard.press("Escape")
        assert tip.is_hidden() and page.locator("#guided-inline-panel").is_visible()
        assert low.evaluate("el => el === document.activeElement")
        high = page.locator("#wiz-vrr-max")
        low.fill("40.8")
        high.fill("120.9")
        for control, corrected in ((low, "48"), (high, "120")):
            page.locator("#guided-inline-live .wiz-help, #guided-inline-error").first.wait_for()
            assert page.locator("#guided-inline-apply").is_disabled()
            assert len(screen.bodies("/api/modify")) == before_vrr
            control.fill(corrected)
        page.locator("#guided-inline-apply:enabled").wait_for()
        assert screen.bodies("/api/modify")[-1]["modifications"] == [
            {"type": "set_vrr_goal", "params": {"min_hz": 48, "max_hz": 120}},
        ]
        page.locator("#guided-inline-apply").click()
        page.locator("#guided-inline-panel").wait_for(state="hidden")
        page.locator("#guided-preview-btn").click()
        page.locator("#modal-body .diff-byte-dump").first.wait_for()
        assert screen.bodies("/api/diff")[-1] == {
            "original_hex": DISPLAY.hex(), "modified_hex": expert.current(page).hex(),
        }
        assert expert.current(page) != DISPLAY

    def test_header_and_brightness_limits_fail_before_confirmation(self, display_page):
        screen, page = display_page, display_page.page
        screen.read()
        page.locator('[data-wizard-id="fix-hdr"]').click()
        page.locator("#wiz-hdr-max_luminance").fill("700")
        average = page.locator("#wiz-hdr-max_frame_avg_luminance")
        average.fill("25")
        page.locator("#guided-inline-live", has_text="50").wait_for()
        assert page.locator("#guided-inline-apply").is_disabled()
        assert not screen.bodies("/api/modify")
        average.fill("400")
        page.locator("#wiz-hdr-min_luminance").fill("0.1")
        page.locator("#guided-inline-live", has_text="space").wait_for()
        assert page.locator("#guided-inline-apply").is_disabled()
        assert expert.current(page) == DISPLAY
        [step] = screen.bodies("/api/modify")[-1]["modifications"]
        assert step == {"type": "set_hdr_static", "extension": 2, "params": {
            "record_index": 7, "max_luminance_cd_m2": 700, "max_frame_avg_luminance_cd_m2": 400,
            "min_luminance_cd_m2": 0.1,
        }}
        page.locator("#guided-inline-cancel").click()
        if page.locator("#modal-root[open]").count():
            page.locator("#modal-footer").get_by_role("button", name="Discard", exact=True).click()
            page.locator("#modal-root").wait_for(state="hidden")
        page.locator('[data-wizard-id="custom-resolution"]').click()
        page.locator("details.wiz-advanced > summary").click()
        page.locator("#wiz-timing-list").select_option("0")
        page.locator("#wiz-timing-action").select_option("replace-1")
        page.locator(".wiz-chip").first.click()
        page.locator("#wiz-width").fill("5120")
        page.locator("#guided-inline-live .wiz-warning").wait_for()
        assert page.locator("#guided-inline-apply").is_disabled()
        assert expert.current(page) == DISPLAY

    def test_freed_base_slot_is_reusable_by_the_resolution_wizard(self, display_page):
        screen = display_page
        page = expert.start(screen)
        page.get_by_label("More…", exact=True).nth(1).select_option(label="Remove")
        expert.review(page, direct=True)
        expert.accept(page)
        assert len(parse_edid(expert.current(page)).base.detailed_timings) == 1
        browser_workspace.open_header_menu_item(page, "#wizards-btn")
        page.locator(".wiz-choice", has_text="Add or replace a resolution").click()
        page.locator("details.wiz-advanced > summary").click()
        destination = page.locator("#wiz-timing-list")
        destination.select_option("0")
        assert "1 free" in destination.locator("option:checked").inner_text()
        page.locator("#wiz-timing-action").select_option("append")
        page.locator(".wiz-chip").first.click()
        [step] = wizard._review(screen)
        assert step["params"]["target"] == "base"
        assert "slot 2" in page.locator("#wiz-review .wiz-summary").inner_text()
        wizard._commit(screen)
        out = expert.current(page)
        assert out[:72] == DISPLAY[:72] and out[90:127] == DISPLAY[90:127] and out[128:] == DISPLAY[128:]
        last = parse_edid(out).base.detailed_timings[1]
        assert (last.h_active, last.v_active) == (1920, 1080)
