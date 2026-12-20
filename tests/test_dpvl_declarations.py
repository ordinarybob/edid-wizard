"""DPVL-EXT is preserved as opaque data. Its EDID revision is independently checkable."""

import pytest

from edid_wizard._capabilities import check_declarations
from edid_wizard.editor import review_document
from edid_wizard.modifier import serialize, set_monitor_name
from edid_wizard.parser import parse_edid
from edid_wizard.parser.base import base_declaration_issues
from tests.test_edid_fields_checks import _block, _source

_DPVL = _block(b"\x60" + bytes(range(1, 127)))
_ISSUE = "DPVL-EXT (0x60) requires EDID 1.3 or newer."


@pytest.mark.parametrize("revision", [0, 1, 2])
def test_dpvl_rejects_new_and_additional_legacy_declarations(revision):
    clean = _source(revision, extensions=())
    single = _source(revision, extensions=(_DPVL,))
    duplicate = _source(revision, extensions=(_DPVL, _DPVL))
    assert list(base_declaration_issues(duplicate)) == [_ISSUE, _ISSUE]
    for before, after in ((clean, single), (single, duplicate)):
        with pytest.raises(ValueError, match=r"DPVL-EXT .*requires EDID 1\.3"):
            check_declarations(before, after)
    check_declarations(duplicate, single)
    assert _ISSUE in review_document(clean.raw, single.raw)["new_warnings"]


@pytest.mark.parametrize("revision", [2, 3, 4])
def test_dpvl_round_trip_and_unrelated_edit_preserve_opaque_data(revision):
    source = _source(revision, extensions=(_DPVL,))
    assert source.extension(1).decoded is None
    assert source.extension(1).error is None
    assert serialize(source) == source.raw
    updated = set_monitor_name(source, "Panel B")
    assert updated.raw != source.raw
    assert serialize(updated)[128:] == _DPVL
    check_declarations(source, updated)
    review = review_document(source.raw, updated.raw)
    assert (_ISSUE in review["existing_warnings"]) == (revision < 3)
    assert _ISSUE not in review["new_warnings"]
    assert review["can_draft"]
    assert not review["valid_export"] and not review["can_activate"]
    assert any("Unrecognized timing content in extension 0x60" in error for error in review["errors"])


def test_dpvl_does_not_apply_edid_1_rules_to_an_unknown_version():
    source = _source(2, extensions=(_DPVL,))
    base = bytearray(source.raw[:127])
    base[18] = 2
    document = parse_edid(_block(base) + _DPVL)
    assert _ISSUE not in base_declaration_issues(document)
