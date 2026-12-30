"""CRU 1.5.3 replaces bytes 35–37. Ordinary EDID edits preserve the low seven bits."""

import pytest

from edid_wizard.editor import edit_document, editor_catalog
from edid_wizard.modifier import edit_list, set_established_timings, set_serial_number
from edid_wizard.parser import parse_edid
from tests import test_organizer_browser as ui
from tests.test_cru_interchange_parity import _block, _edid
from tests.test_editor import op
from tests.test_list_browser import _action

browser = ui.browser
display_page = ui.display_page


def _flags(wire, raw=None):
    raw = raw or _edid()
    return _block(raw[:35] + bytes.fromhex(wire) + raw[38:127]) + raw[128:]


def test_cru_established_individual_flags_all_and_none():
    source = _flags("ff ff ff")
    presets = editor_catalog()["cru_established"]
    assert len(presets) == 11
    for timings, wire in [
        (presets, "2f cf 00"), ([], "00 00 00"), (["640x480@60", "1024x768@70"], "20 04 00"),
    ]:
        result = edit_document(source, [op("set_established_timings", timings=timings, cru_mask=True)])
        assert result.raw == _flags(wire)
    original = parse_edid(source)
    assert set_established_timings(original, presets).raw == _flags("2f cf 7f")
    assert set_established_timings(original, ["1152x870@75"]).raw == _flags("00 00 ff")
    with pytest.raises(ValueError, match="11 CRU"):
        set_established_timings(original, ["1152x870@75"], cru_mask=True)
    with pytest.raises(ValueError, match="boolean"):
        set_established_timings(original, [], cru_mask=1)


def test_cru_established_masked_and_exact_resets_preserve_other_edits():
    source = _flags("a0 20 ad")
    changed = set_serial_number(parse_edid(source), 12345)
    ordinary = edit_list(changed, "established", "clear")
    assert ordinary.raw == _flags("00 00 2d", changed.raw)
    cleared = edit_list(changed, "established-cru", "clear")
    assert cleared.raw == _flags("00 00 00", changed.raw)
    assert edit_list(cleared, "established", "reset", source=source).raw == _flags("a0 20 80", changed.raw)
    masked = edit_list(cleared, "established-cru", "reset", source=source)
    assert masked.raw == _flags("20 00 00", changed.raw)
    assert edit_list(masked, "established-bytes", "reset", source=source).raw == changed.raw
    with pytest.raises(ValueError, match="original EDID"):
        edit_list(changed, "established-bytes", "clear")


@pytest.mark.e2e
def test_browser_cru_established_presets_replace_three_bytes_only_on_request(display_page):
    source = _flags("a0 20 ad")
    page = ui.start(display_page, source)
    page.get_by_label("Established list actions", exact=True).select_option(label="Edit preset modes…")
    form = ui.dialog(page)
    assert form.get_by_role("checkbox").count() == 11
    assert form.get_by_role("checkbox", checked=True).count() == 1
    form.get_by_role("checkbox", name="640x480 · 60 Hz", exact=True).uncheck()
    form.get_by_role("checkbox", name="1280x1024 · 75 Hz", exact=True).check()
    assert "all seven manufacturer bits" in ui.review(page)
    assert ui.current(page) == source
    ui.accept(page)
    assert ui.current(page) == _flags("00 01 00")
    for action, wire in [
        ("Restore all 3 bytes", "a0 20 ad"), ("All 11 preset modes", "2f cf 00"),
        ("Restore all 3 bytes", "a0 20 ad"), ("Clear all 3 established bytes", "00 00 00"),
        ("Reset preset modes", "20 00 00"), ("Restore all 3 bytes", "a0 20 ad"),
        ("None", "00 00 2d"), ("Reset list", "a0 20 ad"),
    ]:
        _action(page, "Established", action)
        assert ui.current(page) == _flags(wire)
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")
