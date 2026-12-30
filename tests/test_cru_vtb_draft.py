"""CRU can write VTB standard rows before all eight base slots have been filled."""

import json

import pytest

from edid_wizard import cli
from edid_wizard.editor import edit_document, review_document
from edid_wizard.modifier import edit_list, set_standard_timings
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export, validated_document
from tests.test_cru_interchange_parity import _DTD, _block, _edid

_CVT = bytes.fromhex("7f 14 29")
_PAIR = bytes.fromhex("d1 c0")
_BASE = [(1280, "16:9", hz) for hz in range(60, 68)]
_ROWS = [(1920, "16:9", 60)]
_PRIORITY = "eight base standard"


def _vtb(pairs=b"", *, detailed=0, cvt=0):
    return _block(bytes([16, 1, detailed, cvt, len(pairs) // 2]) + _DTD * detailed + _CVT * cvt + pairs)


@pytest.mark.parametrize("used", [0, 1, 7])
def test_vtb_partial_base_add_and_edit_preserve_other_lists(used):
    empty = parse_edid(_edid(_vtb(detailed=1, cvt=1)))
    source = set_standard_timings(empty, _BASE[:used])
    with pytest.raises(ValueError, match=_PRIORITY):
        set_standard_timings(source, _ROWS, target="vtb")
    added = set_standard_timings(source, _ROWS, target="vtb", allow_partial_base=True)
    assert added.raw == source.base.raw + _vtb(_PAIR, detailed=1, cvt=1)
    edited = set_standard_timings(added, _BASE[:1], target="vtb", allow_partial_base=True)
    assert edited.raw == source.base.raw + _vtb(bytes.fromhex("81 c0"), detailed=1, cvt=1)
    assert edit_list(edited, "standard", "clear", block=1).raw == source.raw
    for original, draft in ((source.raw, added.raw), (added.raw, edited.raw)):
        review = review_document(original, draft)
        assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match=_PRIORITY):
                check(original, draft)


def test_vtb_partial_base_reset_after_shortening_the_base_is_draft_only():
    source = set_standard_timings(parse_edid(_edid(_vtb(_PAIR, cvt=1))), _BASE)
    cleared = edit_list(source, "standard", "clear", block=1)
    shortened = set_standard_timings(cleared, _BASE[:7])
    with pytest.raises(ValueError, match=_PRIORITY):
        edit_list(shortened, "standard", "reset", block=1, source=source.raw)
    reset = edit_list(shortened, "standard", "reset", block=1, source=source.raw, allow_partial_base=True)
    assert reset.raw == shortened.base.raw + _vtb(_PAIR, cvt=1)
    validate_draft(reset.raw, edited_from=source.raw)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=_PRIORITY):
            check(source.raw, reset.raw)
    assert set_standard_timings(reset, _BASE).raw == source.raw


def test_vtb_partial_base_repair_does_not_authorize_the_capture_or_other_edits():
    raw = _edid(_vtb(_PAIR))
    for baseline in (None, raw):
        with pytest.raises(ValueError, match=_PRIORITY):
            validate_draft(raw, edited_from=baseline)
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_draft(_edid(_vtb(_PAIR, cvt=1)), edited_from=raw)
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_draft(_edid(_vtb(), _vtb(_PAIR)), edited_from=_edid(_vtb(_PAIR), _vtb()))
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_draft(_edid(_vtb(_PAIR), _vtb(bytes.fromhex("81 c0"))), edited_from=raw)
    cleared = edit_list(parse_edid(raw), "standard", "clear", block=1).raw
    assert cleared == _edid(_vtb())
    # D3.3: clearing the factory VTB quirk passes; re-introducing it blocks activation.
    validate_export(raw, cleared)
    validate_candidate(raw, cleared)
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_candidate(cleared, raw)


def test_vtb_clear_and_reset_to_empty_leave_other_drafted_lists_alone():
    source = parse_edid(_edid(_vtb(), _vtb()))
    first = set_standard_timings(source, _ROWS, target="vtb", extension_index=1, allow_partial_base=True)
    both = set_standard_timings(first, _BASE[:1], target="vtb", extension_index=2, allow_partial_base=True)
    validate_draft(both.raw, edited_from=source.raw)
    cleared = set_standard_timings(both, [], target="vtb", extension_index=1)
    assert cleared.raw == _edid(_vtb(), _vtb(bytes.fromhex("81 c0")))
    assert edit_list(both, "standard", "clear", block=1).raw == cleared.raw
    assert edit_list(both, "standard", "reset", block=1, source=source.raw).raw == cleared.raw
    validate_draft(cleared.raw, edited_from=source.raw)
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_draft(cleared.raw, edited_from=both.raw)
    with pytest.raises(ValueError, match=_PRIORITY):
        validate_export(source.raw, cleared.raw)


def test_vtb_partial_base_flag_applies_only_to_eligible_lists():
    empty = parse_edid(_edid(_vtb()))
    full = set_standard_timings(empty, _BASE)
    with pytest.raises(ValueError, match="allow_partial_base"):
        set_standard_timings(empty, _ROWS, target="vtb", allow_partial_base=1)
    with pytest.raises(ValueError, match="allow_partial_base"):
        set_standard_timings(empty, [], target="vtb", allow_partial_base=True)
    with pytest.raises(ValueError, match="allow_partial_base"):
        set_standard_timings(full, _ROWS, target="vtb", allow_partial_base=True)
    for target in ("base", "additional", "combined"):
        with pytest.raises(ValueError, match="allow_partial_base"):
            set_standard_timings(empty, _ROWS, target=target, allow_partial_base=True)
    for group, action, block in (("standard", "clear", 1), ("cvt", "reset", 1), ("standard", "reset", 0)):
        with pytest.raises(ValueError, match="allow_partial_base"):
            edit_list(empty, group, action, block=block, allow_partial_base=True)
    with pytest.raises(ValueError, match="nonempty"):
        edit_list(empty, "standard", "reset", block=1, source=empty.raw, allow_partial_base=True)
    with pytest.raises(ValueError, match="allow_partial_base"):
        edit_list(full, "standard", "reset", block=1, source=full.raw, allow_partial_base=True)


def test_vtb_partial_base_retains_capacity_and_revision_checks():
    old = _edid(_vtb(_PAIR), rev=2)
    for check in ({"draft": True, "draft_origin": _edid(_vtb(), rev=2)}, {"repair_source": True}):
        with pytest.raises(ValueError, match="EDID 1.3"):
            validated_document(old, **check)
    raw = _edid(_vtb(detailed=6, cvt=4))
    source = parse_edid(raw)
    with pytest.raises(ValueError, match="122 bytes"):
        set_standard_timings(source, _ROWS * 2, target="vtb", allow_partial_base=True)
    with pytest.raises(ValueError, match="122 bytes"):
        edit_list(source, "standard", "reset", block=1, source=_edid(_vtb(_PAIR * 2)), allow_partial_base=True)
    assert source.raw == raw
    final = set_standard_timings(source, _ROWS, target="vtb", allow_partial_base=True)
    assert final.raw == _edid(_vtb(_PAIR, detailed=6, cvt=4))


def test_vtb_clear_cvt_deliberately_recovers_space_for_standard_reset():
    full = set_standard_timings(parse_edid(_edid(_vtb(_PAIR, detailed=6, cvt=4))), _BASE)
    original = full.base.raw + _vtb(_PAIR * 2)
    with pytest.raises(ValueError, match="122 bytes"):
        edit_list(full, "standard", "reset", block=1, source=original)
    cleared = edit_list(full, "cvt", "clear", block=1)
    assert cleared.raw == full.base.raw + _vtb(_PAIR, detailed=6)
    reset = edit_list(cleared, "standard", "reset", block=1, source=original)
    assert reset.raw == full.base.raw + _vtb(_PAIR * 2, detailed=6)


def test_vtb_partial_base_cli_requires_opt_in_and_draft_output(tmp_path):
    source, plan, output = (tmp_path / name for name in ("source.bin", "edits.json", "output.bin"))
    raw = _edid(_vtb())
    source.write_bytes(raw)
    args = ["modify", str(source), "--plan", str(plan), "-o", str(output), "--confirm"]
    params = {"target": "vtb", "extension_index": 1, "timings": [[1920, "16:9", 60]]}
    steps = [{"type": "set_standard_timings", "params": params}]
    plan.write_text(json.dumps(steps), encoding="utf-8")
    assert cli.main([*args, "--draft"]) != 0 and not output.exists()
    params["allow_partial_base"] = True
    plan.write_text(json.dumps(steps), encoding="utf-8")
    assert edit_document(raw, steps).raw == _edid(_vtb(_PAIR))
    assert cli.main(args) != 0 and not output.exists()
    assert cli.main([*args, "--draft"]) == 0 and output.read_bytes() == _edid(_vtb(_PAIR))
    assert source.read_bytes() == raw
    copied = tmp_path / "unchanged.bin"
    assert cli.main(["modify", str(output), "-o", str(copied), "--draft", "--confirm"]) != 0
    assert not copied.exists()
