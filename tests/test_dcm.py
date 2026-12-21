"""Display Color Management (DCM) 1.0, §§2–4. Coefficients are signed hundredths on the wire."""

import pytest

from edid_wizard import cli
from edid_wizard.diff import compare_documents
from edid_wizard.editor import edit_document, editor_catalog, inspect_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier import remove_display_descriptor, set_display_color_management
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests import browser_workspace
from tests.test_delivery import _display
from tests.test_organizer_browser import accept, current, dialog, review, set_field, start

browser = browser_workspace.browser
display_page = browser_workspace.display_page

# DCM 1.0 §4 worked example. The sign of blue a3 distinguishes signed from unsigned decoding.
_EXAMPLE = bytes.fromhex("00 00 00 f9 00 03 18 02 75 04 41 07 0e 0d eb ff fe 03")
_VALUES = dict(red_a3=5.36, red_a2=11.41, green_a3=18.57, green_a2=33.42, blue_a3=-0.21, blue_a2=10.22)
_EMPTY = b"\0\0\0\x10" + bytes(14)
_SET = "set_display_color_management"


def _document(row=_EXAMPLE, *, revision=4):
    base = bytearray(_display())
    base[19] = revision
    base[90:108] = row
    # Release A1 requires a monitor name and range in addition to the preferred timing.
    base[108:126] = b"\0\0\0\xfc\0" + b"DCM panel\n".ljust(13, b" ") if revision == 3 else _EMPTY
    return checksum_block(base)


@pytest.mark.parametrize("revision", [3, 4])
def test_dcm_signed_rgb_and_human_inspection(tmp_path, capsys, revision):
    raw = _document(revision=revision)
    edid = parse_edid(raw)
    row = edid.base.descriptors[2]
    assert row.raw == _EXAMPLE
    assert row.dcm_coefficients == ((536, 1141), (1857, 3342), (-21, 1022))
    slots = inspect_document(edid)["base"]["descriptors"]
    assert slots[2]["dcm_coefficients"] == [[536, 1141], [1857, 3342], [-21, 1022]]
    assert slots[2]["raw"] == _EXAMPLE.hex() and "dcm_coefficients" not in slots[3]
    path = tmp_path / "dcm.bin"
    path.write_bytes(raw)
    assert cli.main(["inspect", str(path)]) == 0
    assert (
        "Display Color Management (slot 3): Red a3 5.36, a2 11.41 · Green a3 18.57, a2 33.42 · Blue a3 -0.21, a2 10.22"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize("revision", [3, 4])
def test_dcm_catalog_plan_and_signed_extremes_keep_physical_slot(revision):
    source = _document(_EMPTY, revision=revision)
    assert editor_catalog()["operations"][_SET] == {
        "section": "base",
        "params": {
            "slot": {"type": "int", "required": True},
            **{key: {"type": "float", "required": True} for key in _VALUES},
        },
    }
    result = edit_document(source, [{"type": _SET, "params": {"slot": 2, **_VALUES}}])
    assert result.raw == _document(revision=revision)
    validate_export(source, result.raw)
    validate_candidate(source, result.raw)
    assert set_display_color_management(result, 2, **_VALUES) is result
    assert remove_display_descriptor(result, 2).raw == source
    changed = set_display_color_management(result, 2, **{**_VALUES, "blue_a3": -327.68, "blue_a2": 327.67})
    assert changed.raw == _document(_EXAMPLE[:14] + bytes.fromhex("00 80 ff 7f"), revision=revision)
    assert compare_documents(result, changed)["field_diffs"] == [
        {"field": "base.descriptors[2].dcm.blue_a3", "original": -0.21, "modified": -327.68},
        {"field": "base.descriptors[2].dcm.blue_a2", "original": 10.22, "modified": 327.67},
    ]


@pytest.mark.parametrize(("revision", "row"), [
    (0, _EXAMPLE), (1, _EXAMPLE), (2, _EXAMPLE),
    (3, _EXAMPLE[:5] + b"\x02" + _EXAMPLE[6:]),
    (4, _EXAMPLE[:5] + b"\x02" + _EXAMPLE[6:]),
    (4, _EXAMPLE[:4] + b"\x01" + _EXAMPLE[5:]),
    (4, _EXAMPLE[:2] + b"\x01" + _EXAMPLE[3:]),
])
def test_unknown_dcm_stays_opaque(revision, row):
    raw = _document(row, revision=revision)
    edid = parse_edid(raw)
    assert edid.base.descriptors[2].dcm_coefficients is None
    slot = inspect_document(edid)["base"]["descriptors"][2]
    assert slot["raw"] == row.hex() and "dcm_coefficients" not in slot
    with pytest.raises(ValueError, match="color management"):
        set_display_color_management(edid, 2, **_VALUES)
    assert edid.raw == raw
    if revision == 4:
        changed = set_display_color_management(edid, 3, **_VALUES)
        assert changed.raw[90:126] == row + _EXAMPLE


def test_dcm_rejects_occupied_slots_and_unrepresentable_coefficients():
    edid = parse_edid(_document())
    for slot in (0, 1):
        with pytest.raises(ValueError, match="unused slot"):
            set_display_color_management(edid, slot, **_VALUES)
    for value in (-327.69, 327.68, 0.001, True, float("nan")):
        with pytest.raises(ValueError, match="green_a2"):
            set_display_color_management(edid, 2, **{**_VALUES, "green_a2": value})
    assert edid.raw == _document()


@pytest.mark.e2e
@pytest.mark.parametrize("revision", [3, 4])
def test_dcm_add_review_and_edit_in_one_descriptor_slot(display_page, revision):
    page = start(display_page, _document(_EMPTY, revision=revision))
    slots = page.get_by_text("Four descriptor slots", exact=True)
    row = page.locator("#organizer .ew-row", has_text="Slot 3 ·")
    slots.click()
    row.get_by_role("button", name="Add color management").click()
    for name, value in _VALUES.items():
        set_field(page, name, value)
    review(page)
    assert display_page.bodies("/api/modify")[-1]["modifications"] == [
        {"type": _SET, "params": {"slot": 2, **_VALUES}},
    ]
    accept(page)
    assert current(page) == _document(revision=revision)
    fields = page.locator("#document-fields")
    group = fields.get_by_text("Descriptors (4)", exact=True)
    group.click()
    item = group.locator("..").get_by_text("Item 3", exact=True)
    item.click()
    item.locator("..").get_by_text("Display color management", exact=True).click()
    coefficient = item.locator("..").get_by_role("rowheader", name="Blue a3").locator("..")
    assert coefficient.get_attribute("title") == "Byte offsets 104–105"
    assert coefficient.locator("td").inner_text() == "-0.21"
    slots.click()
    assert "Blue a3 -0.21" in row.inner_text()
    row.get_by_role("button", name="Edit", exact=True).click()
    assert dialog(page).locator('[data-field="blue_a3"]').input_value() == "-0.21"
    set_field(page, "blue_a3", "-0.22")
    review(page)
    accept(page)
    assert current(page) == _document(_EXAMPLE[:14] + b"\xea" + _EXAMPLE[15:], revision=revision)
