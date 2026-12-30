"""Independent CTA byte vectors and isolated Expert editor workflows."""

from __future__ import annotations

import pytest

from edid_wizard.editor import edit_document, editor_catalog, review_document
from edid_wizard.interchange import export_edid
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import (
    add_audio_format,
    add_extension,
    edit_record,
    set_audio_format,
    set_colorimetry,
    set_cta_header,
    set_speaker_allocation,
)
from edid_wizard.parser import parse_edid
from tests import browser_workspace
from tests import test_organizer_browser as ui
from tests.persist_lab import DISPLAY, display_variant
from tests.test_base_extensions import _base
from tests.test_delivery import _display

browser = ui.browser
display_page = ui.display_page


def _open_details(dialog, summary_text):
    summary = dialog.locator("details:not([open]) > summary", has_text=summary_text)
    if summary.count():
        summary.first.click()


def _has_option(select_locator, name):
    return any(
        text == name or text.startswith(name + " (") or text.startswith(name + " ·")
        for text in select_locator.locator("option").all_text_contents()
    )


def _open_menu_item(page, label):
    summary = page.locator("#organizer details:not([open]) > summary", has_text="Import / Copy / Plan…")
    if summary.count():
        summary.first.click()
    page.get_by_role("button", name=label, exact=True).click()


def _source(*records):
    doc = add_extension(ui.clean(), "cta")
    for wire in records:
        doc = edit_record(doc, 1, "add", wire=bytes.fromhex(wire))
    return doc


def test_numeric_and_text_identity_use_independent_fields_and_descriptor_slots():
    source = ui.clean()
    free = edit_document(source.raw, [{"type": "remove_detailed_timing", "params": {"index": 1}}])
    result = edit_document(free.raw, [
        {"type": "set_manufacturer_id", "params": {"manufacturer_id": "ABC"}},
        {"type": "set_model_code", "params": {"model_code": 0x1234}},
        {"type": "set_serial_number", "params": {"serial": 0x12345678}},
        {"type": "set_monitor_serial", "params": {"serial": "Serial-123456", "create": True}},
        {"type": "set_monitor_name", "params": {"name": "Reference"}},
    ])
    assert result.raw[8:16] == bytes.fromhex("04 43 34 12 78 56 34 12")
    assert result.base.monitor_serial == "Serial-123456" and result.base.monitor_name == "Reference"
    assert result.base.display_range_limits == source.base.display_range_limits
    slot = next(i for i, d in enumerate(result.base.descriptors) if getattr(d, "tag", None) == 0xFF)
    removed = edit_document(result.raw, [{"type": "remove_display_descriptor", "params": {"slot": slot}}])
    assert removed.base.monitor_serial is None and removed.base.serial_number == 0x12345678
    assert removed.base.monitor_name == "Reference"
    with pytest.raises(ValueError):
        edit_document(source.raw, [{"type": "set_monitor_serial", "params": {"serial": "Full", "create": True}}])


def _colorimetry_source(embedded, profiles):
    wire = f"e3 05 80 {profiles:02x}"
    if embedded:
        doc = add_extension(ui.clean(), "displayid-2")
        return edit_record(doc, 1, "add", wire=bytes.fromhex("81 00 04 " + wire))
    return _source(wire)


@pytest.mark.parametrize("embedded", [False, True])
def test_reserved_metadata_is_an_observation_for_direct_and_embedded_records(embedded):
    source = _colorimetry_source(embedded, 15)
    review = review_document(source.raw, source.raw)
    assert any("CTA-861.7 reserves" in warning for warning in review["existing_warnings"])
    assert review["valid_export"] and review["can_activate"]
    step = {"type": "set_colorimetry", "extension": 1, "params": dict.fromkeys(("md1", "md2", "md3"), False)}
    if embedded:
        step["collection"] = 0
    fixed = edit_document(source.raw, [step])
    assert bytes.fromhex("e3 05 80 01") in fixed.raw
    assert not any("CTA-861.7 reserves" in w for w in review_document(source.raw, fixed.raw)["warnings"])


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("bit", [1, 2, 3])
def test_reserved_metadata_needs_opt_in_for_new_bits(embedded, bit):
    source = _colorimetry_source(embedded, 1)
    key = f"md{bit}"
    target = {"extension": 1, "collection": 0} if embedded else {"extension": 1}

    def edit(doc, **params):
        return edit_document(doc.raw, [{"type": "set_colorimetry", "params": params, **target}])

    with pytest.raises(ValueError, match="reserved"):
        edit(source, **{key: True})
    changed = edit(source, allow_unassigned=True, **{key: True})
    assert changed.raw == _colorimetry_source(embedded, 1 | 1 << bit).raw
    review = review_document(source.raw, changed.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert f"reserves colorimetry bit MD{bit}" in review["errors"][0]
    assert edit(changed, **{key: False}).raw == source.raw


def test_clear_or_permission_alone_never_creates_reserved_metadata():
    empty = _source()
    assert set_colorimetry(empty, allow_unassigned=True).raw == empty.raw
    assert set_colorimetry(empty, md2=False, allow_unassigned=True).raw == empty.raw
    with pytest.raises(ValueError, match="boolean"):
        set_colorimetry(empty, md2=True, allow_unassigned=1)
    with pytest.raises(ValueError, match="boolean"):
        set_colorimetry(empty, md2=0, allow_unassigned=True)
    created = set_colorimetry(empty, md1=False, md2=True, allow_unassigned=True)
    assert created.raw == _source("e3 05 00 04").raw


def test_current_colorimetry_and_speaker_controls_cover_every_defined_position():
    source = _source()
    color = ("xvycc601", "xvycc709", "sycc601", "opycc601", "oprgb", "bt2020_cycc", "bt2020_ycc", "bt2020_rgb",
             "md0", None, None, None, "default_rgb", "srgb", "ictcp", "dci_p3")
    for bit, field in enumerate(color):
        if field:
            result = set_colorimetry(source, **{field: True})
            assert result.cta.raw[4:8] == b"\xe3\x05" + (1 << bit).to_bytes(2, "little")
    speakers = (
        "fl_fr", "lfe", "fc", "bl_br", "bc", "flc_frc", "rlc_rrc", "flw_frw", "tpfl_tpfr", "tpc",
        "tpfc", "ls_rs", "lfe2", "tpbc", "sil_sir", "tpsil_tpsir", "tpbl_tpbr", "btfc", "btfl_btfr", "tpls_tprs",
    )
    for bit, field in enumerate(speakers):
        result = set_speaker_allocation(source, **{field: True})
        assert result.cta.speaker_allocation.raw_payload == (1 << bit).to_bytes(3, "little")
        assert getattr(result.cta.speaker_allocation, field)


@pytest.mark.parametrize(("field", "mask"), [("md1", 2), ("md2", 4), ("md3", 8)])
def test_clear_only_reserved_metadata_preserves_other_bits(field, mask):
    source = _source("e3 05 84 fe")
    changed = set_colorimetry(source, md0=True, **{field: False})
    assert changed.cta.colorimetry.metadata_profiles == 15 - mask
    assert changed.cta.raw[4:8] == bytes((0xE3, 5, 0x84, 0xFF - mask))
    assert set_colorimetry(source, md0=True).cta.raw[7] == 0xFF
    assert set_colorimetry(_source(), **{field: False}).raw == _source().raw
    with pytest.raises(ValueError, match="reserved"):
        edit_document(changed.raw, [{"type": "set_colorimetry", "params": {field: True}}])


@pytest.mark.parametrize(("layout", "wire"), [
    ("stereo", "01 00 00"), ("5.1", "07 08 00"), ("7.1", "0f 08 00"),
    ("legacy-5.1", "0f 00 00"), ("legacy-7.1", "4f 00 00"),
])
def test_speaker_presets_replace_known_positions_and_preserve_spare_bits(layout, wire):
    source = _source("83 ff ff af")
    result = edit_document(source.raw, [{"type": "set_speaker_allocation", "params": {"layout": layout}}])
    expected = bytes.fromhex(wire)
    assert result.cta.speaker_allocation.raw_payload == expected[:2] + b"\xa0"
    assert set_speaker_allocation(_source(), layout=layout).cta.speaker_allocation.raw_payload == expected
    with pytest.raises(ValueError, match="individual"):
        set_speaker_allocation(source, layout=layout, fc=False)
    with pytest.raises(ValueError, match="layout"):
        set_speaker_allocation(source, layout="typo")


@pytest.mark.parametrize(("ext", "values", "expected", "clear", "remaining"), [
    (4, {"frame_length_960": True, "frame_length_1024": True}, "79 04 26", "frame_length_960", 4),
    (5, {"frame_length_960": True}, "79 04 2a", "frame_length_960", 0),
    (6, {"frame_length_1024": True, "system_h": True}, "79 04 35", "system_h", 4),
    (8, {"frame_length_960": True, "explicit_mps": True}, "79 04 43", "explicit_mps", 2),
    (10, {"frame_length_1024": True, "explicit_mps": True}, "79 04 55", "explicit_mps", 4),
    (11, {"low_complexity": True, "baseline": True}, "7d 04 5b", "low_complexity", 2),
])
def test_named_audio_flags_patch_only_the_requested_bits(ext, values, expected, clear, remaining):
    params = {"format_code": 15, "format_code_extension": ext, "channels": None if ext == 11 else 2,
              "sample_rates_khz": [48], "codec_flags": values}
    if ext == 11:
        params["level"] = 5
    doc = edit_document(_source().raw, [{"type": "add_audio_format", "params": params}])
    sad = doc.cta.audio_data_block[0]
    assert sad.raw == bytes.fromhex(expected)
    assert {k for k, v in sad.codec_flags.items() if v} == set(values)
    assert set(sad.codec_flags) == set(editor_catalog()["audio_codec_flags"][str(ext)])
    result = set_audio_format(doc, 0, codec_flags={clear: False})
    assert result.cta.audio_data_block[0].format_flags == remaining
    assert set_audio_format(result, 0, codec_flags={clear: True}).raw == doc.raw


def test_codec_changes_never_inherit_unrelated_flags_or_accept_mixed_encodings():
    doc = add_audio_format(_source(), 15, 2, [48], format_code_extension=6, format_flags=7)
    changed = set_audio_format(doc, 0, format_code_extension=11, codec_flags={"baseline": True})
    assert changed.cta.audio_data_block[0].raw == bytes.fromhex("78 04 5a")
    for extra in ({"format_flags": 0}, {"profile": 1}):
        with pytest.raises(ValueError, match="codec_flags"):
            set_audio_format(doc, 0, codec_flags={"system_h": False}, **extra)
    for flags in ({"explicit_mps": True}, {"frame_length_960": 1}, {}, {"bogus": False}):
        with pytest.raises(ValueError):
            edit_document(doc.raw, [{"type": "set_audio_format", "params": {"index": 0, "codec_flags": flags}}])


@pytest.mark.e2e
@pytest.mark.parametrize("embedded", [False, True])
def test_reserved_metadata_draft_requires_a_fresh_choice(display_page, embedded):
    original = _colorimetry_source(embedded, 3).raw
    page = ui.start(display_page, original)
    ui.view(page, "extensions")

    def open_colorimetry(*, shortcut=False):
        closed = page.locator("#organizer details:not([open]) > summary", has_text="CTA collection")
        if embedded and closed.count():
            closed.click()
        if shortcut:
            browser_workspace.select_option_matching(
                page.get_by_label("CTA controls…", exact=True), "Colorimetry",
            )
        else:
            ui.control(page, "set_colorimetry").click()
        return ui.dialog(page)

    d = open_colorimetry(shortcut=True)
    _open_details(d, "Reserved metadata bits")
    assert d.locator("[data-field=md2]").is_disabled()
    ui.set_field(page, "allow_unassigned", "true")
    assert d.locator("[data-field=md1]").is_checked()
    ui.set_field(page, "md2", "true")
    ui.set_field(page, "allow_unassigned", "false")
    assert d.locator("[data-field=md2]").is_disabled()
    assert not d.locator("[data-field=md2]").is_checked()
    ui.set_field(page, "allow_unassigned", "true")
    assert not d.locator("[data-field=md2]").is_checked()
    ui.set_field(page, "md3", "true")
    assert "reserves colorimetry bit MD3" in ui.review(page)
    assert ui.current(page) == original
    ui.accept(page, draft=True)
    assert ui.current(page) == _colorimetry_source(embedded, 11).raw

    d = open_colorimetry()
    _open_details(d, "Reserved metadata bits")
    assert d.locator("[data-field=md2]").is_disabled()
    ui.set_field(page, "md3", "false")
    ui.review(page)
    ui.accept(page)
    assert ui.current(page) == original
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_repeated_colorimetry_uses_the_selected_record_only(display_page):
    page = ui.start(display_page, _source("e3 05 80 03", "e3 05 80 05").raw)
    ui.view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    assert not _has_option(menu, "Colorimetry")
    ui.control(page, "set_colorimetry").nth(1).click()
    _open_details(ui.dialog(page), "Reserved metadata bits")
    ui.set_field(page, "md2", "false")
    ui.review(page)
    ui.accept(page)
    assert ui.current(page) == _source("e3 05 80 03", "e3 05 80 01").raw


@pytest.mark.e2e
def test_expert_speaker_presets_reset_and_reserved_metadata(display_page):
    page = ui.start(display_page, _source("83 01 00 00", "e3 05 84 0a").raw)
    ui.view(page, "extensions")
    ui.control(page, "set_speaker_allocation").click()
    d = ui.dialog(page)
    _open_details(d, "Legacy / Annex V presets & reserved bits")
    d.get_by_role("button", name="7.1 (Annex V)", exact=True).click()
    assert d.locator("[data-field=ls_rs]").is_checked()
    d.get_by_role("button", name="Clear all", exact=True).click()
    assert not d.locator("[data-field=ls_rs]").is_checked()
    _open_details(d, "Legacy / Annex V presets & reserved bits")
    d.get_by_role("button", name="Legacy 7.1", exact=True).click()
    ui.review(page)
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.speaker_allocation.raw_payload == bytes.fromhex("4f 00 00")
    ui.control(page, "set_colorimetry").click()
    _open_details(d, "Reserved metadata bits")
    assert d.locator("[data-field=md2]").is_disabled()
    assert d.locator("[data-field=md3]").is_checked()
    ui.set_field(page, "md3", "false")
    ui.set_field(page, "md0", "true")
    ui.review(page)
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.colorimetry.metadata_profiles == 3


@pytest.mark.e2e
@pytest.mark.parametrize(("code", "ext", "channels", "rates", "fields", "wire"), [
    (1, None, 8, [32, 44.1, 48, 88.2, 96, 176.4, 192], {"bit_depths": [16, 20, 24]}, "0f 7f 07"),
    (2, None, 8, [32, 44.1, 48, 88.2, 96, 176.4, 192], {"max_bitrate_kbps": 640}, "17 7f 50"),
    (15, 6, 8, [32, 44.1, 48, 88.2, 96],
     {"codec_flags": {"frame_length_960": True, "frame_length_1024": True, "system_h": False}}, "7f 1f 36"),
    (15, 11, None, [32, 44.1, 48, 88.2, 96, 176.4, 192],
     {"level": 0, "codec_flags": {"low_complexity": True, "baseline": True}}, "78 7f 5b"),
    (15, 12, None, [44.1, 48, 96, 192], {"format_flags": 0}, "78 56 60"),
])
def test_expert_cru_audio_defaults_review_only_selected_fields(display_page, code, ext, channels, rates, fields, wire):
    source = _source("83 0f 08 00").raw
    page = ui.start(display_page, source)
    ui.view(page, "extensions")
    browser_workspace.select_option_matching(
        page.get_by_label("CTA controls…", exact=True), "Add audio format",
    )
    d = ui.dialog(page)
    _open_details(d, "Compatibility defaults")
    defaults = d.get_by_role("button", name="Use compatibility defaults", exact=True)
    assert defaults.is_disabled()
    ui.set_field(page, "list_target", "new")
    ui.set_field(page, "channels", 2)
    ui.set_field(page, "sample_rates_khz", 48)
    ui.set_field(page, "format_code", code)
    expected = {"create": True, "format_code": code, "channels": channels, "sample_rates_khz": rates, **fields}
    if ext is not None:
        assert defaults.is_disabled()
        ui.set_field(page, "format_code_extension", ext)
        expected["format_code_extension"] = ext
    assert d.locator("[data-field=sample_rates_khz]").input_value() == "48"
    defaults.click()
    assert d.locator("[data-field=channels]").input_value() == ("2" if channels is None else "8")
    assert ui.current(page) == source and not display_page.bodies("/api/modify")
    ui.review(page)
    (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert operation == {"type": "add_audio_format", "extension": 1, "params": expected}
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.audio_data_block[0].raw == bytes.fromhex(wire)
    assert not display_page.bodies("/api/write")


def _audio_control_order(dialog):
    controls = dialog.locator('[data-field]:visible, button:visible:has-text("Use compatibility defaults")')
    return controls.evaluate_all("items => items.map(item => item.dataset.field || item.textContent)")


@pytest.mark.e2e
def test_expert_cru_audio_defaults_keep_speaker_check_and_manual_edits(display_page):
    source = _source().raw
    page = ui.start(display_page, source)
    ui.view(page, "extensions")
    browser_workspace.select_option_matching(
        page.get_by_label("CTA controls…", exact=True), "Add audio format",
    )
    d = ui.dialog(page)
    _open_details(d, "Compatibility defaults")
    defaults = d.get_by_role("button", name="Use compatibility defaults", exact=True)
    ui.set_field(page, "format_code", 15)
    ui.set_field(page, "format_code_extension", 7)  # DRA has no CRU preset.
    assert defaults.is_disabled()
    ui.set_field(page, "format_code", 1)
    assert _audio_control_order(d) == [
        "list_target", "format_code", "Use compatibility defaults",
        "channels", "sample_rates_khz", "bit_depths", "position",
    ]
    defaults.click()
    d.get_by_role("button", name="Review changes", exact=True).click()
    error = d.locator(".ew-error")
    error.wait_for()
    assert "Speaker Allocation Data Block" in error.inner_text()
    assert ui.current(page) == source
    ui.set_field(page, "channels", 2)
    ui.review(page)
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.audio_data_block[0].raw == bytes.fromhex("09 7f 07")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_expert_audio_only_sends_fields_for_the_selected_codec(display_page):
    page = ui.start(display_page, _source().raw)
    ui.view(page, "extensions")
    browser_workspace.select_option_matching(
        page.get_by_label("CTA controls…", exact=True), "Add audio format",
    )
    d = ui.dialog(page)
    _open_details(d, "Compatibility defaults")
    ui.set_field(page, "format_code", 15)
    ui.set_field(page, "format_code_extension", 6)
    assert _audio_control_order(d) == [
        "list_target", "format_code", "format_code_extension", "Use compatibility defaults",
        "channels", "sample_rates_khz",
        "frame_length_960", "frame_length_1024", "system_h", "position",
    ]
    ui.set_field(page, "channels", 2)
    ui.set_field(page, "system_h", "true")
    ui.set_field(page, "format_code_extension", 11)
    assert d.locator("[data-field=channels]").is_hidden()
    assert d.locator("[data-field=system_h]").count() == 0
    for name, value in (("level", 5), ("sample_rates_khz", 48), ("low_complexity", "true"), ("baseline", "true")):
        ui.set_field(page, name, value)
    ui.review(page)
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.audio_data_block[0].raw == bytes.fromhex("7d 04 5b")
    page.locator("#organizer .ew-record summary").first.click()
    ui.control(page, "set_audio_format").click()
    assert d.get_by_role("button", name="Use compatibility defaults", exact=True).count() == 0
    assert _audio_control_order(d) == [
        "format_code", "format_code_extension", "level", "sample_rates_khz", "low_complexity", "baseline",
    ]
    ui.set_field(page, "baseline", "false")
    ui.review(page)
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.audio_data_block[0].raw == bytes.fromhex("7d 04 59")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("existing", [False, True])
def test_numeric_audio_flags_stay_with_their_codec(display_page, existing):
    source = add_extension(parse_edid(_display()), "cta")
    if existing:
        source = edit_record(source, 1, "add", wire=bytes.fromhex("23 78 04 73"))  # Auro-Cx, flags 3
    page = ui.start(display_page, source.raw)
    ui.view(page, "extensions")
    if existing:
        page.locator("#organizer .ew-record summary").first.click()
        ui.control(page, "set_audio_format").click()
    else:
        browser_workspace.select_option_matching(
            page.get_by_label("CTA controls…", exact=True), "Add audio format",
        )
        ui.set_field(page, "format_code", 10)  # Enhanced AC-3
        ui.set_field(page, "sample_rates_khz", 48)
        ui.set_field(page, "channels", 2)
    flags = ui.dialog(page).locator("[data-field=format_flags]")
    if existing:
        assert flags.get_attribute("placeholder") == "Current 3"
    ui.set_field(page, "format_flags", 3)
    if existing:
        ui.set_field(page, "format_code_extension", 14)
        assert flags.input_value() == "3"  # Explicitly selecting the same codec keeps pending edits.
    else:
        ui.set_field(page, "format_code", 15)
    ui.set_field(page, "format_code_extension", 12)  # AC-4
    assert flags.input_value() == "" and flags.get_attribute("placeholder") == "Default 0"
    ui.review(page)
    (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert "format_flags" not in operation["params"]
    ui.accept(page)
    assert parse_edid(ui.current(page)).cta.audio_data_block[0].raw == bytes.fromhex("78 04 60")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_tv_and_audio_list_resets_and_removals_are_independent(display_page):
    video, audio = "42 10 04", "26 09 07 07 15 07 50"
    source = _source(video, audio)
    page = ui.start(display_page, source.raw)
    ui.view(page, "extensions")
    page.evaluate("""async () => {
        const ws = EDIDWIZ.workspace, records = ["4104", "23090707"];
        const changes = records.map((wire, position) => ({type:"edit_record",
            params:{index:1, position, action:"replace", wire}}));
        await ws.commit(await ws.prepare(changes));
    }""")
    assert ui.current(page) == _source("41 04", "23 09 07 07").raw

    def change(position, label, *, cancel=False):
        menu = page.get_by_label("Record…", exact=True).nth(position)
        menu.select_option(label=label)
        ui.review(page, direct=True)
        if cancel:
            ui.dismiss(page)
        else:
            draft = ui.dialog(page).get_by_role("button", name="Keep as offline draft").is_visible()
            ui.accept(page, draft=draft)

    change(0, "Reset from original record 1")
    assert ui.current(page) == _source(video, "23 09 07 07").raw
    change(1, "Reset from original record 2")
    assert ui.current(page) == source.raw
    change(0, "Remove", cancel=True)
    assert ui.current(page) == source.raw
    change(1, "Remove")
    assert ui.current(page) == set_cta_header(_source(video), basic_audio=True).raw
    change(0, "Remove")
    assert ui.current(page) == set_cta_header(_source(), basic_audio=True).raw
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_established_checkboxes_preserve_legacy_and_iii_bit_positions(display_page):
    source = _base(ui.clean()).raw
    page = ui.start(display_page, source)
    ui.control(page, "set_established_timings").click()
    boxes = ui.dialog(page).get_by_role("checkbox")
    assert boxes.count() == 17
    assert [i for i, box in enumerate(boxes.all()) if box.is_checked()] == [0, 2, 7, 12]
    for label in ("720x400 · 70 Hz", "1024x768 · 60 Hz"):
        ui.dialog(page).get_by_role("checkbox", name=label, exact=True).uncheck()
    ui.review(page)
    assert ui.current(page) == source
    ui.accept(page)
    legacy = checksum_block(source[:35] + bytes.fromhex("21 00 00") + source[38:])
    assert ui.current(page) == legacy
    ui.control(page, "set_established_timings_iii").click()
    assert boxes.count() == 44
    for label in ("640 × 350 · 85 Hz", "1152 × 864 · 75 Hz", "1280 × 768 · 60 Hz RB", "1920 × 1440 · 75 Hz"):
        ui.dialog(page).get_by_role("checkbox", name=label, exact=True).check()
    ui.review(page)
    assert ui.current(page) == legacy
    ui.accept(page, draft=True)
    descriptor = bytes.fromhex("00 00 00 f7 00 0a 81 80 00 00 00 10") + bytes(6)
    assert ui.current(page) == checksum_block(legacy[:72] + descriptor + legacy[90:])
    ui.control(page, "set_established_timings_iii").click()
    assert [i for i, box in enumerate(boxes.all()) if box.is_checked()] == [0, 7, 8, 43]
    ui.dismiss(page)


@pytest.mark.e2e
def test_room_dimensions_focus_first_missing_axis_and_clear_stale_errors(display_page):
    source = _source("23 79 04 69").raw  # Two channels of LPCM 3D for the front pair.
    page = ui.start(display_page, source)
    ui.view(page, "extensions")
    browser_workspace.select_option_matching(
        page.get_by_label("CTA controls…", exact=True), "Room configuration",
    )
    ui.set_field(page, "fl_fr", "true")
    d = ui.dialog(page)
    button = d.get_by_role("button", name="Review changes", exact=True)
    marked = d.locator("[aria-invalid=true]")

    def reject(field, message):
        button.click()
        error = d.locator(".ew-error")
        error.wait_for()
        assert error.inner_text() == message
        assert marked.get_attribute("data-field") == field
        assert marked.evaluate("e => e === document.activeElement")
        assert not display_page.bodies("/api/modify")
        assert ui.current(page) == source

    ui.set_field(page, "room_max_x", "16")
    incomplete = "Complete all three values (X, Y, Z) for Room axis maxima."
    reject("room_max_y", incomplete)
    ui.set_field(page, "room_max_x", "")
    assert marked.count() == 0
    ui.set_field(page, "room_max_x", "16")
    ui.set_field(page, "room_max_z", "8")
    ui.set_field(page, "room_max_y", "16.5")
    reject("room_max_y", "Room axis maxima Y needs a whole number.")
    ui.set_field(page, "room_max_y", "16")
    ui.set_field(page, "room_max_z", "")
    reject("room_max_z", incomplete)
    ui.set_field(page, "room_max_z", "8")
    assert marked.count() == 0
    ui.review(page)
    assert ui.current(page) == source
    ui.accept(page)
    assert ui.current(page) == _source("23 79 04 69", "e8 13 00 01 00 00 10 10 08").raw
    ui.control(page, "set_room_configuration").click()
    assert [d.locator(f"[data-field={k}]").input_value() for k in ("room_max_x", "room_max_y", "room_max_z")] == [
        "16", "16", "8",
    ]
    ui.dismiss(page)


@pytest.mark.e2e
def test_cta_shortcuts_preserve_room_and_speaker_metadata(display_page):
    audio = "23 79 04 69"
    room = "eb 13 e1 01 00 00 10 10 08 00 40 00"
    locations = "e8 14 20 00 61 1f 40 40 00"
    page = ui.start(display_page, _source(audio, room, locations).raw)
    ui.view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Room configuration")
    ui.set_field(page, "room_max_y", "18")
    ui.review(page)
    ui.accept(page)
    resized = "eb 13 e1 01 00 00 10 12 08 00 40 00"
    assert ui.current(page) == _source(audio, resized, locations).raw

    browser_workspace.select_option_matching(menu, "Speaker locations")
    ids = ui.dialog(page).locator("select[data-field=speaker_id]")
    assert ids.count() == 2
    ids.last.select_option("1")
    ui.review(page)
    ui.accept(page)
    assert ui.current(page) == _source(audio, resized, "e8 14 20 00 61 01 40 40 00").raw


@pytest.mark.e2e
def test_repeated_speaker_locations_require_a_record_selection(display_page):
    source = _source("23 79 04 69", "e5 13 61 01 00 00", "e3 14 20 00", "e3 14 21 01")
    page = ui.start(display_page, source.raw)
    ui.view(page, "extensions")
    menu = page.get_by_label("CTA controls…", exact=True)
    assert not _has_option(menu, "Speaker locations")
    ui.control(page, "set_speaker_locations").nth(1).click()
    assert ui.dialog(page).locator("select[data-field=speaker_id]").input_value() == "1"
    ui.dismiss(page)


@pytest.mark.e2e
def test_speaker_location_menu_uses_individual_ids_and_keeps_xyz(display_page):
    source = _source("23 79 04 69", "e8 13 61 01 00 00 10 10 08", "e8 14 20 00 61 1f 40 40 00")
    page = ui.start(display_page, source.raw)
    ui.view(page, "extensions")
    ui.control(page, "set_speaker_locations").click()
    d = ui.dialog(page)
    ids = d.locator("select[data-field=speaker_id]")
    assert [ids.nth(i).input_value() for i in range(2)] == ["0", "31"]
    assert ids.first.locator("option").count() == 30  # 28 named, one unnamed, one placeholder.
    assert ids.first.locator("option[value='26']").inner_text() == "26 · Left surround"
    ids.nth(1).select_option("1")
    ui.review(page)
    assert display_page.bodies("/api/modify")[-1]["modifications"][-1]["params"]["locations"] == [
        [0, 0, True, None], [1, 1, True, [1, 1, 0]],
    ]
    ui.dismiss(page)


@pytest.mark.e2e
def test_speaker_location_reorder_keeps_reserved_values_in_their_rows(display_page):
    records = ("23 79 04 69", "e8 13 61 01 00 00 10 10 08")
    source = _source(*records, "e8 14 e0 80 c0 00 40 21 1c").raw
    page = ui.start(display_page, source)
    ui.view(page, "extensions")
    ui.control(page, "set_speaker_locations").click()
    d = ui.dialog(page)
    ids = d.locator("select[data-field=speaker_id]")
    assert ids.first.locator("option[value='28']").count() == 0
    assert ids.last.input_value() == "28"
    assert "Reserved" in ids.last.locator("option:checked").inner_text()
    d.get_by_role("button", name="Move row 2 up", exact=True).click()
    assert ids.first.input_value() == "28"
    ui.review(page)
    assert ui.current(page) == source
    ui.accept(page)
    assert ui.current(page) == _source(*records, "e8 14 21 1c e0 80 c0 00 40").raw


@pytest.mark.e2e
def test_upload_resolves_empty_plan_error_without_editing_the_text_area(display_page):
    page = ui.start(display_page)
    original = ui.current(page)
    _open_menu_item(page, "Open plan")
    d = ui.dialog(page)
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error").wait_for()
    code = d.get_by_label("JSON operations")
    assert code.get_attribute("aria-invalid") == "true"
    d.get_by_label("Plan file").set_input_files({
        "name": "cap.json", "mimeType": "application/json",
        "buffer": b'[{"type":"cap_refresh","params":{"max_hz":100}}]',
    })
    assert code.get_attribute("aria-invalid") is None
    ui.review(page)
    ui.dismiss(page)
    assert ui.current(page) == original


@pytest.mark.e2e
def test_resolve_defaults_reviews_sparse_inf_and_preserves_history(display_page):
    page = ui.start(display_page)
    changed = display_variant(130)
    # CRU omits both an interior default and a trailing default in this override.
    override = b"\r\n".join(
        line for line in export_edid(changed, "inf").splitlines()
        if not line.startswith((b'HKR,EDID_OVERRIDE,"1"', b'HKR,EDID_OVERRIDE,"3"'))
    )
    _open_menu_item(page, "Resolve defaults")
    ui.dialog(page).get_by_label("CRU override file").set_input_files({
        "name": "override.inf", "mimeType": "text/plain", "buffer": override,
    })
    assert "Extension blocks 1, 3 were copied byte for byte" in ui.review(page)
    assert ui.current(page) == DISPLAY
    ui.accept(page)
    assert ui.current(page) == changed
    assert page.evaluate("EDIDWIZ.workspace.snapshot().original_hex") == DISPLAY.hex()
    _open_menu_item(page, "Resolve defaults")
    page.locator("#warning-text", has_text="unedited original").wait_for(state="attached")
    assert not ui.dialog(page).count() and ui.current(page) == changed
    page.locator("#mod-reset-btn").click()
    page.locator("#modal-footer").get_by_text("Reset").click()
    page.locator("#mod-reset-btn:disabled").wait_for(state="attached")
    assert ui.current(page) == DISPLAY
    browser_workspace.open_header_menu_item(page, "#history-btn")
    page.locator("#history-drawer").get_by_text("Review and restore").click()
    page.locator("#diff-apply-btn").click()
    page.locator("#mod-reset-btn:enabled").wait_for(state="attached")
    assert ui.current(page) == changed
    assert len(display_page.bodies("/api/import")) == 1
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_resolve_defaults_rejects_wrong_display_and_leaves_original_intact(display_page):
    page = ui.start(display_page, live=True)
    _open_menu_item(page, "Resolve defaults")
    d = ui.dialog(page)
    upload = d.get_by_label("CRU override file")
    other = bytearray(DISPLAY[:128])
    other[10] ^= 1
    upload.set_input_files({
        "name": "other.bin", "mimeType": "application/octet-stream", "buffer": checksum_block(other),
    })
    d.get_by_role("button", name="Review changes").click()
    d.locator(".ew-error").wait_for()
    assert "match the original" in d.locator(".ew-error").inner_text()
    assert not d.locator(".ew-review").is_visible() and ui.current(page) == DISPLAY
    upload.set_input_files({
        "name": "same.bin", "mimeType": "application/octet-stream", "buffer": DISPLAY[:-128],
    })
    summary = ui.review(page)
    assert "Extension block 3 was copied byte for byte" in summary
    assert "matches the loaded original" in summary
    assert not d.get_by_role("button", name="Apply changes").count()
    ui.dismiss(page)
    assert ui.current(page) == DISPLAY and page.locator("#mod-reset-btn").is_disabled()
    assert not display_page.bodies("/api/write")
