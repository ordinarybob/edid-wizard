"""CRU's manual CTA codes are editable as complete offline records."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from edid_wizard import cli
from edid_wizard.editor import edit_document, review_document
from edid_wizard.interchange import EXPORT_FORMATS, export_edid, import_edid
from edid_wizard.layout import collections, encode_displayid
from edid_wizard.modifier import add_audio_format, add_extension, edit_record, set_speaker_allocation
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_draft, validated_document
from tests.test_delivery import _display


def _source(embedded: bool, *extra: bytes) -> bytes:
    doc = add_extension(parse_edid(_display()), "displayid-2" if embedded else "cta")
    records = [b"\x41\x10", *extra]
    if embedded:
        records = [encode_displayid(0x81, 0, b"".join(records))]
    for row in records:
        doc = edit_record(doc, 1, "add", wire=row)
    return doc.raw


def _raw(source: bytes, action: str, **params: object) -> bytes:
    if source[128] == 0x70:
        params["collection_index"] = 0
    return edit_document(source, [{"type": "edit_record", "params": {"index": 1, "action": action, **params}}]).raw


def _draft(source: bytes, wire: bytes, reason: str) -> bytes:
    candidate = _raw(source, "add", wire=wire.hex())
    assert next(collections(parse_edid(candidate)))[-1].wire == wire
    review = review_document(source, candidate)
    assert review["can_draft"], review["draft_errors"]
    assert not review["valid_export"] and not review["can_activate"]
    assert reason in review["errors"][0]
    with pytest.raises(ValueError, match=reason):
        validate_candidate(source, candidate)
    for fmt in EXPORT_FORMATS:
        assert import_edid(export_edid(candidate, fmt), fmt) == candidate
    return candidate


@pytest.mark.parametrize("embedded", [False, True])
def test_manual_tv_codes_retain_slots_and_do_not_create_modes(embedded: bool) -> None:
    source = _source(embedded)
    for header in (b"\x41", b"\xe2\x0e"):
        for code in (0, 128, 220, 253, 254, 255):
            raw = _draft(source, header + bytes([code]), f"Unknown standard video code {code}")
            assert inventory(parse_edid(raw)).modes == inventory(parse_edid(source)).modes
    # 129–192 in an SVD encode a native VIC, not another set of unknown mode numbers.
    known = _raw(source, "add", wire="4481c0c1db")
    assert [mode.code for mode in inventory(parse_edid(known)).modes[-4:]] == [1, 64, 193, 219]


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("code", [0, 128, 220, 254, 255])
def test_remove_manual_tv_code_by_slot_preserves_links(embedded: bool, code: int) -> None:
    # SVDs are 16 in the first record, then 4, the unknown byte and 95.
    # Removing local slot 1 shifts VIC 95 from global slot 3 to 2. SVR 254
    # addresses Type VIII independently of an SVD with the same byte.
    type8 = bytes.fromhex("e3 23 01 48")
    preference = bytes.fromhex("e2 0d fe")
    hdmi = bytes.fromhex("6c 03 0c 00 10 00 00 00 20 80 21 01")
    source = _source(embedded, bytes([0x43, 4, code, 95]), bytes.fromhex("e2 0f 0c"),
                     hdmi + b"\x30", type8, preference)
    params = {"vic": code, "record_index": 1, "index": 1}
    target = {"extension": 1, "collection": 0} if embedded else {"extension": 1}
    result = edit_document(source, [{"type": "remove_video_mode", "params": params, **target}])
    assert result.raw == _source(embedded, bytes.fromhex("42 04 5f"), bytes.fromhex("e2 0f 04"),
                                 hdmi + b"\x20", type8, preference)
    assert not review_document(source, result.raw)["can_activate"]


@pytest.mark.parametrize("embedded", [False, True])
@pytest.mark.parametrize("restricted", [False, True])
def test_decimal_other_vics_stay_offline_and_repair_by_slot(embedded, restricted):
    source = _source(embedded)
    target = {"extension": 1, "collection": 0} if embedded else {"extension": 1}
    slot = dict(record_index=1, index=0) if restricted else dict(record_index=0, index=1)

    def change(raw, operation, **values):
        params = {"y420_only": restricted, **values}
        return edit_document(raw, [{"type": operation, **target, "params": params}]).raw

    regular = change(source, "add_video_mode", vic=97)
    for code in (0, 128, 220, 254, 255):
        with pytest.raises(ValueError, match="defined"):
            change(source, "add_video_mode", vic=code)
        raw = change(source, "add_video_mode", vic=code, allow_unassigned=True)
        assert raw == change(regular, "set_video_mode", **slot, vic=code, allow_unassigned=True)
        expected = [b"\x41\x10", bytes((0xE2, 14, code))] if restricted else [bytes((0x42, 16, code))]
        assert [r.wire for r in next(collections(parse_edid(raw)))] == expected
        assert inventory(parse_edid(raw)).modes == inventory(parse_edid(source)).modes
        review = review_document(source, raw)
        assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
        assert f"Unknown standard video code {code}" in review["errors"][0]
        with pytest.raises(ValueError, match="Unknown standard video code"):
            validate_candidate(source, raw)
        assert change(raw, "set_video_mode", **slot, vic=97) == regular
        assert change(raw, "remove_video_mode", **slot, vic=code) == source

    for bad in (-1, False, 129, 144, 192, 256, 1.0):
        with pytest.raises(ValueError):
            change(source, "add_video_mode", vic=bad, allow_unassigned=True)
    for bad in (0, 128, 220, 255):
        with pytest.raises(ValueError, match="native flag"):
            change(source, "add_video_mode", vic=bad, native=True, allow_unassigned=True)
    with pytest.raises(ValueError):
        change(source, "add_video_mode", vic=220, allow_unassigned=1)
    with pytest.raises(ValueError, match="already present"):
        change(source, "add_video_mode", vic=16, allow_unassigned=True)


def test_decimal_y420_list_checks_native_aliases_and_explicit_draft_intent():
    from edid_wizard.modifier import set_y420_video_modes

    doc = parse_edid(_source(False))
    with pytest.raises(ValueError, match="defined"):
        set_y420_video_modes(doc, [255])
    new = set_y420_video_modes(doc, [1, 255], native_vics=[1], allow_unassigned=True)
    assert next(collections(new))[-1].wire == bytes.fromhex("e3 0e 81 ff")
    assert not review_document(doc.raw, new.raw)["valid_export"]
    for codes in ([129], [1, 129], [255, 255], [256]):
        with pytest.raises(ValueError):
            set_y420_video_modes(doc, codes, allow_unassigned=True)
    with pytest.raises(ValueError, match="boolean"):
        set_y420_video_modes(doc, [], allow_unassigned=1)


def test_remove_manual_tv_code_requires_the_record_slot_and_matching_byte() -> None:
    source = _source(False, bytes.fromhex("43 81 ff 00"))

    def remove(vic, **selector):
        return edit_document(source, [{"type": "remove_video_mode", "params": {"vic": vic, **selector}}])

    for selector in ({}, {"index": 2}, {"record_index": 1}):
        with pytest.raises(ValueError, match="VIC must be a defined"):
            remove(255, **selector)
    with pytest.raises(ValueError, match="out of range"):
        remove(255, record_index=1, index=3)
    with pytest.raises(ValueError, match="not found"):
        remove(255, record_index=0, index=0)
    with pytest.raises(ValueError, match="not found"):
        remove(254, record_index=1, index=1)
    with pytest.raises(ValueError, match="not found"):
        remove(255, record_index=1, index=2)
    with pytest.raises(ValueError, match="not found"):
        remove(129, record_index=1, index=0)
    with pytest.raises(ValueError):
        remove(False, record_index=1, index=2)
    assert remove(1, record_index=1, index=0).raw == _source(False, bytes.fromhex("42 ff 00"))


def _hdmi_step(embedded, vics, **options):
    target = {"extension": 1, "collection": 0} if embedded else {"extension": 1}
    return {"type": "set_hdmi_vics", "params": {"vics": vics, **options}, **target}


@pytest.mark.parametrize("embedded", [False, True])
def test_hdmi_vic_opt_in_preserves_known_aliases_and_other_fields(embedded: bool) -> None:
    # All four CTA aliases, two latency pairs, image size and one frame-packing entry.
    aliases = bytes.fromhex("44 5f 5e 5d 62")
    prefix = "03 0c 00 10 00 00 44 e0 01 02 03 04 90 "
    source = _source(embedded, aliases, bytes.fromhex("70 " + prefix + "21 01 00"))
    codes = [0, 1, 5, 2, 255, 3, 4]
    with pytest.raises(ValueError, match="codes 1-4"):
        edit_document(source, [_hdmi_step(embedded, codes)])
    draft = edit_document(source, [_hdmi_step(embedded, codes, allow_unassigned=True)])
    expected = bytes.fromhex("76 " + prefix + "e1 00 01 05 02 ff 03 04 00")
    assert draft.raw == _source(embedded, aliases, expected)
    review = review_document(source, draft.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert [m.code for m in inventory(draft).modes if m.source.endswith("HDMI VIC")] == [1, 2, 3, 4]
    with pytest.raises(ValueError, match="Unknown HDMI VIC 0"):
        validate_candidate(source, draft.raw)
    repaired = edit_document(draft.raw, [_hdmi_step(embedded, [1])])
    assert repaired.raw == source
    assert review_document(source, repaired.raw)["valid_export"]


def test_hdmi_vic_opt_in_preserves_alias_count_and_type_checks() -> None:
    source = _source(False, bytes.fromhex("65 03 0c 00 10 00"))
    for vic, alias in [(1, 95), (2, 94), (3, 93), (4, 98)]:
        with pytest.raises(ValueError, match=f"matching CTA VICs.*{alias}"):
            edit_document(source, [_hdmi_step(False, [0, vic], allow_unassigned=True)])
    for codes in ([-1], [256], [False], [5.0], ["5"], [5, 5], list(range(5, 13))):
        with pytest.raises(ValueError):
            edit_document(source, [_hdmi_step(False, codes, allow_unassigned=True)])
    for opt_in in (False, 1, "true"):
        with pytest.raises(ValueError):
            edit_document(source, [_hdmi_step(False, [255], allow_unassigned=opt_in)])


@pytest.mark.parametrize("embedded", [False, True])
def test_cli_unassigned_hdmi_codes_require_plan_opt_in_and_draft(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], embedded: bool,
) -> None:
    source, plan, out = tmp_path / "input.bin", tmp_path / "plan.json", tmp_path / "draft.bin"
    source.write_bytes(_source(embedded, bytes.fromhex("65 03 0c 00 10 00")))
    args = ["modify", str(source), "--plan", str(plan), "-o", str(out), "--confirm", "--json"]
    codes = [0, 5, 255]
    plan.write_text(json.dumps([_hdmi_step(embedded, codes)]), encoding="utf-8")
    assert cli.main([*args, "--draft"]) != 0 and not out.exists()
    plan.write_text(json.dumps([_hdmi_step(embedded, codes, allow_unassigned=True)]), encoding="utf-8")
    assert cli.main(args) != 0 and not out.exists()
    capsys.readouterr()
    assert cli.main([*args, "--draft"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["written"] and result["draft"] and not result["can_activate"]
    assert out.read_bytes() == _source(embedded, bytes.fromhex("6d 03 0c 00 10 00 00 00 20 00 60 00 05 ff"))


@pytest.mark.parametrize("embedded", [False, True])
def test_manual_hdmi_codes_are_draft_only_and_keep_their_actual_number(embedded: bool) -> None:
    source = _source(embedded)
    # HDMI VSDB with a 1.0.0.0 address, both latency pairs and a one-byte VIC list.
    header = bytes.fromhex("6f 03 0c 00 10 00 00 00 e0 01 02 03 04 00 20")
    for code in (0, 5, 128, 255):
        raw = _draft(source, header + bytes([code]), f"Unknown HDMI VIC {code}")
        assert f"Unknown HDMI VIC {code}" in inventory(parse_edid(raw)).unresolved[0]
        with pytest.raises(ValueError, match=f"Unknown HDMI VIC {code}"):
            validated_document(raw)
    # A reserved CTA SVD 0 must never masquerade as a matching HDMI alias.
    both = _raw(raw, "add", wire="4100")
    with pytest.raises(ValueError, match="Unknown HDMI VIC 255"):
        validated_document(both)


@pytest.mark.parametrize(("tail", "reason"), [
    ("40 ff 01", "matching CTA"),  # Known HDMI VIC 1 still needs CTA VIC 95.
    ("40 ff", "Truncated HDMI"),  # Length claims a second VIC.
    ("21 ff", "Truncated HDMI"),  # The stated 3D data is missing.
])
def test_unknown_hdmi_code_does_not_disable_other_draft_checks(tail: str, reason: str) -> None:
    payload = bytes.fromhex("03 0c 00 10 00 00 00 20 00 " + tail)
    with pytest.raises(ValueError, match=reason):
        raw = _raw(_source(False), "add", wire=(bytes([0x60 | len(payload)]) + payload).hex())
        validate_draft(raw)


@pytest.mark.parametrize("embedded", [False, True])
def test_manual_audio_codes_require_exact_descriptor_preservation(embedded: bool) -> None:
    source = _source(embedded, bytes.fromhex("23 09 07 01"))
    for ext in (None, 0, 1, 2, 3, 9, *range(16, 32)):
        # CRU accepts high bits for a 32-channel count and a manual flag byte.
        manual = bytes([0x23, 0x87 if ext is None else 0xFF, 0x84, 0xFF if ext is None else ext << 3 | 7])
        raw = _draft(source, manual, "Unsupported CTA audio")
        assert _raw(raw, "remove", position=2) == source
        validate_candidate(raw, _raw(raw, "move", position=2, destination=0))


def test_dra_is_a_defined_audio_extension() -> None:
    # DRA is a defined extension even though CRU 1.5.3 uses its generic Extension form.
    dra = add_audio_format(parse_edid(_source(False)), 15, 2, [48], format_code_extension=7)
    assert dra.cta and dra.cta.audio_data_block[0].raw == bytes.fromhex("79 04 38")
    assert not any("Unsupported CTA audio" in w for w in review_document(dra.raw, dra.raw)["warnings"])


def test_lpcm_3d_retains_both_extended_channel_bits() -> None:
    source = _source(False, bytes.fromhex("83 0f 00 00"))
    edited = _raw(source, "add", wire="23ff8469")
    review = review_document(source, edited)
    assert review["valid_export"] and not review["can_activate"]
    assert not any("Reserved CTA audio" in w for w in review["warnings"])


@pytest.mark.parametrize(("wire", "replacement"), [
    ("23790422", "23f90422"),  # HE AAC cannot use LPCM 3D's larger channel field.
    ("23790422", "23798422"),
    ("23780460", "23790460"),  # AC-4 and Auro-Cx have no channel count.
    ("23780470", "23790470"),
    ("23090401", "23090481"),  # The high bits do not encode LPCM bit depths or WMA profiles.
    ("23710401", "23710481"),
])
def test_manual_audio_cannot_hide_bits_in_known_formats(wire: str, replacement: str) -> None:
    source = _source(False, bytes.fromhex(wire))
    changed = _raw(source, "replace", position=1, wire=replacement)
    validate_draft(changed)
    with pytest.raises(ValueError, match="Reserved CTA audio"):
        validate_candidate(source, changed)


@pytest.mark.parametrize(("wire", "replacement"), [
    ("238784ff", "23878400"),  # Format 0 has no defined third-byte semantics.
    ("23ff84ff", "23ff04ff"),  # The high bit is not a known channel field for extension 31.
])
def test_an_opaque_descriptor_cannot_be_modified_or_duplicated(wire: str, replacement: str) -> None:
    source = _source(False, bytes.fromhex(wire))
    changed = _raw(source, "replace", position=1, wire=replacement)
    with pytest.raises(ValueError, match="Unsupported CTA audio"):
        validate_candidate(source, changed)
    with pytest.raises(ValueError, match="Unsupported CTA audio"):
        validate_candidate(source, _raw(source, "copy", position=1))


@pytest.mark.parametrize("embedded", [False, True])
def test_reserved_colorimetry_can_be_drafted_reordered_or_cleared(embedded: bool) -> None:
    source = _source(embedded, bytes.fromhex("e3 05 80 01"))
    for bit in (1, 2, 3):
        wire = bytes([0xE3, 5, 0x80, 1 | 1 << bit])
        raw = _draft(source, wire, f"MD{bit}")
        moved = _raw(raw, "move", position=2, destination=0)
        validate_candidate(raw, moved)
        cleared = _raw(raw, "replace", position=2, wire="e3058001")
        validate_candidate(raw, cleared)


def test_colorimetry_plan_needs_explicit_permission_and_cli_draft(tmp_path: Path) -> None:
    source, plan, out = tmp_path / "input.bin", tmp_path / "plan.json", tmp_path / "draft.bin"
    source.write_bytes(_source(False))
    args = ["modify", str(source), "--plan", str(plan), "-o", str(out), "--confirm"]
    params = {"md2": True}
    step = {"type": "set_colorimetry", "params": params}
    plan.write_text(json.dumps([step]), encoding="utf-8")
    assert cli.main([*args, "--draft"]) != 0 and not out.exists()
    params["allow_unassigned"] = True
    plan.write_text(json.dumps([step]), encoding="utf-8")
    assert cli.main(args) != 0 and not out.exists()
    assert cli.main([*args, "--draft"]) == 0
    assert out.read_bytes() == _source(False, bytes.fromhex("e3 05 00 04"))


def test_a_reserved_bit_in_another_record_cannot_authorize_a_copy() -> None:
    source = _source(False, bytes.fromhex("e3 05 80 03"), bytes.fromhex("e3 05 80 01"))
    duplicate = _raw(source, "replace", position=2, wire="e3058003")
    with pytest.raises(ValueError, match="MD1"):
        validate_candidate(source, duplicate)


@pytest.mark.parametrize("embedded", [False, True])
def test_moving_inherited_reserved_bits_cannot_promote_md0(embedded: bool) -> None:
    source = _source(embedded, bytes.fromhex("e3 05 80 00"), bytes.fromhex("e3 05 80 0f"))
    moved = _raw(source, "move", position=2, destination=0)
    with pytest.raises(ValueError, match="colorimetry in the first block"):
        validate_candidate(source, moved)


@pytest.mark.parametrize("embedded", [False, True])
def test_speaker_deprecation_distinguishes_legacy_from_reserved_bits(embedded: bool) -> None:
    for bit in range(24):
        source = _source(embedded, b"\x83" + (1 << bit).to_bytes(3, "little"))
        review = review_document(source, source)
        assert review["can_activate"]
        warnings = review["warnings"]
        assert any("deprecated speaker" in w for w in warnings) == (7 <= bit <= 19)
        assert any("Use Room Configuration" in w for w in warnings) == (7 <= bit <= 18)
        assert any("Room Configuration reserves this bit" in w for w in warnings) == (bit == 19)
        assert any(f"Reserved Speaker Allocation bit {bit} " in w for w in warnings) == (bit >= 20)
        assert any("sets speaker bit 6" in w for w in review["warnings"]) == (bit == 6)


@pytest.mark.parametrize(("layout", "wire", "deprecated"), [
    ("stereo", "83010000", False), ("legacy-5.1", "830f0000", False), ("legacy-7.1", "834f0000", False),
    ("5.1", "83070800", True), ("7.1", "830f0800", True),
])
def test_speaker_presets_preserve_cru_masks_and_warn_for_extended_positions(
    layout: str, wire: str, deprecated: bool,
) -> None:
    source = parse_edid(_source(False))
    edited = set_speaker_allocation(source, layout=layout)
    assert next(collections(edited))[-1].wire.hex() == wire
    warnings = review_document(source.raw, edited.raw)["new_warnings"]
    assert any("deprecated speaker" in w and "Room Configuration" in w for w in warnings) == deprecated
    assert any("no six-channel PCM match" in w for w in warnings) == (layout == "5.1")
    assert any("six positions (allocation 0Bh)" in w for w in warnings) == (layout == "7.1")


@pytest.mark.parametrize("wire", ["41ff", "6b030c0010000000200020ff", "238784ff", "23ff84ff", "e305800f"])
def test_cli_requires_explicit_draft_for_manual_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], wire: str,
) -> None:
    source, plan, out = tmp_path / "input.bin", tmp_path / "plan.json", tmp_path / "draft.bin"
    source.write_bytes(_source(False))
    params = {"index": 1, "action": "add", "wire": wire}
    plan.write_text(json.dumps([{"type": "edit_record", "params": params}]), encoding="utf-8")
    args = ["modify", str(source), "--plan", str(plan), "-o", str(out), "--confirm", "--json"]
    assert cli.main(args) != 0 and not out.exists()
    capsys.readouterr()
    assert cli.main([*args, "--draft"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["written"] and result["draft"] and not result["can_activate"]
    assert out.read_bytes() == _raw(source.read_bytes(), "add", wire=wire)
