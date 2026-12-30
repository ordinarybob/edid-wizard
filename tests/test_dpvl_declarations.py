"""DPVL-EXT 1.0, its base version requirement and preservation of unsupported wire layouts."""

import hashlib

import pytest

from edid_wizard._capabilities import check_declarations
from edid_wizard.editor import edit_document, inspect_document, review_document
from edid_wizard.format import format_all_fields
from edid_wizard.modifier import serialize, set_monitor_name
from edid_wizard.modifier.transfer import copy_model_resolutions, copy_resolutions, cru_file_copy
from edid_wizard.parser import DpvlBlock, parse_dpvl_block, parse_edid
from edid_wizard.parser.base import base_declaration_issues
from edid_wizard.validation import validate_candidate, validate_export
from tests import browser_workspace
from tests.test_edid_fields_checks import _block, _source
from tests.test_organizer_browser import current, start, view

browser = browser_workspace.browser
display_page = browser_workspace.display_page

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


def _packet(delays=bytes([0, 1, 254, 255]) + bytes(18)):
    # Native 1920 × 1080, a 4096 × 2048 buffer and independent transport bounds.
    header = bytes.fromhex(
        "60 10 10 02 37 04 7f 07 78 30 58 02 12 34 56 1f "
        "ff 0f ff 07 77 59 10 00 00 00 ff 13 ff 02 7f 07 "
        "ff 0e 0a 0a 29 03"
    )
    return _block(header + delays)


def test_dpvl_bad_checksum_is_inspectable_and_explicit_removal_only_recovers_a_draft():
    # A valid CTA next to the faulty packet block must survive the repair.
    cta = _source().extension(1).raw
    good = _source(extensions=(cta, _packet()))
    bad = good.raw[:-1] + bytes([good.raw[-1] ^ 1])
    with pytest.raises(ValueError, match="Invalid DPVL-EXT checksum"):
        parse_dpvl_block(bad[256:])
    captured = parse_edid(bad)
    assert serialize(captured) == bad
    first, second = inspect_document(captured)["extensions"]
    assert first["checksum_valid"] and first["raw"] == cta.hex()
    assert not second["checksum_valid"] and second["raw"] == bad[256:].hex()
    assert second["error"] == "Invalid DPVL-EXT checksum"
    assert second["decoded"] is None and "dpvl_fields" not in second
    reason = "EDID checksum invalid for block 2"
    with pytest.raises(ValueError, match=reason):
        edit_document(bad, [{"type": "set_monitor_name", "params": {"name": "Panel B"}}])
    broken = review_document(good.raw, bad)
    assert not broken["can_draft"] and not broken["valid_export"] and not broken["can_activate"]
    repaired = edit_document(bad, [{"type": "remove_extension", "params": {"index": 2}}])
    assert repaired.raw == _source().raw
    review = review_document(bad, repaired.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            validate(good.raw, bad)
        with pytest.raises(ValueError, match=reason):
            validate(bad, repaired.raw)


@pytest.mark.parametrize(("offset", "wire", "reason"), [
    (0x01, "00", "extension and protocol versions"),
    (0x02, "00", "extension and protocol versions"),
    (0x03, "03", "conformance level"),
    (0x04, "00 00", "dimension at byte 0x04"),
    (0x06, "00 00", "dimension at byte 0x06"),
    (0x10, "00 00", "dimension at byte 0x10"),
    (0x12, "00 00", "dimension at byte 0x12"),
    (0x08, "ff", "vertical frequency limits"),
    (0x09, "ff", "vertical frequency limits"),
    (0x09, "79", "vertical frequency limits"),  # 121 Hz minimum exceeds 120 Hz maximum.
    (0x0C, "13", "transmission blanking"),
    (0x0D, "64", "transmission blanking"),
    (0x0E, "06", "transmission blanking"),
    (0x0F, "3f", "bits at byte 0x0F"),
    (0x14, "19 99", "bits at byte 0x15"),  # Appendix F sets reserved bit 15.
    (0x15, "d9", "bits at byte 0x15"),
    (0x1B, "17", "bits at byte 0x1B"),
    (0x22, "2a", "bits at byte 0x22"),
    (0x24, "a9", "bits at byte 0x24"),
    (0x25, "07", "bits at byte 0x25"),
    (0x3C, "01", "trailing bytes"),
    (0x7E, "01", "trailing bytes"),
    (0x16, "11", "monochrome or gamma table depth"),
    (0x23, "11 29", "gamma table depth"),  # Blue, green and red independently exceed 16.
    (0x23, "2a 2a", "gamma table depth"),
    (0x23, "0a 45", "gamma table depth"),
    (0x23, "29 4a", "gamma table depth"),  # Appendix F gives 18 red bits in little-endian order.
])
def test_invalid_dpvl_fields_survive_inspection_but_cannot_be_delivered(offset, wire, reason):
    valid = _source(extensions=(_packet(),))
    data = bytearray(_packet()[:127])
    replacement = bytes.fromhex(wire)
    data[offset:offset + len(replacement)] = replacement
    packet = _block(data)
    with pytest.raises(ValueError, match=reason) as failure:
        parse_dpvl_block(packet)
    message = str(failure.value)
    captured = parse_edid(valid.raw[:128] + packet)
    item, = inspect_document(captured)["extensions"]
    assert item["checksum_valid"] and item["raw"] == packet.hex()
    assert item["error"] == message and item["decoded"] is None and "dpvl_fields" not in item
    fields = dict(format_all_fields(captured))
    assert fields["Extension 1 Error"] == message and "Frame buffer slice" not in fields
    # A base edit neither discards the damage nor makes it an inherited capability.
    renamed = edit_document(captured.raw, [{"type": "set_monitor_name", "params": {"name": "Panel B"}}])
    assert renamed.raw[:128] != captured.raw[:128]
    assert serialize(renamed)[128:] == serialize(captured)[128:] == packet
    for before, after in ((valid, captured), (captured, renamed)):
        review = review_document(before.raw, after.raw)
        assert not review["can_draft"] and not review["valid_export"] and not review["can_activate"]
        assert any(message in error for error in review["draft_errors"])
        for validate in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match=reason):
                validate(before.raw, after.raw)


@pytest.mark.parametrize("offset", [1, 2], ids=["extension", "protocol"])
def test_future_dpvl_versions_preserve_opaque_payload_without_guessing_v1_fields(offset):
    data = bytearray(_packet()[:127])
    data[offset] = 0x11
    data[3] = 0xFF  # Invalid as a 1.0 level, undefined for this later layout.
    packet = _block(data)
    with pytest.raises(ValueError, match="extension and protocol versions"):
        parse_dpvl_block(packet)
    captured = _source(extensions=(packet,))
    item, = inspect_document(captured)["extensions"]
    assert item["checksum_valid"] and item["error"] is None
    assert item["decoded"] is None and "dpvl_fields" not in item
    assert dict(format_all_fields(captured))["Extension 1 Payload"] == packet[1:127].hex(" ").upper()
    renamed = edit_document(captured.raw, [{"type": "set_monitor_name", "params": {"name": "Panel B"}}])
    assert serialize(renamed)[128:] == packet
    review = review_document(captured.raw, renamed.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="Unrecognized timing content in extension 0x60"):
            validate(captured.raw, renamed.raw)


def test_dpvl_native_buffer_and_transport_are_separate_and_inspectable():
    raw = _packet()
    document = _source(extensions=(raw,))
    info = document.extension(1).decoded
    assert isinstance(info, DpvlBlock)
    assert (info.native_width, info.native_height) == (1920, 1080)
    assert (info.buffer_width, info.buffer_height) == (4096, 2048)
    assert info.porches == (1, 2, 3, 32, 40, 48)
    assert info.transmission_rate == 600 and info.packet_mask == 255
    assert info.rgb_bits == (10, 8, 8) and info.gamma_bits == (10, 8, 10)
    assert (info.max_input_width, info.max_output_width) == (1920, 3840)
    assert info.delays_ps[:4] == (0, 46, 1_600_000_000_000, None)
    decoded = inspect_document(document)["extensions"][0]
    assert decoded["decoded"]["delays_ps"][3] is None
    report = dict(format_all_fields(document))
    assert report["Frame buffer slice"] == "4096 × 2048"
    assert report["Video packet delay"] == "Over 1.6 s · USB polling recommended"
    assert report["Minimum horizontal front, sync, back"] == "32, 40, 48 pixels"
    validate_export(document.raw, set_monitor_name(document, "Panel B").raw)
    validate_candidate(document.raw, document.raw)
    # A changed delay is still a capability edit even if its code is defined.
    other = _source(extensions=(_packet(bytes([0, 2, 254, 255]) + bytes(18)),))
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="DPVL-EXT packet capabilities"):
            validate(document.raw, other.raw)
    with pytest.raises(ValueError, match="DPVL-EXT packet capabilities"):
        validate_candidate(document.raw, _source(extensions=()).raw)


@pytest.mark.parametrize("local", [_packet(), _DPVL], ids=["v1", "opaque"])
def test_resolution_copy_keeps_local_dpvl_when_extensions_move(local):
    cta = _source().extension(1).raw
    target = _source(extensions=(local, cta))
    donor = _source(extensions=(cta, _packet(bytes(22))))
    copied = copy_resolutions(target, donor.raw)
    assert copied.raw[128:] == cta + local
    assert cru_file_copy(target.raw, donor.raw)[128:] == donor.raw[128:]


@pytest.mark.parametrize("local_count, donor_count", [(0, 1), (1, 0), (1, 2), (2, 1)])
def test_resolution_copy_rejects_unpaired_dpvl(local_count, donor_count):
    target = _source(extensions=(_packet(),) * local_count)
    donor = _source(extensions=(_packet(bytes(22)),) * donor_count)
    if donor_count > local_count:
        with pytest.raises(ValueError, match="Cannot copy foreign DPVL-EXT"):
            copy_resolutions(target, donor.raw)
    else:
        # D2.31: unconflicting target-local DPVL-EXT blocks are retained when donor omits them.
        copied = copy_resolutions(target, donor.raw)
        assert [e.raw for e in copied.extensions if e.tag == 0x60] == [_packet()] * local_count
    assert cru_file_copy(target.raw, donor.raw)[128:] == donor.raw[128:]


def test_resolution_copy_reserves_dpvl_defaults_before_matching():
    first, second = _packet(), _packet(bytes(22))
    target = _source(extensions=(first, second))
    donor = _source(extensions=(first, first))
    assert copy_model_resolutions(target, donor.raw, (1,)).raw[128:] == first + second
    assert copy_resolutions(target, donor.raw, restored_blocks=[1]).raw[128:] == first + second


def test_dpvl_packet_mask_follows_the_example_without_reversing_16_bit_words():
    # Appendix F, p. 84 shows 00 00 00 FF for all optional packets.
    # Tables 5-2, 5-8 and 5-11 encode its 10-bit RGB 5/4 and gamma as little-endian words.
    data = bytearray(_packet()[:127])
    data[0x14:0x16] = bytes.fromhex("99 19")
    data[0x23:0x25] = bytes.fromhex("4a 29")
    for mask in range(256):
        data[0x1A] = mask
        info = parse_dpvl_block(_block(data))
        assert info.packet_mask == mask
        assert info.color_formats == 1 and info.rgb_bits == info.gamma_bits == (10, 10, 10)
    for pos in (0x17, 0x18, 0x19):
        data[pos] = 1
        with pytest.raises(ValueError, match="packet bits"):
            parse_dpvl_block(_block(data))
        data[pos] = 0
    data[0x1A] = 0
    for level in (0, 1, 2):
        data[3] = level
        assert parse_dpvl_block(_block(data)).packet_mask == 0
    data[0x17] = 0x80
    raw = _block(data)
    document = _source(extensions=(raw,))
    assert document.extension(1).decoded.packet_mask is None
    assert dict(format_all_fields(document))["Optional extended packets"] == "Unresolved byte order · 80 00 00 00"
    assert serialize(set_monitor_name(document, "Panel B"))[128:] == raw
    for level in (0, 1):
        for field in ("80 00 00 00", "00 00 00 80"):
            data[3] = level
            data[0x17:0x1B] = bytes.fromhex(field)
            with pytest.raises(ValueError, match="require conformance level 2"):
                parse_dpvl_block(_block(data))


@pytest.mark.parametrize(("mode", "absent_width", "expected"), [
    (0x00, None, "Integer-only shrinkage, integer-only expansion"),
    (0x01, None, "Variable shrinkage, integer-only expansion"),
    (0x12, None, "Integer-only shrinkage, variable expansion, alpha blending"),  # Appendix F, p. 84
    (0x03, None, "Variable shrinkage, variable expansion"),
    (0x00, 0x1E, "Scaling unavailable"),
    (0x10, 0x20, "Scaling unavailable, alpha blending"),
])
def test_dpvl_scaling_directions_and_unavailable_width(mode, absent_width, expected):
    data = bytearray(_packet()[:127])
    data[0x1B] = mode
    if absent_width is not None:
        data[absent_width:absent_width + 2] = b"\0\0"
    document = _source(extensions=(_block(data),))
    assert dict(format_all_fields(document))["Scaling options"] == expected


def test_dpvl_delay_table_uses_rounded_decades_and_an_open_final_interval():
    # DPVL 1.0 p. 28. The digest covers all 256 printed entries in code order,
    # each in integer picoseconds, with -1 for the status-poll sentinel.
    values = []
    for first in range(0, 256, 22):
        group = bytes(range(first, min(first + 22, 256)))
        info = parse_dpvl_block(_packet(group.ljust(22, b"\0")))
        values.extend(info.delays_ps[:len(group)])
    wire = ",".join(str(v if v is not None else -1) for v in values)
    expected = "efb54fc6f0bd289746faab81b6ef632cfc42e3218fa8d8e430f67a8707d2c20a"
    assert hashlib.sha256(wire.encode()).hexdigest() == expected
    with pytest.raises(ValueError, match="128-byte"):
        parse_dpvl_block(_packet()[:-1])


@pytest.mark.e2e
def test_dpvl_read_only_display_highlights_exact_delay_and_transport_bytes(display_page):
    original = _source(extensions=(_packet(),)).raw
    page = start(display_page, original)
    view(page, "extensions")
    editor = page.locator("#organizer")
    editor.get_by_text("Packet delays", exact=True).click()
    assert "Over 1.6 s" in editor.inner_text()
    assert "Variable shrinkage, variable expansion, alpha blending" in editor.inner_text()
    fields = page.locator("#document-fields")
    fields.get_by_text("Extension 1 · DPVL-EXT", exact=True).click()
    for label, span in (("Video packet delay", "169–169"), ("Packet rate limit", "138–139"),
                        ("Scaling options", "155–155")):
        row = fields.get_by_role("rowheader", name=label, exact=True).locator("..")
        assert row.get_attribute("title") == "Byte offsets " + span
    assert current(page) == original and not display_page.bodies("/api/write")
