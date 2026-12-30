"""Check explicit CRU presets and codes against independent CTA byte vectors."""

import hashlib

import pytest

from edid_wizard import cli, interchange
from edid_wizard import modifier as mod
from edid_wizard.editor import edit_document
from edid_wizard.layout import ExtensionSpaceError
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests import browser_workspace
from tests import test_organizer_browser as ui
from tests.test_cru_interchange_parity import _edid
from tests.test_delivery import _fva_sink
from tests.test_hdmi_scrambling import _dsc_profile, _sink
from tests.test_reference_controls import _source
from tests.test_video_references import _cta, _doc, _nested

browser = ui.browser
display_page = ui.display_page


@pytest.mark.parametrize("scdb", [False, True])
def test_cru_hdmi_defaults_are_explicit_and_addressed(scdb):
    video = "41 10"
    source = _source(video)
    prefix = "e7 79 00 00" if scdb else "67 d8 5d c4"
    ordinary = mod.add_hdmi_forum(mod.add_hdmi_support(source), scdb=scdb)
    assert ordinary.raw == _source(video, "65 03 0c 00 00 00", prefix + " 01 00 00 00").raw
    plan = [
        {"type": "add_hdmi_support", "params": {"address": "1.2.0.0", "cru_defaults": True}},
        {"type": "add_hdmi_forum", "params": {"scdb": scdb, "cru_defaults": True}},
    ]
    assert edit_document(source.raw, plan).raw == _source(
        video, "67 03 0c 00 12 00 00 44", prefix + " 01 78 80 00",
    ).raw


def test_cru_speaker_mask_clears_only_the_requested_record():
    source = _source("83 01 00 af", "83 03 10 ff")
    clear = {"clear_reserved_bits": True, "record_index": 1}
    result = edit_document(source.raw, [{"type": "set_speaker_allocation", "params": clear}])
    assert result.raw == _source("83 01 00 af", "83 03 10 0f").raw
    preset = mod.set_speaker_allocation(source, layout="legacy-7.1", **clear)
    assert preset.raw == _source("83 01 00 af", "83 4f 00 00").raw
    empty = _source()
    assert mod.set_speaker_allocation(empty, clear_reserved_bits=True).raw == empty.raw


def _speaker_file(speaker, *, embedded=False):
    records = f"41 10 {speaker} e2 00 40"
    return _edid(_nested(records) if embedded else _cta(records))


@pytest.mark.parametrize("embedded", [False, True])
def test_cru_speaker_recovery_only_repacks_oversized_records(embedded):
    source = _speaker_file("85 0f 00 f5 aa 55", embedded=embedded)
    repaired = _speaker_file("83 0f 00 05", embedded=embedded)
    report, draft = interchange.review_recovery(source)
    assert draft == repaired and report["can_repair"] and not report["can_activate"]
    assert not report["checksums"]
    assert report["speaker_repairs"] == [{
        "block": 1, "before": source[128:].hex(), "records": [
            {"offset": 138 if embedded else 134, "discarded": "aa 55", "cleared_mask": 240},
        ],
    }]
    validate_draft(repaired)
    for check in (validate_draft, interchange.import_edid):
        with pytest.raises(ValueError, match="speaker allocation"):
            check(source)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="speaker allocation"):
            check(source, repaired)
        with pytest.raises(ValueError, match="speaker allocation"):
            check(repaired, source)


def test_cru_speaker_recovery_cannot_hide_other_damage_or_alter_valid_masks():
    source = _speaker_file("84 0f 00 10 11 83 01 00 f0 84 4f 00 1f 22")
    report, draft = interchange.review_recovery(source)
    assert draft == _speaker_file("83 0f 00 00 83 01 00 f0 83 4f 00 0f")
    assert [row["discarded"] for row in report["speaker_repairs"][0]["records"]] == ["11", "22"]
    damaged = source[:-1] + bytes([source[-1] ^ 1])
    for raw in (damaged, source[:-1], _speaker_file("82 01 00"), _speaker_file("83 01 00 f0"),
                _speaker_file("84 01 00 00 11 82 01 00"), _speaker_file("84 01 00 00 11 e2 0d 04")):
        report, draft = interchange.review_recovery(raw)
        assert draft is None and not report["can_repair"] and "speaker_repairs" not in report


def test_cru_speaker_recovery_cli_needs_its_own_explicit_draft(tmp_path, capsys):
    raw = _speaker_file("85 0f 00 f5 aa 55")
    source, target = tmp_path / "input.bin", tmp_path / "recovered.bin"
    source.write_bytes(raw)
    assert cli.main(["inspect", str(source), "--recovery"]) == 0
    text = capsys.readouterr().out
    assert "byte 134" in text and "discard hex aa 55" in text and "mask 0xF0" in text
    args = ["modify", str(source), "-o", str(target)]
    for flags in (["--repair-checksums", "--draft"], ["--repair-speakers"],
                  ["--repair-speakers", "--repair-checksums", "--draft"],
                  ["--repair-speakers", "--output-format", "dat", "--draft"]):
        assert cli.main([*args, *flags, "--confirm"]) != 0 and not target.exists()
        capsys.readouterr()
    for action in ("--dry-run", "--confirm"):
        assert cli.main([*args, "--repair-speakers", "--draft", "--json", action]) == 0
        assert target.exists() == (action == "--confirm")
        assert "speaker_repairs" in capsys.readouterr().out
    assert source.read_bytes() == raw
    assert target.read_bytes() == _speaker_file("83 0f 00 05")


@pytest.mark.e2e
def test_cru_speaker_recovery_browser_discloses_discarded_bytes_before_download(display_page):
    original = _edid()
    page = ui.start(display_page, original)
    raw = _speaker_file("85 0f 00 f5 aa 55", embedded=True)
    expected = _speaker_file("83 0f 00 05", embedded=True)
    with page.expect_file_chooser() as picker:
        browser_workspace.open_header_menu_item(page, "#recover-file-btn")
    picker.value.set_files({"name": "input.bin", "mimeType": "application/octet-stream", "buffer": raw})
    page.locator("#download-recovery").wait_for()
    body = page.locator("#modal-body")
    review = body.inner_text()
    assert "byte 138" in review and "Discard hex AA 55" in review and "mask 0xF0" in review
    assert hashlib.sha256(expected).hexdigest() in review
    body.get_by_text("Compare block 1 before and after repair", exact=True).click()
    assert raw[128:].hex() in body.inner_text() and expected[128:].hex() in body.inner_text()
    with page.expect_download() as download:
        page.locator("#download-recovery").click()
    assert download.value.path().read_bytes() == expected
    assert ui.current(page) == original and not page.evaluate("EDIDWIZ.workspace.hasEdits()")
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/modify")


def _vrr_source(scdb):
    return mod.set_hdmi_forum_features(
        _fva_sink(115, scdb=scdb), m_delta=True, cinema_vrr=True, qms=True, qms_tfr_min=True, qms_tfr_max=True,
    )


@pytest.mark.parametrize("scdb", [False, True])
def test_cru_vrr_range_only_preserves_feature_and_transition_bytes(scdb):
    source = _vrr_source(scdb)
    original = source.cta.hf_vsdb.raw_payload
    assert original[7:] == bytes.fromhex("7c 28 73 30")
    off = mod.set_vrr_range(source, 0, 0, range_only=True)
    assert off.cta.hf_vsdb.raw_payload == original[:7] + bytes.fromhex("7c 00 00 30")
    assert mod.set_vrr_range(off, 40, 115, range_only=True).raw == source.raw
    assert mod.set_vrr_range(off, 0, 0).raw == mod.set_vrr_range(source, 0, 0).raw
    assert mod.set_vrr_range(_sink(scdb=scdb), 0, 0, range_only=True).raw == _sink(scdb=scdb).raw
    for minimum, maximum in ((0, 120), (40, 99), (49, 120), (48, 1024)):
        with pytest.raises(ValueError, match="VRR"):
            mod.set_vrr_range(source, minimum, maximum, range_only=True)


@pytest.mark.parametrize("scdb", [False, True])
def test_cru_dsc_companions_stay_editable_but_cannot_be_deployed(scdb):
    source = parse_edid(_dsc_profile(scdb, "ff 65 c5"))
    disabled = mod.set_dsc_1p2(source, False, keep_dsc_fields=True)
    assert disabled.raw == _dsc_profile(scdb, "7f 65 c5")
    assert mod.set_dsc_1p2(disabled, True).raw == source.raw
    edited = mod.set_hdmi_forum_features(source, dsc_1p2=False, keep_dsc_fields=True, dsc_all_bpp=False)
    assert edited.raw == _dsc_profile(scdb, "77 65 c5")
    validate_draft(edited.raw)
    for check in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match="DSC format flags"):
            check(source.raw, edited.raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_cru_packing_completes_dsc_and_reclaims_only_empty_groups(scdb):
    source = _sink(scdb=scdb, frl=6)
    prefix = source.cta.hf_vsdb.raw_payload
    expected = prefix + bytes.fromhex("00 00 00 80 65 00")
    partial = mod.set_dsc_frl_rate(mod.set_dsc_1p2(source, True), 6)
    ordinary = mod.set_dsc_max_slices(partial, 5)
    assert ordinary.cta.hf_vsdb.raw_payload == expected[:-1]
    assert ordinary.cta.hf_vsdb.dsc_max_chunk_kib is None
    assert mod.set_dsc_max_chunk_bytes(ordinary, 0).raw == ordinary.raw
    for packed in (
        mod.set_dsc_max_slices(partial, 5, cru_packing=True),
        mod.set_dsc_frl_rate(ordinary, 6, cru_packing=True),
        mod.set_dsc_1p2(ordinary, True, cru_packing=True),
        mod.set_hdmi_forum_features(ordinary, dsc_1p2=True, cru_packing=True),
        mod.set_dsc_max_chunk_bytes(ordinary, 0, cru_packing=True),
    ):
        assert packed.cta.hf_vsdb.raw_payload == expected
        assert packed.cta.hf_vsdb.dsc_max_chunk_kib == 1
        assert mod.set_dsc_1p2(packed, False, cru_packing=True).raw == source.raw
        with pytest.raises(ValueError):
            validate_candidate(source.raw, packed.raw)
    # A nonzero option keeps its whole group and all preceding bytes.
    vrr = mod.set_vrr_range(source, 40, 120)
    full = mod.set_dsc_1p2(vrr, True, cru_packing=True)
    assert mod.set_dsc_1p2(full, False, cru_packing=True).raw == vrr.raw
    assert mod.set_vrr_range(vrr, 0, 0, range_only=True, cru_packing=True).raw == source.raw
    features = mod.set_hdmi_forum_features(vrr, m_delta=True)
    compact = mod.set_vrr_range(features, 0, 0, range_only=True, cru_packing=True)
    assert compact.cta.hf_vsdb.raw_payload == prefix + b"\x20"


@pytest.mark.parametrize("tail", ["c0", "00 00", "00 ab", "c0 ab 00"])
def test_cru_packing_keeps_reserved_chunk_bits_and_suffix(tail):
    source = parse_edid(_dsc_profile(False, "80 65 " + tail))
    cleared = mod.set_dsc_1p2(source, False, cru_packing=True)
    assert cleared.raw == _dsc_profile(False, "00 00 " + tail)


def test_cru_choices_require_boolean_opt_in():
    for invalid in (None, 0, 1, "true"):
        with pytest.raises(ValueError, match="boolean"):
            mod.set_speaker_allocation(_source(), clear_reserved_bits=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.add_hdmi_support(_source(), cru_defaults=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.add_hdmi_forum(mod.add_hdmi_support(_source()), cru_defaults=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_vrr_range(_sink(), 0, 0, range_only=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_dsc_1p2(_sink(), False, keep_dsc_fields=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_dsc_max_chunk_bytes(_sink(), 0, cru_packing=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.add_video_mode(_source(), 16, allow_repeats=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_video_mode(_source("41 10"), 0, vic=16, allow_repeats=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_y420_video_modes(_source(), [4], allow_repeats=invalid)
        with pytest.raises(ValueError, match="boolean"):
            mod.set_hdmi_vics(_source(), [], allow_repeats=invalid)


def _start(screen, raw):
    page = ui.start(screen, raw)
    ui.view(page, "extensions")
    return page


def _open_details(dialog, summary_text):
    summary = dialog.locator("details:not([open]) > summary", has_text=summary_text)
    if summary.count():
        summary.first.click()


def _menu(page, name):
    page.get_by_label("Edit section…", exact=True).filter(
        has=page.locator("option", has_text=name),
    ).select_option(label=name)


def _check_preview(page, expected):
    before = ui.current(page)
    summary = ui.review(page)
    assert ui.current(page) == before
    assert hashlib.sha256(expected).hexdigest() in summary
    return summary


def _rejected(page, text):
    dialog = ui.dialog(page)
    dialog.get_by_role("button", name="Review changes").click()
    dialog.locator(".ew-error:visible", has_text=text).wait_for()


def _filled_cta_lists(data, free, embedded):
    # A physical CTA has 123 bytes. One embedded collection has 121 minus
    # its three-byte DisplayID record header. Fill the remainder with vendor blocks.
    capacity = 118 if embedded else 123
    while len(data) < capacity - free:
        space = capacity - free - len(data)
        size = 28 if space > 32 else space
        assert 4 <= size <= 32
        data += bytes([0x60 + size - 1, 0x13, 0x24, len(data)]) + bytes(size - 4)
    assert len(data) == capacity - free
    return data


@pytest.mark.e2e
@pytest.mark.parametrize("embedded, free", [
    (False, 0), (True, 0), (True, 1), (False, 2), (False, 3), (True, 4), (False, 6), (True, 8), (False, 9),
])
def test_cru_cta_additions_charge_only_the_required_headers(display_page, embedded, free):
    rows = _filled_cta_lists(bytes.fromhex("41 10 23 09 07 01 e2 0e 61 e2 00 00"), free, embedded).hex()
    original = _edid(_nested(rows) if embedded else _cta(rows))
    page = _start(display_page, original)
    panel = page.locator("#organizer")
    if embedded:
        panel.locator(".ew-record").filter(has_text="CTA collection").last.locator("summary").first.click()
    menu = panel.get_by_label("CTA controls…", exact=True)
    raw_choices = menu.locator("option").evaluate_all("items => items.map(i => [i.text, !i.disabled])")

    def find_choice(prefix):
        matches = [
            (text, enabled) for text, enabled in raw_choices
            if text == prefix or text.startswith(prefix + " (") or text.startswith(prefix + " ·")
        ]
        assert len(matches) == 1, (prefix, raw_choices)
        return matches[0]

    for label, needed in {
        "Add video mode": 1, "Add audio format": 3, "New list with other audio format": 4,
        "4:2:0-only TV resolutions": 3, "Speaker setup": 4, "Add HDMI support": 6,
        "FreeSync range": 9, "Static HDR metadata": 4,
        "Colorimetry": 4, "Video capability": 0,  # This record already exists.
    }.items():
        text, enabled = find_choice(label)
        assert enabled == (free >= needed), (label, text, free)
    forum_text, forum_enabled = find_choice("Add HDMI Forum capabilities")
    assert not forum_enabled and "Add HDMI VSDB first" in forum_text
    for kind, stride in (("video_mode", 1), ("audio_format", 3)):
        buttons = panel.locator(f".ew-sublist [data-operation=add_{kind}]").all()
        assert len(buttons) == (2 if stride == 1 else 1)
        for button in buttons:
            assert button.is_enabled() == (free >= stride)
        assert panel.locator(f".ew-sublist [data-operation=set_{kind}]").first.is_enabled()
        if free >= stride:
            browser_workspace.select_option_matching(menu, "Add " + kind.replace("_", " "))
            targets = ui.dialog(page).get_by_label("Destination list", exact=True)
            assert targets.locator("option").evaluate_all("opts => opts.map(o => !o.disabled)") == [
                True, free >= stride + 1, True,
            ]
            ui.dismiss(page)
    assert panel.get_by_role("button", name="Convert to 4:2:0 only", exact=True).is_enabled() == (free >= 1)
    page.get_by_text("Show 1 audio formats", exact=True).click()
    assert panel.get_by_role("button", name="Add other format…").is_enabled() == (free >= 3)
    assert ui.current(page) == original and not display_page.bodies("/api/modify")


@pytest.mark.e2e
def test_cru_cta_full_tail_allows_exact_fit_in_an_earlier_list(display_page):
    data = _filled_cta_lists(bytes.fromhex("41 10 5f") + bytes(range(32, 63)), 1, False)
    original = _edid(_cta(data.hex()))
    page = _start(display_page, original)
    browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Add video mode")
    menu = ui.dialog(page).get_by_label("Destination list", exact=True)
    assert menu.locator("option").evaluate_all("opts => opts.map(o => !o.disabled)") == [False, False, True, False]
    menu.select_option("0")
    ui.set_field(page, "vic", 19)
    expected = _edid(_cta((bytes.fromhex("42 10 13") + data[2:]).hex()))
    _check_preview(page, expected)
    assert ui.current(page) == original and not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("value", [0, 128, 129, 192, 193, 255])
def test_tv_decimal_byte_preserves_native_boundaries(display_page, value):
    page = _start(display_page, _source("41 90").raw)
    page.get_by_text("Show 1 resolutions", exact=True).click()
    ui.control(page, "set_video_mode").click()
    _open_details(ui.dialog(page), "Compatibility / numeric byte input")
    ui.set_field(page, "tv_input", "byte")
    assert ui.dialog(page).locator("[data-field=tv_byte]").input_value() == "144"
    ui.set_field(page, "tv_byte", 256)
    _rejected(page, "from 0 to 255")
    ui.set_field(page, "tv_byte", value)
    expected = _source(f"41 {value:02x}").raw
    _check_preview(page, expected)
    (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
    params = operation["params"]
    assert params["native"] is (129 <= value <= 192)
    assert params["vic"] == (value - 128 if params["native"] else value)
    assert params.get("allow_unassigned", False) is (value in (0, 128, 255))
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("nested", [False, True])
def test_cru_other_audio_preserves_adjacent_descriptors(display_page, nested):
    def document(sad):
        records = f"41 10 29 09 07 01 {sad} 79 04 38"
        return _doc(ui.clean(), _nested("41 01", records) if nested else _cta(records)).raw

    page = _start(display_page, document("fb 84 fd"))
    if nested:
        group = page.locator("#organizer .ew-record").filter(has_text="CTA collection").last
        group.locator("summary").first.click()
    page.get_by_text("Show 3 audio formats", exact=True).click()
    page.locator('#organizer .ew-sublist select[aria-label="More…"]').filter(
        has=page.locator("option", has_text="Edit other format…"),
    ).select_option(label="Edit other format…")
    ui.set_field(page, "other_audio_input", "extension")
    d = ui.dialog(page)
    assert d.locator("[data-field=other_channels]").input_value() == "28"
    assert d.locator("[data-field=other_extension]").input_value() == "31"
    assert d.locator("[data-field=extension_flags]").input_value() == "5"
    assert d.get_by_label("48 kHz", exact=True).is_checked()
    ui.set_field(page, "other_extension", 32)
    _rejected(page, "from 0 to 31")
    ui.set_field(page, "other_extension", 7)
    _rejected(page, "DRA")
    ui.set_field(page, "other_audio_input", "other")
    ui.set_field(page, "other_channels", 9)
    ui.set_field(page, "other_flags", 255)
    d.get_by_label("32 kHz", exact=True).check()
    assert "Unsupported CTA audio format 0" in _check_preview(page, document("80 05 ff"))
    ui.accept(page, draft=True)
    assert ui.current(page) == document("80 05 ff")
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("nested", [False, True])
def test_cru_assigned_audio_requires_consent_for_each_code(display_page, nested):
    def document(sad):
        records = f"41 10 29 09 07 01 {sad} 11 04 50"
        return _edid(_nested("41 01", records) if nested else _cta(records))

    original = document("79 04 38")
    page = _start(display_page, original)
    if nested:
        group = page.locator("#organizer .ew-record").filter(has_text="CTA collection").last
        group.locator("summary").first.click()
    page.get_by_text("Show 3 audio formats", exact=True).click()
    audio_scope = group if nested else page.locator("#organizer")
    audio_scope.locator(".ew-record").filter(
        has=page.locator("summary", has_text="Show 3 audio formats"),
    ).locator(".ew-sublist .ew-row").nth(1).get_by_label(
        "More…", exact=True,
    ).select_option(label="Edit CRU audio fields…")
    d = ui.dialog(page)
    assert d.locator("[data-field=other_audio_input]").input_value() == "extension"
    assert d.locator("[data-field=other_extension]").input_value() == "7"
    assert d.locator("[data-field=other_channels]").input_value() == "2"
    assert "DRA uses codec-specific fields" in d.inner_text()
    ui.set_field(page, "allow_assigned", "true")
    ui.set_field(page, "other_extension", 4)
    assert d.locator("[data-field=allow_assigned]").input_value() == ""
    ui.set_field(page, "other_extension", 7)
    ui.set_field(page, "other_channels", 32)
    ui.set_field(page, "extension_flags", 7)
    _rejected(page, "DRA")
    assert not display_page.bodies("/api/modify")
    ui.set_field(page, "allow_assigned", "true")
    draft = document("ff 84 3f")
    assert "Reserved CTA audio bits" in _check_preview(page, draft)
    ui.accept(page, draft=True)
    assert ui.current(page) == draft
    validate_draft(draft)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Reserved CTA audio bits"):
            check(original, draft)
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize(("wire", "count"), [
    ("00 04 ff", 1), ("80 04 ff", 9), ("78 84 00", 17), ("fb 84 fd", 28), ("ff 84 ff", 32),
])
def test_cru_other_audio_count_is_separate_from_codec_limits(wire, count):
    source = parse_edid(_edid(_cta(f"23 {wire}")))
    (row,) = source.cta.audio_data_block
    assert row.cru_channels == count and row.max_channels is None and row.raw == bytes.fromhex(wire)
    with pytest.raises(ValueError, match="channels must be 1-8"):
        mod.set_audio_format(source, 0, format_code=15, format_code_extension=7)
    repaired = mod.set_audio_format(source, 0, format_code=15, format_code_extension=7, channels=2)
    (dra,) = repaired.cta.audio_data_block
    assert dra.raw == bytes.fromhex("79 04 38") and dra.max_channels == 2 and dra.cru_channels is None


def test_dra_requires_a_matching_original_profile():
    source = _edid(_cta("41 10 26 79 06 3f 79 06 3d"))
    changed = _edid(_cta("41 10 26 79 06 3b 79 06 3d"))
    validate_export(source, changed)
    with pytest.raises(ValueError, match="Audio format 15 exceeds"):
        validate_candidate(source, changed)


@pytest.mark.e2e
@pytest.mark.parametrize(("third", "profile", "markers"), [
    (("3f", "3d"), "DRA · extension 7", ("flags 0x07", "flags 0x05")),
    (("f9", "fb"), "Other · extension 31", ("Hex bytes 79 06 f9", "Hex bytes 79 06 fb")),
])
def test_distinguish_audio_profiles_before_removal(display_page, third, profile, markers):
    source = _edid(_cta(f"41 10 26 79 06 {third[0]} 79 06 {third[1]}"))
    page = _start(display_page, source)
    page.get_by_text("Show 2 audio formats", exact=True).click()
    rows = page.locator("#organizer .ew-record").filter(
        has=page.locator("summary", has_text="Show 2 audio formats"),
    ).locator(".ew-sublist .ew-row")
    assert rows.count() == 2
    descriptions = []
    for index, marker in enumerate(markers):
        row = rows.nth(index)
        label_text = row.locator(".ew-description strong").inner_text()
        caption_text = row.locator(".ew-description span").inner_text()
        description = f"{label_text} · {caption_text}"
        descriptions.append(description)
        assert profile in description and marker in description
    ui.control(page, "remove_audio_format").nth(1).click()
    ui.review(page, direct=True)
    assert ui.dialog(page).locator("#ew-title").inner_text() == "Remove " + descriptions[1]
    ui.accept(page)
    assert ui.current(page) == _edid(_cta(f"41 10 23 79 06 {third[0]}"))
    assert not display_page.bodies("/api/write") and not display_page.errors


def test_cru_other_audio_count_does_not_override_assigned_layouts():
    source = parse_edid(_edid(_cta("2c fb 84 38 fb 84 68 7b 04 58 78 04 60")))
    dra, pcm, mpeg, ac4 = source.cta.audio_data_block
    assert all(row.cru_channels is None for row in source.cta.audio_data_block)
    assert dra.max_channels == 4 and pcm.max_channels == 28
    assert mpeg.max_channels is None and mpeg.level == 3 and ac4.max_channels is None


@pytest.mark.e2e
@pytest.mark.parametrize(("wire", "label"), [
    ("80 04 ff", "Other · format 0 · 9 ch (CRU)"), ("fb 84 fd", "Other · extension 31 · 28 ch (CRU)"),
])
def test_cru_other_audio_count_matches_fields_editor_and_restore(display_page, wire, label):
    original = _edid(_cta(f"41 10 23 {wire}"))
    page = _start(display_page, original)
    page.get_by_text("Show 1 audio formats", exact=True).click()
    row = page.locator("#organizer .ew-record").filter(
        has=page.locator("summary", has_text="Show 1 audio formats"),
    ).locator(".ew-sublist .ew-row").first
    assert label in row.locator(".ew-description strong").inner_text()
    assert "48 kHz" in row.locator(".ew-description span").inner_text()
    page.get_by_role("button", name="Choose codec…").click()
    ui.set_field(page, "format_code", 15)
    ui.set_field(page, "format_code_extension", 7)
    _rejected(page, "Maximum channels is required")
    assert not display_page.bodies("/api/modify")
    ui.dismiss(page)
    ui.control(page, "remove_audio_format").click()
    ui.review(page, direct=True)
    ui.accept(page)
    menu = page.get_by_label("Reinsert original list…", exact=True)
    assert label in menu.locator("option").last.inner_text()
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
@pytest.mark.parametrize("original", ["07 04 aa", "7a 04 fb"])
def test_cru_other_can_be_repaired_to_an_assigned_codec_in_place(display_page, original):
    def document(sad):
        return _edid(_cta(f"29 09 07 01 {sad} 11 04 50"))

    page = _start(display_page, document(original))
    page.get_by_text("Show 3 audio formats", exact=True).click()
    page.get_by_role("button", name="Choose codec…").click()
    ui.set_field(page, "format_code", 15)
    ui.set_field(page, "format_code_extension", 7)
    ui.set_field(page, "channels", 2)
    ui.set_field(page, "sample_rates_khz", 48)
    ui.set_field(page, "format_flags", 0)
    repaired = document("79 04 38")
    _check_preview(page, repaired)
    ui.accept(page)
    assert ui.current(page) == repaired
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("channels", "wire"), [(1, "78 7f ff"), (17, "78 ff ff"), (32, "ff ff ff")])
def test_cru_extension_fields_cover_high_channel_bits(display_page, channels, wire):
    page = _start(display_page, _source("23 09 07 01").raw)
    page.get_by_text("Show 1 audio formats", exact=True).click()
    page.get_by_role("button", name="Add other format…").click()
    ui.set_field(page, "other_audio_input", "extension")
    assert ui.dialog(page).locator("[data-field=other_channels]").input_value() == "8"
    ui.set_field(page, "other_extension", 31)
    ui.set_field(page, "other_channels", 33)
    _rejected(page, "from 1 to 32")
    ui.set_field(page, "other_channels", channels)
    ui.set_field(page, "extension_flags", 8)
    _rejected(page, "from 0 to 7")
    ui.set_field(page, "extension_flags", 7)
    expected = _source("26 09 07 01 " + wire).raw
    assert "Unsupported CTA audio extension 31" in _check_preview(page, expected)
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize(("layout", "channels", "sad", "speakers"), [
    ("5.1", 6, "0d 04 01", "83 07 08 00"),
    ("legacy-5.1", 6, "7d 04 69", "83 0f 00 00"),
    ("7.1", 8, "7f 04 69", "83 0f 08 00"),
    ("legacy-7.1", 8, "0f 04 01", "83 4f 00 00"),
])
def test_cru_lpcm_layout_stays_in_selected_collection(embedded, layout, channels, sad, speakers):
    def document(audio, allocation=""):
        rows = f"23 11 04 50 41 10 {audio} e2 00 40 {allocation}"
        return _edid(_cta("41 04"), _nested("41 61", rows)) if embedded else _edid(_cta(rows))

    source = document("23 09 04 01")
    target = {"extension": 2, "collection": 1} if embedded else {"extension": 1}
    codec = {"format_code": 15, "format_code_extension": 13} if sad.endswith("69") else {"format_code": 1}
    params = {**codec, "channels": channels, "bit_depths": [16], "speaker_layout": layout, "record_index": 2}
    add = {**params, "position": 0, "sample_rates_khz": [48]}
    added = edit_document(source, [{**target, "type": "add_audio_format", "params": add}])
    assert added.raw == document(f"26 {sad} 09 04 01", speakers)
    edited = edit_document(source, [{**target, "type": "set_audio_format", "params": {**params, "index": 0}}])
    assert edited.raw == document(f"23 {sad}", speakers)
    validate_draft(added.raw)
    validate_draft(edited.raw)


def test_cru_lpcm_layout_requires_explicit_matching_channels_and_codec():
    source = _source("23 09 04 01")
    with pytest.raises(ValueError, match="Speaker Allocation Data Block"):
        mod.add_audio_format(source, 1, 8, [48], bit_depths=[16])
    with pytest.raises(ValueError, match="Speaker Allocation Data Block"):
        mod.set_audio_format(source, 0, channels=6)
    with pytest.raises(ValueError, match="speaker_layout"):
        mod.add_audio_format(source, 2, 8, [48], speaker_layout="7.1")
    for channels, layout in [(2, "stereo"), (4, "5.1"), (6, "7.1"), (8, "legacy-5.1"), (8, "other"), (8, True)]:
        with pytest.raises(ValueError, match="speaker_layout"):
            mod.set_audio_format(source, 0, channels=channels, speaker_layout=layout)
    other = parse_edid(_edid(_cta("23 07 04 ff")))
    with pytest.raises(ValueError, match="channels must be 1-8"):
        mod.set_audio_format(other, 0, format_code=1, bit_depths=[16], speaker_layout="7.1")
    ac3 = _source("23 15 04 50")
    converted = mod.set_audio_format(ac3, 0, format_code=1, bit_depths=[16], speaker_layout="5.1")
    assert converted.raw == _source("23 0d 04 01", "83 07 08 00").raw


@pytest.mark.parametrize("allocation", ["83 00 00 00", "83 00 00 18", "83 01 00 00", "83 01 00 00 83 03 00 00"])
def test_cru_lpcm_layout_never_replaces_a_local_or_remote_allocation(allocation):
    source = parse_edid(_edid(_cta("23 09 04 01"), _nested(allocation)))
    if allocation == "83 00 00 00":
        # D2.8: a sole all-zero Speaker Allocation block may be populated in place.
        populated = mod.set_audio_format(source, 0, channels=8, speaker_layout="7.1")
        assert populated.raw == _edid(_cta("23 0f 04 01"), _nested("83 0f 08 00"))
        added = mod.add_audio_format(
            source.with_cta_collection(2, 0), 1, 8, [48], bit_depths=[16], speaker_layout="7.1",
        )
        assert added.extension(2).raw == _nested("83 0f 08 00 23 0f 04 01")
    else:
        with pytest.raises(ValueError, match="already exists"):
            mod.set_audio_format(source, 0, channels=8, speaker_layout="7.1")
        with pytest.raises(ValueError, match="already exists"):
            mod.add_audio_format(source.with_cta_collection(2, 0), 1, 8, [48], bit_depths=[16], speaker_layout="7.1")
    if allocation.startswith("83 00"):
        with pytest.raises(ValueError, match="Speaker Allocation Data Block"):
            mod.set_audio_format(source, 0, channels=8)
    else:
        result = mod.set_audio_format(source, 0, channels=8)
        assert result.raw == _edid(_cta("23 0f 04 01"), _nested(allocation))


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("create", [False, True])
def test_cru_lpcm_layout_fits_or_refuses_both_changes(embedded, create):
    def document(rows):
        return _edid(_nested(rows.hex()) if embedded else _cta(rows.hex()))

    def edit(source):
        if embedded:
            source = source.with_cta_collection(1, 0)
        if create:
            return mod.add_audio_format(source, 1, 8, [48], bit_depths=[16], create=True, speaker_layout="legacy-7.1")
        return mod.set_audio_format(source, 0, channels=8, speaker_layout="legacy-7.1")

    needed = 8 if create else 4
    stereo = bytes.fromhex("23 09 04 01")
    rows = _filled_cta_lists(stereo, needed, embedded)
    audio = bytes.fromhex("23 0f 04 01")
    expected = (rows + audio if create else audio + rows[4:]) + bytes.fromhex("83 4f 00 00")
    assert edit(parse_edid(document(rows))).raw == document(expected)
    tight = document(_filled_cta_lists(stereo, needed - 1, embedded))
    unchanged = parse_edid(tight)
    with pytest.raises(ExtensionSpaceError, match="DisplayID payload exceeds" if embedded else "Not enough space"):
        edit(unchanged)
    assert unchanged.raw == tight


def test_cru_lpcm_layout_preserves_raw_hdmi_and_activation_checks():
    with pytest.raises(ValueError, match="Speaker Allocation Data Block"):
        validate_draft(_edid(_cta("23 0f 7f 07")))
    source = parse_edid(_edid(_cta("65 03 0c 00 10 00")))
    result = mod.add_audio_format(source, 15, 8, [48], format_code_extension=13, bit_depths=[16], speaker_layout="7.1")
    validate_draft(result.raw)
    with pytest.raises(ValueError, match="LPCM 3D audio requires"):
        validate_export(source.raw, result.raw)
    stereo = parse_edid(_edid(_cta("23 09 04 01")))
    surround = mod.set_audio_format(stereo, 0, channels=6, speaker_layout="legacy-5.1")
    validate_export(stereo.raw, surround.raw)
    with pytest.raises(ValueError, match="speaker allocation"):
        validate_candidate(stereo.raw, surround.raw)


@pytest.mark.e2e
@pytest.mark.parametrize("edit", [False, True])
def test_cru_lpcm_layout_is_reviewed_with_the_audio_edit(display_page, edit):
    original = _source("23 09 04 01").raw if edit else _source().raw
    page = _start(display_page, original)
    if edit:
        page.get_by_text("Show 1 audio formats", exact=True).click()
        ui.control(page, "set_audio_format").click()
        ui.set_field(page, "channels", 6)
        layout, expected = "5.1", _source("23 0d 04 01", "83 07 08 00").raw
    else:
        browser_workspace.select_option_matching(
            page.get_by_label("CTA controls…", exact=True), "Add audio format",
        )
        ui.set_field(page, "format_code", 1)
        _open_details(ui.dialog(page), "Compatibility defaults")
        ui.dialog(page).get_by_role("button", name="Use compatibility defaults", exact=True).click()
        layout, expected = "legacy-7.1", _source("23 0f 7f 07", "83 4f 00 00").raw
    choice = ui.dialog(page).locator("[data-field=speaker_layout]")
    assert choice.is_visible() and choice.input_value() == ""
    _rejected(page, "Speaker Allocation Data Block")
    assert ui.current(page) == original
    ui.set_field(page, "speaker_layout", layout)
    ui.set_field(page, "channels", 8 if edit else 6)
    assert choice.input_value() == ""
    ui.set_field(page, "channels", 6 if edit else 8)
    ui.set_field(page, "speaker_layout", layout)
    ui.set_field(page, "format_code", 2)
    assert choice.is_hidden()
    ui.set_field(page, "format_code", 1)
    assert choice.input_value() == ""
    ui.set_field(page, "speaker_layout", layout)
    _check_preview(page, expected)
    (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert operation["params"]["speaker_layout"] == layout
    ui.accept(page)
    assert ui.current(page) == expected
    page.get_by_text("Show 1 audio formats", exact=True).click()
    ui.control(page, "set_audio_format").click()
    assert choice.is_hidden()
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_cru_video_capability_preset_is_optional_and_creation_only(display_page):
    page = _start(display_page, _source().raw)
    menu = page.get_by_label("CTA controls…", exact=True)
    browser_workspace.select_option_matching(menu, "Video capability")
    ui.set_field(page, "ce_overunderscan", 1)
    _check_preview(page, _source("e2 00 01").raw)
    ui.dismiss(page)
    browser_workspace.select_option_matching(menu, "Video capability")
    preset = ui.dialog(page).get_by_role("button", name="Use standard video capability defaults")
    ui.set_field(page, "it_overunderscan", 2)
    ui.set_field(page, "qs", "false")
    preset.click()
    ui.set_field(page, "ce_overunderscan", 1)
    _check_preview(page, _source("e2 00 c1").raw)
    ui.accept(page)
    browser_workspace.select_option_matching(menu, "Video capability")
    assert preset.count() == 0
    ui.set_field(page, "qy", "false")
    _check_preview(page, _source("e2 00 41").raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("clear", [False, True])
def test_cru_hdr_luminance_clearing_is_explicit(display_page, clear):
    page = _start(display_page, _source("e6 06 05 01 80 60 14").raw)
    ui.control(page, "set_hdr_static").click()
    ui.set_field(page, "eotf_hlg", "true")
    toggle = ui.dialog(page).get_by_role("checkbox", name="Clear all optional luminance fields")
    _open_details(ui.dialog(page), "Numeric luminance codes")
    toggle.check()
    codes = ui.dialog(page).locator("[data-field=luminance_codes]")
    assert codes.is_hidden()
    if not clear:
        toggle.uncheck()
        assert codes.is_visible()
    _check_preview(page, _source("e3 06 0d 01" if clear else "e6 06 0d 01 80 60 14").raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_cru_speaker_and_colorimetry_presets_reset_staged_choices(display_page):
    page = _start(display_page, _source("83 01 00 a0").raw)
    ui.control(page, "set_speaker_allocation").click()
    d = ui.dialog(page)
    _open_details(d, "Legacy / Annex V presets & reserved bits")
    ui.set_field(page, "clear_reserved_bits", "true")
    d.get_by_role("button", name="Clear all", exact=True).click()
    assert not d.locator("[data-field=clear_reserved_bits]").is_checked()
    _open_details(d, "Legacy / Annex V presets & reserved bits")
    ui.set_field(page, "clear_reserved_bits", "true")
    d.get_by_role("button", name="Legacy 7.1", exact=True).click()
    _check_preview(page, _source("83 4f 00 00").raw)
    ui.accept(page)
    browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), "Colorimetry")
    _open_details(d, "Reserved metadata bits")
    ui.set_field(page, "allow_unassigned", "true")
    ui.set_field(page, "md2", "true")
    ui.set_field(page, "dci_p3", "true")
    d.get_by_role("button", name="Use standard defaults (xvYCC + MD0)", exact=True).click()
    assert d.locator("[data-field=md2]").is_disabled()
    assert not d.locator("[data-field=md2]").is_checked()
    assert not d.locator("[data-field=allow_unassigned]").is_checked()
    _check_preview(page, _source("83 4f 00 00", "e3 05 03 01").raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
def test_cru_vrr_range_only_remains_an_explicit_choice(display_page):
    source = _vrr_source(False)
    page = _start(display_page, source.raw)
    _menu(page, "VRR range")
    ui.set_field(page, "min_hz", 0)
    ui.set_field(page, "max_hz", 0)
    ui.set_field(page, "range_only", "true")
    _check_preview(page, mod.set_vrr_range(source, 0, 0, range_only=True).raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("action", "field"), [
    ("Display stream compression 1.2", "enabled"), ("HDMI Forum features", "dsc_1p2"),
])
def test_cru_dsc_independent_toggle_reviews_as_draft(display_page, action, field):
    page = _start(display_page, _dsc_profile(True, "ff 65 c5"))
    _menu(page, action)
    ui.set_field(page, field, "false")
    ui.set_field(page, "keep_dsc_fields", "true")
    expected = _dsc_profile(True, "7f 65 c5")
    assert "DSC format flags" in _check_preview(page, expected)
    ui.accept(page, draft=True)
    assert ui.current(page) == expected
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("code", "tail"), [("", "c0"), ("1", "c1"), ("63", "ff")])
def test_cru_chunk_code_preserves_reserved_bits_and_uses_physical_units(display_page, code, tail):
    page = _start(display_page, _dsc_profile(False, "ff 65 c5"))
    _menu(page, "Maximum DSC chunk")
    _open_details(ui.dialog(page), "Compatibility / chunk code input")
    ui.set_field(page, "chunk_input", "code")
    assert ui.dialog(page).locator("[data-field=chunk_code]").input_value() == "5"
    for invalid in ("0", "64"):
        ui.set_field(page, "chunk_code", invalid)
        _rejected(page, "from 1 to 63")
    ui.set_field(page, "chunk_code", code)
    _check_preview(page, _dsc_profile(False, "ff 65 " + tail))
    (operation,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert operation["params"]["chunk_kb"] == (int(code) + 1 if code else 0)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("scdb", [False, True])
def test_cru_blank_chunk_makes_short_dsc_group_readable(display_page, scdb):
    page = _start(display_page, _dsc_profile(scdb, "80 65"))
    _menu(page, "Maximum DSC chunk")
    _open_details(ui.dialog(page), "Compatibility / chunk code input")
    ui.set_field(page, "chunk_input", "code")
    assert ui.dialog(page).locator("[data-field=chunk_code]").input_value() == ""
    _check_preview(page, _dsc_profile(scdb, "80 65 00"))
    (step,) = display_page.bodies("/api/modify")[-1]["modifications"]
    assert step["params"]["chunk_kb"] == 0 and step["params"]["cru_packing"] is True
    assert not display_page.bodies("/api/write")


@pytest.mark.parametrize("embedded", [False, True])
def test_cru_repeated_tv_entries_keep_map_slots_and_require_draft(embedded):
    def document(records):
        return _edid(_nested(records) if embedded else _cta(records))

    def change(raw, operation, **params):
        step = {"type": operation, "extension": 1, "params": {"record_index": 0, **params}}
        if embedded:
            step["collection"] = 0
        return edit_document(raw, [step]).raw

    source = document("42 90 04 e2 0f 01 e2 0d 10")
    repeated = document("43 10 90 04 e2 0f 02 e2 0d 10")
    with pytest.raises(ValueError, match="already present"):
        change(source, "add_video_mode", vic=16, position=0, allow_unassigned=True)
    assert change(source, "add_video_mode", vic=16, position=0, allow_repeats=True) == repeated
    assert change(repeated, "remove_video_mode", vic=16, index=0) == source
    assert change(source, "set_video_mode", index=1, vic=16, allow_repeats=True) == document(
        "42 90 10 e2 0f 01 e2 0d 10"
    )
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    validate_draft(repeated)
    for report_fn in (validate_export_report, validate_candidate_report):
        rep = report_fn(source, repeated)
        assert any(i.tier == "spec_profile" and "Repeated CTA VIC 16" in i.message for i in rep.warnings)
        assert report_fn(repeated, repeated).ok


def test_cru_repeated_420_entries_keep_native_selection_and_conflicts():
    source = parse_edid(_edid(_cta("41 10 e2 0e 04")))
    mixed = mod.add_video_mode(source, 4, y420_only=True, record_index=1, native=True, allow_repeats=True)
    assert mixed.raw == _edid(_cta("41 10 e3 0e 04 84"))
    assert mod.remove_video_mode(mixed, 4, y420_only=True, record_index=1, index=1).raw == source.raw
    with pytest.raises(ValueError, match="mixed native"):
        mod.set_y420_video_modes(mixed, [4], allow_repeats=True)
    with pytest.raises(ValueError, match="already present"):
        mod.add_video_mode(source, 16, y420_only=True, allow_repeats=True)
    with pytest.raises(ValueError, match="already present"):
        mod.add_video_mode(source, 4, allow_repeats=True)
    with pytest.raises(ValueError, match="unique"):
        mod.set_y420_video_modes(source, [4, 4])
    with pytest.raises(ValueError, match="absent from regular"):
        mod.set_y420_video_modes(source, [16, 16], allow_repeats=True)
    repeated = mod.set_y420_video_modes(source, [4, 4], allow_repeats=True)
    assert repeated.raw == _edid(_cta("41 10 e3 0e 04 04"))
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    validate_draft(mixed.raw)
    for report_fn in (validate_export_report, validate_candidate_report):
        rep = report_fn(source.raw, mixed.raw)
        assert any(i.tier == "spec_profile" and "Repeated CTA VIC 4" in i.message for i in rep.warnings)


def test_cru_repeated_hdmi_codes_keep_alias_length_and_assignment_checks():
    source = parse_edid(_edid(_cta("41 5f 65 03 0c 00 10 00")))
    with pytest.raises(ValueError, match="Duplicate HDMI VIC"):
        mod.set_hdmi_vics(source, [1, 1], allow_unassigned=True)
    with pytest.raises(ValueError, match="matching CTA VICs"):
        mod.set_hdmi_vics(source, [2, 2], allow_repeats=True)
    with pytest.raises(ValueError, match="codes 1-4"):
        mod.set_hdmi_vics(source, [0, 0], allow_repeats=True)
    with pytest.raises(ValueError, match="encoded length"):
        mod.set_hdmi_vics(source, [1] * 8, allow_repeats=True)
    repeated = mod.set_hdmi_vics(source, [1] * 7, allow_repeats=True)
    validate_draft(repeated.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Duplicate HDMI VIC"):
            check(source.raw, repeated.raw)


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("regular, restricted, permission, issue", [
    ("42 10 90", "e3 0e 10 90", "allow_repeats", "Repeated CTA VIC 16"),
    ("45 00 80 dc fe ff", "e6 0e 00 80 dc fe ff", "allow_unassigned", "Unknown standard video code"),
])
def test_cru_tv_conversion_requires_consent_and_stays_offline(embedded, regular, restricted, permission, issue):
    def document(wire):
        rows = "41 04 " + wire + " e2 00 40"
        return _edid(_nested(rows) if embedded else _cta(rows))

    target = {"group": "video", "block": 1, "index": 1}
    if embedded:
        target["collection_index"] = 0
    for action, source, expected in (
        ("to-y420", document(regular), document(restricted)),
        ("to-video", document(restricted), document(regular)),
    ):
        params = {**target, "action": action}
        with pytest.raises(ValueError, match="offline draft"):
            mod.edit_list(parse_edid(source), **params)
        with pytest.raises(ValueError, match="boolean"):
            mod.edit_list(parse_edid(source), **params, **{permission: 1})
        params[permission] = True
        result = edit_document(source, [{"type": "edit_list", "params": params}])
        assert result.raw == expected
        from edid_wizard.validation import validate_candidate_report, validate_export_report

        validate_draft(result.raw)
        if permission == "allow_repeats":
            # D3.16: repeated CTA VICs are spec_profile warnings.
            for report_fn in (validate_export_report, validate_candidate_report):
                rep = report_fn(source, result.raw)
                assert any(i.tier == "spec_profile" and issue in i.message for i in rep.warnings)
        else:
            for check in (validate_export, validate_candidate):
                with pytest.raises(ValueError, match=issue):
                    check(source, result.raw)
    with pytest.raises(ValueError, match="TV resolution list conversion"):
        mod.edit_list(parse_edid(source), "standard", "clear", **{permission: True})


def test_cru_tv_conversion_moves_all_slots_and_relinks_siblings():
    # The map and HDMI 3D refer to VIC 97. Preference 254 addresses Type VIII independently of byte FE.
    hdmi = "6b 03 0c 00 10 00 00 44 20 80 01 "
    refs = " e3 23 01 48 e2 0d fe"
    original = _edid(_cta("43 90 10 fe " + hdmi + "30"), _nested("41 61 e2 0f 08" + refs))
    expected = _edid(_cta("e4 0e 90 10 fe " + hdmi + "00"), _nested("41 61 e2 0f 01" + refs))
    options = {"block": 1, "index": 0, "allow_unassigned": True, "allow_repeats": True}
    result = mod.edit_list(parse_edid(original), "video", "to-y420", **options)
    assert result.raw == expected
    validate_draft(result.raw)
    assert mod.edit_list(result, "video", "to-video", **options).raw == original


@pytest.mark.parametrize("wire, issue", [
    ("42 90 10 41 10", "across CTA lists"),
    ("42 ff ff 41 ff", "across CTA lists"),
    ("42 90 10 e2 0f 02", "capability map"),
    ("42 90 10 6b 03 0c 00 10 00 00 44 20 80 01 10", "HDMI 3D"),
    ("42 5f 5f 6b 03 0c 00 10 00 00 44 20 00 20 01", "HDMI resolution"),
])
def test_cru_tv_conversion_consent_keeps_link_and_round_trip_checks(wire, issue):
    original = _edid(_cta(wire))
    source = parse_edid(original)
    with pytest.raises(ValueError, match=issue):
        mod.edit_list(source, "video", "to-y420", block=1, index=0, allow_unassigned=True, allow_repeats=True)
    assert source.raw == original


def test_cru_tv_conversion_round_trips_padded_video_list():
    # D2.2: trailing zero padding no longer blocks semantic round-trip conversion.
    original = _edid(_cta("41 ff 00"))
    source = parse_edid(original)
    converted = mod.edit_list(source, "video", "to-y420", block=1, index=0, allow_unassigned=True)
    assert converted.cta.records[0].tag == 7
    from edid_wizard.layout import cta_records

    restored = mod.edit_list(converted, "video", "to-video", block=1, index=0, allow_unassigned=True)
    assert [r.wire for r in cta_records(restored.cta.raw)] == [r.wire for r in cta_records(source.cta.raw)]


@pytest.mark.e2e
def test_cru_tv_conversion_confirms_each_exception_in_both_directions(display_page):
    original = _edid(_cta("43 10 90 ff"))
    expected = _edid(_cta("e4 0e 10 90 ff"))
    page = _start(display_page, original)
    for label, action, result in (
        ("Convert to 4:2:0 only", "to-y420", expected),
        ("Convert to regular TV resolutions", "to-video", original),
    ):
        page.get_by_role("button", name=label, exact=True).click()
        d = ui.dialog(page)
        _open_details(d, "Compatibility / offline draft options")
        assert d.locator("[data-field=allow_unassigned]").input_value() == ""
        assert d.locator("[data-field=allow_repeats]").input_value() == ""
        ui.set_field(page, "allow_repeats", "true")
        _rejected(page, "allow unassigned codes")
        ui.set_field(page, "allow_repeats", "false")
        ui.set_field(page, "allow_unassigned", "true")
        _rejected(page, "allow repeated codes")
        ui.set_field(page, "allow_repeats", "true")
        _check_preview(page, result)
        step, = display_page.bodies("/api/modify")[-1]["modifications"]
        assert step == {"type": "edit_list", "params": {
            "group": "video", "action": action, "block": 1, "index": 0,
            "allow_repeats": True, "allow_unassigned": True,
        }}
        ui.accept(page, draft=True)
        assert ui.current(page) == result
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_cru_repeated_tv_byte_requires_explicit_draft(display_page):
    source = _edid(_cta("41 10"))
    page = _start(display_page, source)
    page.get_by_text("Show 1 resolutions", exact=True).click()
    page.get_by_role("button", name="Add TV resolution", exact=True).click()
    _open_details(ui.dialog(page), "Compatibility / numeric byte input")
    ui.set_field(page, "tv_input", "byte")
    ui.set_field(page, "tv_byte", 144)
    _rejected(page, "already present")
    _open_details(ui.dialog(page), "Compatibility / offline draft options")
    ui.set_field(page, "allow_repeats", "true")
    expected = _edid(_cta("42 10 90"))
    assert "Repeated CTA VIC 16" in _check_preview(page, expected)
    ui.accept(page)
    assert ui.current(page) == expected
    assert not display_page.bodies("/api/write") and not display_page.errors


@pytest.mark.e2e
def test_cru_other_can_start_a_new_list_with_no_named_format(display_page):
    source = _source("41 10")
    page = _start(display_page, source.raw)
    browser_workspace.select_option_matching(
        page.get_by_label("CTA controls…", exact=True), "New list with other audio format",
    )
    ui.set_field(page, "other_audio_input", "other")
    ui.set_field(page, "other_flags", 256)
    _rejected(page, "from 0 to 255")
    ui.set_field(page, "other_flags", 0)
    assert "Unsupported CTA audio format 0" in _check_preview(page, _source("41 10", "23 07 7f 00").raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("forum", "action"), [
    (False, "Add HDMI support"), (True, "Add HDMI Forum capabilities"),
])
def test_cru_hdmi_default_controls_review_exact_wire_bytes(display_page, forum, action):
    legacy = "67 03 0c 00 00 00 00 44"
    source = _source(legacy) if forum else _source()
    page = _start(display_page, source.raw)
    browser_workspace.select_option_matching(page.get_by_label("CTA controls…", exact=True), action)
    ui.set_field(page, "cru_defaults", "true")
    expected = _source(legacy, "67 d8 5d c4 01 78 80 00") if forum else _source(legacy)
    _check_preview(page, expected.raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize("forum", [False, True], ids=["deep-color", "forum"])
def test_hdmi_compatibility_labels_select_the_intended_wire_fields(display_page, forum):
    legacy = "67 03 0c 00 00 00 00 44"
    extended = "67 d8 5d c4 01 78 80 00"
    source = _source(legacy, extended)
    page = _start(display_page, source.raw)
    _menu(page, "HDMI Forum features" if forum else "HDMI deep color")
    dialog = ui.dialog(page)
    if forum:
        enable = ["SCDC read requests", "4:2:0 deep color (10 bpc)"]
        for caption in ("3D OSD disparity", "Fast Vactive (FVA)", "DSC native 4:2:0", "DSC 16 bpc"):
            assert dialog.get_by_label(caption, exact=True).is_visible()
        expected = _source(legacy, "67 d8 5d c4 01 78 c0 01")
    else:
        enable = ["Supports ACP/ISRC", "Supports dual-link DVI", "30-bit deep color (10 bpc)"]
        expected = _source("67 03 0c 00 00 00 91 44", extended)
    for caption in enable:
        control = dialog.get_by_label(caption, exact=True)
        if forum:
            control.select_option("true")
        else:
            control.select_option("true")
    _check_preview(page, expected.raw)
    assert not display_page.bodies("/api/write")


@pytest.mark.e2e
@pytest.mark.parametrize(("title", "name", "preset"), [
    ("HDMI TMDS clock", "clock_mhz", 340), ("Max TMDS character rate", "rate_mhz", 600),
])
def test_cru_tmds_presets_leave_content_flags_and_frl_intact(display_page, title, name, preset):
    def profile(clock, rate):
        return _source(f"68 03 0c 00 10 00 00 {clock:02x} 0f", f"67 d8 5d c4 01 {rate:02x} 80 30").raw

    page = _start(display_page, profile(50, 100))
    _menu(page, title)
    d = ui.dialog(page)
    d.get_by_role("button", name="Clear maximum").click()
    assert d.locator(f"[data-field={name}]").input_value() == "0"
    d.get_by_role("button", name=f"Standard max ({preset} MHz)").click()
    assert d.locator(f"[data-field={name}]").input_value() == str(preset)
    _open_details(d, "Compatibility / offline draft options")
    assert d.locator("[data-field=allow_unassigned]").input_value() == ""
    _check_preview(page, profile(68, 100) if preset == 340 else profile(50, 120))
    assert not display_page.bodies("/api/write")
