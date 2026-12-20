"""Offline copies preserve a whole selected block without giving it display authority."""

import hashlib
import io
import json

import pytest

from edid_wizard.editor import edit_document, editor_catalog
from edid_wizard.interchange import cru_file_transfer, cru_indexed_copy, default_extension_indices, resolve_defaults
from edid_wizard.modifier import set_base_features, set_standard_timings
from edid_wizard.modifier.transfer import copy_extension, copy_resolutions, cru_extension_copy
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_cru_interchange_parity import _DTD, _block, _cru_text, _cta, _edid, _nested, _reg
from tests.test_cru_override_recovery import _rows

_VTB = _block(b"\x10\x01")
_SOURCE = _cta("65 03 0c 00 20 00 42 10 04")


def test_cru_file_paste_keeps_the_foreign_address_only_in_the_selected_block() -> None:
    target = _edid(_block(b"\xf0\x10\x02"), _VTB, _cta("65 03 0c 00 10 00 41 04"))
    donor = _edid(_block(b"\xf0\x02\x10"), _SOURCE, _VTB, foreign=True)
    assert cru_extension_copy(target, donor, 2, index=3) == target[:384] + _SOURCE
    regular = copy_extension(parse_edid(target), donor, 2, index=3).raw
    assert regular == target[:384] + _cta("65 03 0c 00 10 00 42 10 04")
    with pytest.raises(ValueError, match="128 bytes"):
        copy_extension(parse_edid(target), donor, 2, index=3, require_exact=True)


def test_cru_file_copy_cannot_be_requested_by_a_display_edit() -> None:
    assert "cru_extension_copy" not in editor_catalog()["operations"]
    params = {"source": _edid(_SOURCE).hex(), "source_index": 1, "file_copy": True}
    with pytest.raises(ValueError):
        edit_document(_edid(), [{"type": "copy_extension", "params": params}])


def test_cru_file_insert_supplies_the_new_map_and_keeps_the_recipient_base() -> None:
    target = _edid(_VTB, rev=3)
    donor = _edid(_SOURCE, foreign=True)
    expected = _edid(_block(b"\xf0\x10\x02"), _VTB, _SOURCE, rev=3)
    assert cru_extension_copy(target, donor, 1) == expected
    with pytest.raises(ValueError, match="physical address"):
        copy_extension(parse_edid(target), donor, 1)


def test_cru_file_insert_follows_cta_order_and_keeps_the_displayid_bytes() -> None:
    local = _nested("41 04")
    assert cru_extension_copy(_edid(local), _edid(_SOURCE), 1) == _edid(_SOURCE, local)


def test_cru_file_replaces_the_displayid_header_but_checks_the_entire_chain() -> None:
    target = _edid(_nested("41 04", use=2))
    first = _nested("65 03 0c 00 30 00 41 10", use=3)
    assert cru_extension_copy(target, _edid(first, foreign=True), 1, index=1) == _edid(first)
    with pytest.raises(ValueError, match="continuation header"):
        cru_extension_copy(target, _edid(first), 1)
    continuation = _nested("41 1f", use=0)
    donor = _edid(_nested("41 10", use=3, extra=1), continuation)
    with pytest.raises(ValueError, match="section count"):
        cru_extension_copy(target, donor, 1, index=1)
    assert cru_extension_copy(target, donor, 2) == _edid(_nested("41 04"), continuation)


def test_cru_file_paste_keeps_vtb_image_size_and_rebuilds_the_map() -> None:
    timing = _DTD[:12] + b"\x40\xb4\x10" + _DTD[15:]
    incoming = _block(b"\x10\x01\x01\0\0" + timing)
    local = _edid(_block(b"\xf0\x02\x10"), _SOURCE, _VTB)
    expected = _edid(_block(b"\xf0\x10\x10"), incoming, _VTB)
    assert cru_extension_copy(local, _edid(incoming), 1, index=2) == expected


@pytest.mark.parametrize("index", [None, 1])
def test_cru_vtb_file_copy_can_precede_base_completion_only_in_the_separate_draft(index: int | None) -> None:
    incoming = _block(b"\x10\x01\x01\x01\x01" + _DTD + bytes.fromhex("7f 14 29 d1 c0"))
    source = parse_edid(_edid(incoming, foreign=True))
    donor = set_standard_timings(source, [(1280, "16:9", hz) for hz in range(60, 68)]).raw
    target = _edid() if index is None else _edid(_VTB)
    draft = cru_extension_copy(target, donor, 1, index=index)
    assert draft == _edid(incoming)
    validate_draft(draft, edited_from=target)
    priority = "eight base standard"
    with pytest.raises(ValueError, match=priority):
        copy_extension(parse_edid(target), donor, 1, index=index)
    for check in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match=priority):
            check(target, draft)
    # The saved draft is not a valid original for another transfer on either side.
    with pytest.raises(ValueError, match=priority):
        cru_extension_copy(target, draft, 1, index=index)
    with pytest.raises(ValueError, match=priority):
        cru_extension_copy(draft, donor, 1, index=1)


def test_cru_file_paste_refuses_to_rewrite_the_count_or_move_a_mapped_destination() -> None:
    first = _cta("e2 78 02 41 10")
    donor = _edid(first, _VTB, count=1)
    assert cru_extension_copy(_edid(_SOURCE, _VTB), donor, 1, index=1) == donor
    with pytest.raises(ValueError, match="128 bytes"):
        cru_extension_copy(_edid(_SOURCE, _VTB, _VTB), donor, 1, index=1)
    with pytest.raises(ValueError, match="block map"):
        cru_extension_copy(_edid(_block(b"\xf0\x02\x10"), _SOURCE, _VTB), donor, 1, index=2)
    with pytest.raises(ValueError, match="count override"):
        cru_extension_copy(donor, _edid(_VTB), 1, index=1)
    assert cru_extension_copy(donor, _edid(_VTB), 1) == _edid(_cta("e2 78 03 41 10"), _VTB, _VTB, count=1)


def test_cru_file_paste_protects_the_first_sixteen_unmasked_hdmi_3d_modes() -> None:
    common = _cta("6c 03 0c 00 10 00 00 44 20 a0 02 00 40")
    prefix = "51 " + bytes(range(1, 16)).hex()
    target = _edid(_cta(prefix + " 10 11"), common)
    with pytest.raises(ValueError, match="redirect.*HDMI 3D"):
        cru_extension_copy(target, _edid(_cta(prefix + " 12 11")), 1, index=1)
    allowed = _cta(prefix + " 10 12")
    assert cru_extension_copy(target, _edid(allowed), 1, index=1) == _edid(allowed, common)


def test_cru_file_paste_protects_both_incoming_and_retained_references() -> None:
    donor = _edid(_cta("41 04 e2 0f 01"))
    with pytest.raises(ValueError, match="redirect"):
        cru_extension_copy(_edid(_cta("41 10")), donor, 1)
    target = _edid(_cta("41 04"), _cta("e2 0f 01"))
    with pytest.raises(ValueError, match="redirect"):
        cru_extension_copy(target, _edid(_cta("41 10")), 1, index=1)
    assert cru_extension_copy(target, _edid(_cta("42 04 10")), 1, index=1) == _edid(_cta("42 04 10"), _cta("e2 0f 01"))


@pytest.mark.parametrize("raw", [_edid(_block(b"\xff\x01")), _edid(_block(b"\xf0\x10"), _VTB)])
def test_cru_file_paste_refuses_opaque_sections_and_derived_maps(raw: bytes) -> None:
    with pytest.raises(ValueError, match="map or opaque"):
        cru_extension_copy(_edid(), raw, 1)
    with pytest.raises(ValueError, match="map or opaque"):
        cru_extension_copy(raw, _edid(_VTB), 1, index=1)


def test_cru_file_paste_checks_document_types_completeness_and_physical_indices() -> None:
    target, donor = _edid(_VTB), _edid(_SOURCE)
    damaged = bytearray(_edid(_VTB, _SOURCE))
    damaged[-1] ^= 1
    for invalid in (bytearray(target), target[:-1], target + _VTB, bytes(damaged), _edid(_VTB, rev=2)):
        with pytest.raises(ValueError):
            cru_extension_copy(invalid, donor, 1)
        with pytest.raises(ValueError):
            cru_extension_copy(target, invalid, 1)
    with pytest.raises(ValueError, match=r"EDID 1\.3 or 1\.4"):
        cru_extension_copy(_edid(rev=2), donor, 1)
    with pytest.raises(ValueError, match="boolean"):
        copy_extension(parse_edid(target), target, 1, index=1, require_exact=1)
    for wrong in (False, True, 0, -1, 2, "1"):
        with pytest.raises(ValueError):
            cru_extension_copy(target, donor, wrong)
        with pytest.raises(ValueError):
            cru_extension_copy(target, donor, 1, index=wrong)


def test_cru_file_paste_rejects_invalid_carriers_and_conflicting_cta_flags() -> None:
    for raw in (_edid(_block(b"\x70\x30\0\0\0\xd0")), _edid(_block(b"\x02\x04\x04"))):
        with pytest.raises(ValueError):
            cru_extension_copy(_edid(), raw, 1)
        with pytest.raises(ValueError):
            cru_extension_copy(raw, _edid(_VTB), 1, index=1)
    with pytest.raises(ValueError, match="Conflicting CTA"):
        cru_extension_copy(_edid(_block(b"\x02\x03\x04\x40")), _edid(_SOURCE), 1)


@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_cru_indexed_copy_preserves_the_working_base_and_exact_donor_fields(fmt: str) -> None:
    local = _cta("65 03 0c 00 10 00 41 04")
    target = _edid(local, _VTB, _VTB, foreign=True)
    working = set_base_features(parse_edid(target), gamma=2.3).raw
    donor = _edid(_SOURCE, _VTB)
    rows = _rows(fmt, donor, 1, 2)
    expected = _block(working[:126] + b"\x02") + _SOURCE + _VTB
    assert expected[:126] != target[:126] and expected[8:20] != donor[8:20]
    assert cru_indexed_copy(working, rows) == (expected, (1, 2), (), 2)
    assert cru_indexed_copy(working, rows, fmt, output_format="bin") == (expected, (1, 2), (), 2)
    assert "cru_indexed_copy" not in editor_catalog()["operations"]
    with pytest.raises(ValueError):
        edit_document(working, [{"type": "cru_indexed_copy", "params": {"source": rows.hex()}}])


@pytest.mark.parametrize("fmt", ["dat", "inf"])
@pytest.mark.parametrize("output", ["cru-bin", "dat", "txt", "csv", "inf"])
def test_cru_indexed_copy_keeps_hdmi_count_and_unresolved_slots(fmt: str, output: str) -> None:
    first = _cta("e2 78 07 41 10")
    target = _edid(_cta("41 04"), _cta("41 13"), foreign=True)
    rows = _rows(fmt, _edid(first, _VTB, _SOURCE, count=1), 1, 3)
    # Slot 2 exists locally, but is still a default. Slots 4 through 7 have no stored bytes.
    expected = _edid(first, bytes(128), _SOURCE, count=1, foreign=True)
    wire, copied, defaults, count = cru_indexed_copy(target, rows, fmt, output_format=output)
    assert (copied, defaults, count) == ((1, 3), (2, 4, 5, 6, 7), 7)
    if output == "inf":
        assert [row for row in wire.splitlines() if row.startswith(b"HKR,")] == [
            _reg(0, expected[:128]), _reg(1, first), _reg(3, _SOURCE),
        ]
    elif output == "cru-bin":
        assert wire == expected
    else:
        assert wire == _cru_text(expected, output)


@pytest.mark.parametrize("indexed", [False, True], ids=["with-base", "indexed"])
@pytest.mark.parametrize("all_defaults", [False, True], ids=["interior", "all-defaults"])
def test_cru_partial_copy_restores_matching_hdmi_count(indexed: bool, all_defaults: bool) -> None:
    first = _cta("e2 78 02 41 10")
    original = _edid(first, _VTB, count=1)
    working = set_base_features(parse_edid(original), gamma=2.3).raw
    second = bytes(128) if all_defaults else _cta("41 04")
    donor = _edid(bytes(128), second, foreign=True)
    omitted = (1, 2) if all_defaults else (1,)
    if indexed:
        wire, copied, defaults, count = cru_indexed_copy(working, _rows("dat", donor, 1, 2))
        assert (copied, defaults, count) == (() if all_defaults else (2,), omitted, 2)
    else:
        transfer = cru_file_transfer(working, donor[:128] if all_defaults else donor)
        assert transfer.default_extensions == omitted and transfer.declared_count == 2
        wire = transfer.draft
    # The sparse file has no visible count override. Only resolution restores it.
    assert wire == _block(working[:126] + b"\x02") + (b"" if all_defaults else bytes(128) + second)
    result, restored = resolve_defaults(original, wire)
    assert restored == omitted
    assert result == working[:128] + first + (_VTB if all_defaults else second)
    assert result[:126] == wire[:126] and result[126] == 1 and not sum(result[:128]) & 255


def _cid_panel(vic: str, company: str = "56 34 12", *, pnp: bytes = b"\x0d\x24") -> bytes:
    raw = _edid(_cta(f"41 {vic} e4 21 {company}"), _VTB)
    return _block(raw[:8] + pnp + raw[10:127]) + raw[128:]


def test_cru_defaults_check_cid_after_restoring_the_omitted_blocks() -> None:
    original = _cid_panel("10")
    foreign = _cid_panel("04", "33 22 11")
    assert original[:128] == foreign[:128]
    # An offline copy may retain a foreign PIDB. Resolving it against this panel may not.
    transfer = cru_file_transfer(original, foreign[:256])
    assert transfer.default_extensions == (2,) and transfer.draft[128:] == foreign[128:256]
    with pytest.raises(ValueError, match="CID"):
        resolve_defaults(original, transfer.draft)
    # The default itself can supply the only company identifier.
    second = _cta("41 13")
    partial = original[:128] + bytes(128) + second
    assert resolve_defaults(original, partial) == (original[:256] + second, (1,))


@pytest.mark.parametrize("pnp", [b"\x0d\x24", b"\x8d\x24"], ids=["cid", "cid-reserved-bit"])
def test_cru_default_eligibility_requires_the_same_cid_company(pnp: bytes) -> None:
    original = _cid_panel("10", pnp=pnp)
    assert default_extension_indices(original, _cid_panel("04", pnp=pnp)) == [2]
    assert default_extension_indices(original, _cid_panel("04", "33 22 11", pnp=pnp)) == []
    assert default_extension_indices(original, original) == [1, 2]
    # Even identical bytes cannot identify the company if the PIDB is truncated.
    raw = original[:128] + _cta("41 10 e3 21 56 34") + _VTB
    assert default_extension_indices(raw, raw) == []


def test_restored_copy_checks_cid_before_retaining_local_product_information() -> None:
    target = parse_edid(_cid_panel("10"))
    foreign = _cid_panel("04", "33 22 11")
    local = _cid_panel("04")
    assert copy_resolutions(target, foreign).raw == local
    assert copy_resolutions(target, local, restored_blocks=[2]).raw == local
    with pytest.raises(ValueError, match="CID"):
        copy_resolutions(target, foreign, restored_blocks=[2])


def test_cru_restored_hdmi_count_cannot_repair_conflicts_or_bad_checksums() -> None:
    first = _cta("e2 78 02 41 10")
    original = _edid(first, _VTB, count=1)
    partial = _edid(count=2)
    # The existing count-one representation can already delegate to the original first CTA.
    assert resolve_defaults(original, _edid(count=1)) == (original, (1, 2))
    for source, override in (
        (original, _edid(count=3)),
        (_edid(_cta("e2 78 03 41 10"), _VTB, _VTB, count=1), partial),
        (original, _edid(count=2, foreign=True)),
        (original, partial[:127] + bytes([partial[127] ^ 1])),
        (original, _block(b"\x01" + partial[1:127])),
        (original[:127] + bytes([original[127] ^ 1]) + original[128:], partial),
        (original[:255] + bytes([original[255] ^ 1]) + original[256:], partial),
        (original, _edid(first, count=2)),  # Explicit HF-EEODB requires base count one.
    ):
        with pytest.raises(ValueError):
            resolve_defaults(source, override, "bin")


def test_cru_indexed_copy_uses_the_last_input_slot_without_borrowing_the_local_count() -> None:
    target = _edid(_cta("e2 78 02 41 10"), _VTB, count=1)
    rows = _reg(7, _SOURCE)
    expected = _edid(bytes(6 * 128), _SOURCE, count=7)
    assert cru_indexed_copy(target, rows) == (expected, (7,), (1, 2, 3, 4, 5, 6), 7)
    with pytest.raises(ValueError):
        cru_indexed_copy(target, rows, output_format="bin")
    complete = _rows("inf", target, 1, 2)
    assert cru_indexed_copy(_edid(), complete, output_format="bin") == (target, (1, 2), (), 2)
    # A final all-zero DAT block still contributes to the declared count before trimming.
    table = _rows("dat", _edid(_SOURCE, _VTB, bytes(128)), 1, 3)
    assert cru_indexed_copy(_edid(), table) == (_edid(_SOURCE, count=3), (1,), (2, 3), 3)


@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_cru_indexed_copy_checks_physical_maps_and_video_targets(fmt: str) -> None:
    mapped = _edid(_block(b"\xf0\x02\x10"), _SOURCE, _VTB, rev=3)
    assert cru_indexed_copy(_edid(rev=3), _rows(fmt, mapped, 1, 2, 3)) == (mapped, (1, 2, 3), (), 3)
    wrong = _edid(_block(b"\xf0\x10\x02"), _SOURCE, _VTB, rev=3)
    with pytest.raises(ValueError):
        cru_indexed_copy(_edid(rev=3), _rows(fmt, wrong, 1, 2, 3))
    video, link = _cta("41 04"), _cta("e2 0f 01")
    linked = _edid(video, link)
    assert cru_indexed_copy(_edid(), _rows(fmt, linked, 1, 2)) == (linked, (1, 2), (), 2)
    with pytest.raises(ValueError):
        cru_indexed_copy(linked, _rows(fmt, linked, 2))  # The recipient cannot supply a missing VIC.
    with pytest.raises(ValueError):
        cru_indexed_copy(_edid(), _rows(fmt, _edid(_cta("e2 0d 82")), 1))  # No second detailed timing.

    # The map fixes missing slot 2 as VTB, which cannot supply a missing CTA video code.
    mapping = _block(b"\xf0\x10\x02")
    valid = _edid(mapping, _VTB, _cta("41 04 e1 0f e2 0d 04"))
    wire, copied, omitted, count = cru_indexed_copy(_edid(), _rows(fmt, valid, 1, 3))
    assert (copied, omitted, count) == ((1, 3), (2,), 3)
    assert resolve_defaults(valid, wire) == (valid, (2,))
    for text in ("e2 0d 00", "e2 08 b0", "e1 0f", "e2 0f 00", "41 04 e2 0e 04"):
        bad = _edid(mapping, _VTB, _cta(text))
        with pytest.raises(ValueError):
            cru_indexed_copy(_edid(), _rows(fmt, bad, 1, 3))


@pytest.mark.parametrize("fmt", ["dat", "inf"])
def test_cru_sparse_indexed_copy_checks_supplied_timings_and_shared_headers(fmt: str) -> None:
    no_sync = _DTD[:9] + b"\0" + _DTD[10:]
    for header in (b"\x02\x03\x04\0", b"\x10\x01\x01\0\0"):
        valid = _edid(_cta(""), _VTB, _block(header + _DTD))
        wire = cru_indexed_copy(_edid(), _rows(fmt, valid, 1, 3))[0]
        assert resolve_defaults(valid, wire) == (valid, (2,))
        bad = _edid(_cta(""), _VTB, _block(header + no_sync))
        with pytest.raises(ValueError, match="timing geometry"):
            cru_indexed_copy(_edid(), _rows(fmt, bad, 1, 3))

    # Both CTAs can see the base timing. Their native counts must still agree.
    native = _block(b"\x02\x03\x04\x01")
    valid = _edid(native, _VTB, native)
    wire = cru_indexed_copy(_edid(), _rows(fmt, valid, 1, 3))[0]
    assert resolve_defaults(valid, wire) == (valid, (2,))
    conflict = _edid(native, _VTB, _cta(""))
    with pytest.raises(ValueError, match="Conflicting CTA"):
        cru_indexed_copy(_edid(), _rows(fmt, conflict, 1, 3))


@pytest.mark.parametrize("link", ["e2 0d 04", "e2 08 04"], ids=["preference", "native"])
def test_cru_indexed_restore_requires_the_named_vic_for_default_eligibility(link: str) -> None:
    original = _edid(_cta("42 04 10"), _cta(link), _VTB)
    lost = _edid(_cta("41 10"), _cta(link), _VTB)
    wire = cru_indexed_copy(original, _rows("inf", lost, 1, 3))[0]
    with pytest.raises(ValueError):
        resolve_defaults(original, wire)
    assert 2 not in default_extension_indices(original, lost)

    # A named VIC may move within the regular list or remain available as 4:2:0-only.
    for video in ("42 10 04", "41 10 e2 0e 84"):
        retained = _edid(_cta(video), _cta(link), _VTB)
        wire = cru_indexed_copy(original, _rows("inf", retained, 1, 3))[0]
        assert resolve_defaults(original, wire) == (retained, (2,))
        assert default_extension_indices(original, retained) == [2, 3]


@pytest.mark.parametrize("embedded", [False, True], ids=["cta", "displayid"])
@pytest.mark.parametrize("mixed", [False, True], ids=["known", "opaque-then-known"])
def test_cru_indexed_restore_requires_a_regular_hdmi_alias(embedded: bool, mixed: bool) -> None:
    # HDMI VIC 1 needs an ordinary CTA VIC 95, even after an opaque draft code.
    record = "6c 03 0c 00 10 00 00 44 20 00 40 ff 01" if mixed else "6b 03 0c 00 10 00 00 44 20 00 20 01"
    link = _nested(record) if embedded else _cta(record)
    original = _edid(_cta("42 5f 10"), link, _VTB)
    for video in ("41 10", "41 10 e2 0e 5f"):
        lost = _edid(_cta(video), link, _VTB)
        wire = cru_indexed_copy(original, _rows("inf", lost, 1, 3))[0]
        with pytest.raises(ValueError, match="Default extensions"):
            resolve_defaults(original, wire)
        assert default_extension_indices(original, lost) == [3]

    retained = _edid(_cta("42 10 5f"), link, _VTB)
    wire = cru_indexed_copy(original, _rows("inf", retained, 1, 3))[0]
    assert resolve_defaults(original, wire) == (retained, (2,))
    assert default_extension_indices(original, retained) == [2, 3]


def test_cru_sparse_indexed_copy_needs_space_for_displayid_continuations() -> None:
    first = _nested("41 10", extra=1)
    next_section = _nested("41 04", use=0)
    valid = _edid(_block(b"\xf0\x70\x70\x10"), first, next_section, _VTB)
    wire = cru_indexed_copy(_edid(), _rows("inf", valid, 1, 2, 4))[0]
    assert resolve_defaults(valid, wire) == (valid, (3,))
    for impossible in (
        _edid(_block(b"\xf0\x70\x10\x10"), first, _VTB, _VTB),  # Map fixes slot 3 to VTB.
        _edid(_block(b"\xf0\x10\x70\x70"), _VTB, next_section, first),  # Only an earlier hole.
        _edid(_block(b"\xf0\x70\x70\x10"), _nested("41 10", extra=2), next_section, _VTB),
    ):
        with pytest.raises(ValueError, match="section count"):
            cru_indexed_copy(_edid(), _rows("inf", impossible, 1, 2, 4))


def test_cru_sparse_indexed_copy_preserves_mixed_generation_order() -> None:
    older = _block(bytes.fromhex("70 13 00 02 01 ea"))
    continuation = _block(bytes.fromhex("70 13 00 00 00 ed"))
    newer = _nested("41 04")
    mapping = _block(b"\xf0\x70\x70\x70\x10")
    valid = _edid(mapping, older, continuation, newer, _VTB)
    wire = cru_indexed_copy(_edid(), _rows("inf", valid, 1, 2, 4, 5))[0]
    assert resolve_defaults(valid, wire) == (valid, (3,))
    too_late = _edid(mapping, older, newer, continuation, _VTB)
    with pytest.raises(ValueError, match="section count"):
        cru_indexed_copy(_edid(), _rows("inf", too_late, 1, 2, 3, 5))
    misplaced = _edid(_block(b"\xf0\x70\x70\x02\x70"), older, continuation, _cta(""), newer)
    with pytest.raises(ValueError, match="Mixed DisplayID"):
        cru_indexed_copy(_edid(), _rows("inf", misplaced, 1, 2, 3, 5))


@pytest.mark.parametrize("record", ["e2 0d 04", "e2 08 04", "6b 03 0c 00 10 00 00 44 20 00 20 01"])
def test_default_resolution_checks_explicit_records_against_the_restored_blocks(record: str) -> None:
    original = _edid(_cta("41 10"), _VTB)
    partial = original[:128] + bytes(128) + _cta(record)
    with pytest.raises(ValueError, match="missing mode|matching CTA"):
        resolve_defaults(original, partial)
    suitable = _edid(_cta("42 04 5f"), _VTB)
    assert resolve_defaults(suitable, partial) == (suitable[:256] + _cta(record), (1,))


def test_cru_indexed_copy_rejects_ambiguous_corrupt_and_out_of_range_rows() -> None:
    target = _edid(_SOURCE, _VTB)
    table = _rows("dat", target, 1, 2)
    row = _reg(1, _SOURCE)
    bad = _SOURCE[:-1] + bytes([_SOURCE[-1] ^ 1])
    for data in (
        _rows("dat", target, 0, 1), _rows("inf", target, 0, 1),
        _rows("dat", target, 1, 1), _rows("dat", target, 2, 1),
        b"\n".join(line for line in table.splitlines() if not line.startswith(b"0090 |")),
        b"\n".join(table.splitlines()[:-1]), _rows("dat", _edid(bad), 1),
        row + b"\n" + _reg(1, _VTB), row + b"\n[Other]\n" + _reg(2, _VTB),
        _reg(1, bytes(128)), _reg(1, bad), _reg(8, _SOURCE), _reg(1, _cta("e2 78 08 41 10")),
        _reg(1, _cta("e2 78 02 41 10")) + b"\n" + _reg(3, _VTB),
    ):
        with pytest.raises(ValueError):
            cru_indexed_copy(target, data)
    assert cru_indexed_copy(_edid(*[_VTB] * 7), row) == (_edid(_SOURCE), (1,), (), 1)
    with pytest.raises(ValueError, match="at most seven extensions"):
        cru_indexed_copy(_edid(*[_VTB] * 8), row)
    with pytest.raises(ValueError):
        cru_indexed_copy(_edid(bad), row)
    with pytest.raises(ValueError):
        cru_indexed_copy(target, table, "inf")
    with pytest.raises(ValueError):
        cru_indexed_copy(target, row, output_format="hex")


def test_cru_indexed_copy_review_binds_working_edits_without_granting_delivery() -> None:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    client = authenticated_client(create_app())
    original = _edid(_cta("65 03 0c 00 10 00 42 10 04"), foreign=True)
    source = client.post("/api/parse", json={"edid_hex": original.hex()}).json
    edited = client.post("/api/modify", json={
        "edid_hex": original.hex(), "original_hex": original.hex(), "origin": source["origin"],
        "modifications": [{"type": "set_base_features", "params": {"gamma": 2.3}}],
    }).json
    working = set_base_features(parse_edid(original), gamma=2.3).raw
    assert working != original and edited["edid_hex"] == working.hex()
    ticket = delivery(edited, original.hex())
    full = _rows("dat", _edid(_SOURCE), 1)
    sparse = _reg(3, _SOURCE)

    def request(data=full, **changes):
        packet = json.dumps({**ticket, **changes}).encode()
        return client.post("/api/import", data={
            "file": (io.BytesIO(data), "rows.dat" if data == full else "rows.inf"),
            "cru_indexed_copy": (io.BytesIO(packet), "working.json"),
        })

    assert request(review_token=source["review_token"]).status_code == 409
    assert request(edid_hex=original.hex()).status_code == 409
    assert request(original_hex=_edid(_SOURCE).hex()).status_code == 409
    assert request(confirm=True).status_code == 400
    assert request(_reg(0, original[:128]) + b"\n" + sparse).status_code == 400
    for data, count, defaults in ((full, 1, []), (sparse, 3, [1, 2])):
        expected = _block(working[:126] + bytes([count])) + bytes(128 * (count - 1)) + _SOURCE
        result = request(data)
        assert result.status_code == 200
        report = result.json
        assert report["draft_hex"] == expected.hex() and report["can_activate"] is False
        assert report["copied_blocks"] == [count] and report["default_extensions"] == defaults
        assert report["declared_count"] == count and report["complete"] is (not defaults)
        assert not set(report).intersection({"origin", "review", "review_token", "connector", "edid_hex"})
        for name, raw in (("input", data), ("target", working), ("draft", expected)):
            assert report[name + "_sha256"] == hashlib.sha256(raw).hexdigest()
        if defaults:
            assert "diff" not in report
        else:
            assert [r["offset"] for r in report["diff"]["byte_changes"]] == ["0x0088", "0x00FF"]
            forged = {**ticket, "edid_hex": report["draft_hex"], "draft": True}
            assert client.post("/api/export", json=forged).status_code == 409
        assert request(data).json == report
