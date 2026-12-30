"""Compare base descriptor requirements against the display, including raw file edits."""

import pytest

from edid_wizard.editor import review_document
from edid_wizard.layout import encode_cta
from edid_wizard.modifier import cap_refresh, edit_list, program_timing
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_goals import _cta
from tests.test_range_limits import _DUMMY, _change, _document

_NAME = b"\0\0\0\xfc\0" + b"Test display\n"


def _source(revision: int, flags: int) -> EdidData:
    # VIC 16 also describes the 1080p60 DTD. Linux indexes it only from EDID 1.3 onward.
    doc = _document(revision=revision, support=int(revision == 4), continuous=bool(flags & 1),
                    extensions=[_cta(encode_cta(2, b"\x10"))])
    if revision < 3:
        doc = _change(doc, 35, b"\x20")  # Established 640×480 at 60 Hz survives removal of the DTD.
    return _change(_change(doc, 90, _NAME), 24, bytes([flags]))


def _draft_only(source: EdidData, change: EdidData, reason: str) -> None:
    validate_draft(change.raw)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            validate(source.raw, change.raw)
    review = review_document(source.raw, change.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert any(reason in warning for warning in review["new_warnings"])


@pytest.mark.parametrize(("revision", "flags"), [(2, 2), (3, 0), (3, 2), (4, 0), (4, 2)])
def test_extension_cannot_replace_a_required_first_timing(revision: int, flags: int) -> None:
    source = _source(revision, flags)
    changed = _change(source, 54, _DUMMY)
    _draft_only(source, changed, "preferred detailed timing")
    # A display shipped with this quirk may still be edited or repaired.
    edited = _change(changed, 23, b"\x77")
    review = review_document(changed.raw, edited.raw)
    assert review["can_activate"] and review["valid_export"]
    assert any("preferred detailed timing" in warning for warning in review["existing_warnings"])
    validate_candidate(changed.raw, source.raw)


def test_preferred_flag_depends_on_revision() -> None:
    legacy = _source(2, 0)
    unflagged = _change(legacy, 54, _DUMMY)
    validate_candidate(legacy.raw, unflagged.raw)
    _draft_only(unflagged, _change(unflagged, 24, b"\x02"), "preferred detailed timing")
    _draft_only(_source(3, 2), _source(3, 0), "preferred timing flag")
    # In 1.4 the flag only describes whether the preferred format is native.
    validate_candidate(_source(4, 2).raw, _source(4, 0).raw)


@pytest.mark.parametrize("flags", [0, 2])
def test_legacy_vic_alone_allows_export_but_not_linux_activation(flags: int) -> None:
    # With the flag set, a missing first timing is an inherited display quirk.
    source = _change(_source(2, flags), 54, _DUMMY)
    vic_only = _change(source, 35, b"\0")
    validate_export(source.raw, vic_only.raw)
    with pytest.raises(ValueError, match="No advertised video mode"):
        validate_candidate(source.raw, vic_only.raw)
    review = review_document(source.raw, vic_only.raw)
    assert review["valid_export"] and not review["can_activate"]
    assert any("No advertised video mode" in error for error in review["activation_errors"])


@pytest.mark.parametrize(("offset", "reason"), [(72, "display range limits"), (90, "monitor name")])
def test_mandatory_descriptors_depend_on_revision_and_continuous_flag(offset: int, reason: str) -> None:
    source = _source(3, 2)
    changed = _change(source, offset, _DUMMY)
    if reason == "monitor name":
        # D3.16: EDID 1.3 monitor name descriptor presence is a spec_profile warning.
        review = review_document(source.raw, changed.raw)
        assert review["valid_export"] and review["can_activate"]
        assert any(reason in w for w in review["warnings"])
    else:
        _draft_only(source, changed, reason)
    validate_candidate(changed.raw, _change(changed, 23, b"\x77").raw)
    current = _source(4, 0)
    validate_candidate(current.raw, _change(current, offset, _DUMMY).raw)
    continuous = _source(4, 1)
    if offset == 72:
        _draft_only(continuous, _change(continuous, offset, _DUMMY), reason)
    else:
        validate_candidate(continuous.raw, _change(continuous, offset, _DUMMY).raw)


def test_invalid_name_header_or_empty_name_cannot_substitute_for_a_monitor_name() -> None:
    source = _source(3, 2)
    # Corrupted descriptor header byte 4 remains a structural error.
    bad_header = review_document(source.raw, _change(source, 94, b"\x01").raw)
    assert not bad_header["valid_export"] and not bad_header["can_activate"]
    assert any("monitor name" in m for m in (*bad_header["errors"], *bad_header["warnings"]))
    # D3.16: empty EDID 1.3 monitor name string is a spec_profile warning.
    empty_name = review_document(source.raw, _change(source, 95, b"\n" + b" " * 12).raw)
    assert empty_name["valid_export"] and empty_name["can_activate"]
    assert any("monitor name" in w for w in empty_name["warnings"])


def test_existing_out_of_order_timing_keeps_its_physical_slot_on_replacement() -> None:
    source = _source(4, 0)
    changed = _change(source, 108, source.raw[54:72])
    _draft_only(source, changed, "follows a display descriptor")
    replacement = program_timing(changed, 1920, 1080, 60, method="automatic-hdtv", replace_index=1,
                                 h_image_size_mm=600, v_image_size_mm=340)
    assert replacement.raw[:108] == changed.raw[:108] and replacement.raw[120:123] != changed.raw[120:123]
    validate_candidate(changed.raw, replacement.raw)
    assert edit_list(replacement, "detailed", "reset", index=1, source=changed.raw).raw == changed.raw


def test_preferred_insertion_and_list_reset_keep_timings_before_metadata() -> None:
    source = _change(_source(3, 2), 54, (7425).to_bytes(2, "little"))  # 1080p30
    added = program_timing(source, 1920, 1080, 60, method="automatic-hdtv", position=0)
    assert added.raw[54:56] == (14850).to_bytes(2, "little")
    assert added.raw[72:126] == source.raw[54:108]
    first = edit_list(added, "detailed", "keep-first")
    assert first.raw[54:72] == added.raw[54:72] and first.raw[72:90] == _DUMMY
    assert edit_list(first, "detailed", "reset", source=added.raw).raw == added.raw
    for result in (added, first):
        validate_export(source.raw, result.raw)
        validate_candidate(source.raw, result.raw)


def test_refresh_cap_cannot_leave_only_a_vic_in_place_of_a_required_dtd() -> None:
    source = _change(_source(4, 0), 54, (29700).to_bytes(2, "little"))
    validate_candidate(source.raw, source.raw)
    # D1.7: synthesize a borderless base slot-0 DTD from the surviving CTA VIC.
    synthesized = cap_refresh(source, 60)
    assert synthesized.base.detailed_timings
    validate_candidate(source.raw, synthesized.raw)
    # When only a 4:2:0-only timing survives (excluded from RGB DTD synthesis), cap_refresh still refuses.
    no_vic = parse_edid(source.raw[:128] + _cta(encode_cta(7, b"\x0e\x61")))
    with pytest.raises(ValueError, match="preferred timing"):
        cap_refresh(no_vic, 60)
