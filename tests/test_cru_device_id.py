"""Combined CRU device ID entry, offline raw codes and exact identity reset."""

import pytest

from edid_wizard.editor import edit_document, review_document
from edid_wizard.modifier import edit_list, set_manufacturer_id, set_model_code, set_serial_number
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests import test_organizer_browser as expert
from tests.test_cru_interchange_parity import _block, _edid
from tests.test_editor import op

browser = expert.browser
display_page = expert.display_page


def test_model_change_requires_clear_reserved_manufacturer_bit():
    raw = _edid(_block(bytes.fromhex("02 03 0b 00 41 01 e4 21 56 34 12")))
    original = _block(raw[:8] + bytes.fromhex("8d 24") + raw[10:127]) + raw[128:]
    doc = parse_edid(original)
    validate_export(original, set_serial_number(doc, 123).raw)
    with pytest.raises(ValueError, match="reserved bit"):
        validate_export(original, set_model_code(doc, 777).raw)
    repaired = set_manufacturer_id(doc, "CID0309", cru_device_id=True)
    assert repaired.raw[8:12] == bytes.fromhex("0d 24 09 03")
    assert repaired.raw[128:] == raw[128:]
    validate_export(original, repaired.raw)


def test_combined_cru_id_is_one_edit_and_preserves_the_numeric_serial():
    source = _edid()
    result = edit_document(source, [
        op("set_manufacturer_id", manufacturer_id=" del40a8 ", cru_device_id=True),
    ])
    expected = _block(source[:8] + bytes.fromhex("10 ac a8 40") + source[12:127])
    assert result.raw == expected
    validate_export(source, result.raw)
    with pytest.raises(ValueError, match="differs from the target"):
        validate_candidate(source, result.raw)
    changed = set_serial_number(result, 0xFFFFFFFF)
    restored = edit_list(changed, "identity", "reset", source=source)
    assert restored.raw == set_serial_number(parse_edid(source), 0xFFFFFFFF).raw


@pytest.mark.parametrize(("device", "wire"), [
    ("@@@0000", "00 00 00 00"), ("@A_1234", "00 3f 34 12"), ("___FFFF", "7f ff ff ff"),
])
def test_reserved_pnp_codes_require_a_confirmed_cru_draft(device, wire):
    source = _edid()
    original = parse_edid(source)
    with pytest.raises(ValueError, match="Confirm nonletter"):
        set_manufacturer_id(original, device, cru_device_id=True)
    step = op("set_manufacturer_id", manufacturer_id=device, cru_device_id=True, allow_nonletters=True)
    result = edit_document(source, [step])
    assert result.raw == _block(source[:8] + bytes.fromhex(wire) + source[12:127])
    assert result.base.manufacturer_id == device[:3]
    report = review_document(source, result.raw)
    assert report["can_draft"] and not report["valid_export"] and not report["can_activate"]
    with pytest.raises(ValueError):
        validate_candidate(source, result.raw)
    with pytest.raises(ValueError, match="nonletter"):
        validate_export(result.raw, set_model_code(result, 777).raw)
    assert edit_list(result, "identity", "reset", source=source).raw == source


@pytest.mark.parametrize("device", ["@AB", "A_B", "DEL40A8", "ABC01", "ABC+123", "ABC12Z4", "A1B1234", "ßA1234"])
def test_combined_device_id_does_not_weaken_the_three_letter_control(device):
    original = parse_edid(_edid())
    with pytest.raises(ValueError):
        set_manufacturer_id(original, device)
    with pytest.raises(ValueError):
        set_manufacturer_id(original, device, allow_nonletters=True)
    with pytest.raises(ValueError):
        set_manufacturer_id(original, device, cru_device_id=True, allow_nonletters=True)


@pytest.mark.e2e
def test_browser_combined_device_id_review_consent_and_reset(display_page):
    original = _edid()
    page = expert.start(display_page, original)
    open_id = page.get_by_role("button", name="Device ID…", exact=True)
    open_id.click()
    form = expert.dialog(page)
    field = form.locator("[data-field=cru_device_id]")
    consent = form.locator("[data-field=allow_nonletters]")
    assert field.input_value() == "ACM1234" and consent.is_hidden()
    field.fill("del40a8")
    assert "Device ID DEL40A8" in expert.review(page)
    assert expert.current(page) == original
    expert.accept(page)
    saved = expert.current(page)
    assert saved[8:12] == bytes.fromhex("10 ac a8 40")
    open_id.click()
    assert field.input_value() == "DEL40A8"
    field.fill("@A_1234")
    consent.check()
    field.fill("@A_1235")
    assert not consent.is_checked()
    form.get_by_role("button", name="Review changes").click()
    assert "Confirm reserved manufacturer" in form.locator(".ew-error").inner_text()
    assert expert.current(page) == saved
    consent.check()
    assert "require an offline draft" in expert.review(page)
    expert.accept(page, draft=True)
    assert expert.current(page)[8:12] == bytes.fromhex("00 3f 35 12")
    assert page.locator("#mod-write-btn").is_disabled()
    page.locator('#organizer [data-prop="identity"] select[aria-label="More…"]').select_option(label="Reset product ID")
    expert.review(page, direct=True)
    expert.accept(page)
    assert expert.current(page) == original
    assert not display_page.bodies("/api/write") and not display_page.bodies("/api/persist")
