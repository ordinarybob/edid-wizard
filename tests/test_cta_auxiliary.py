"""Reference vectors for EDID analog inputs and CTA metadata."""

from __future__ import annotations

import pytest

from edid_wizard.interchange import model_selector
from edid_wizard.layout import checksum_block, encode_displayid, pack_displayid
from edid_wizard.modifier.base import set_base_features
from edid_wizard.modifier.cta import (
    set_colorimetry,
    set_dolby_audio,
    set_hdr10_plus,
    set_infoframes,
    set_speaker_allocation,
)
from edid_wizard.parser import parse_edid


def _edid(lg_g4, records="", *, revision=4, video_input=0x80, nested=False):
    base = bytearray(lg_g4.base.raw)
    base[19:21] = bytes([revision, video_input])
    base[126] = 1
    data = bytes.fromhex(records)
    if nested:
        ext = pack_displayid(b"\x70\x20\0\x02" + bytes(124), [encode_displayid(0x81, 0, data)])
        return parse_edid(checksum_block(base) + ext).with_cta_collection(1, 0)
    block = bytes([2, 3, 4 + len(data), 0x40]) + data
    return parse_edid(checksum_block(base) + checksum_block(block.ljust(128, b"\0")))


@pytest.mark.parametrize("revision", [3, 4])
@pytest.mark.parametrize("value", range(4))
def test_analog_input_level_encodings_preserve_unrelated_bits(lg_g4, revision, value):
    # E-EDID A1 Table 3.9, A2 Table 3.11, byte 14h, bits 6..5.
    old = _edid(lg_g4, revision=revision, video_input=0x1F)
    result = set_base_features(old, analog_level=value)
    assert result.raw[20] == value * 32 + 31
    assert result.raw[:20] == old.raw[:20] and result.raw[21:127] == old.raw[21:127]
    assert result.raw[128:] == old.raw[128:] and sum(result.base.raw) % 256 == 0
    info = result.base.features.video_input
    assert info.analog_level == value and not info.is_digital
    assert info.interface is info.bit_depth is info.dfp_compatible is None
    assert info.blank_to_black_setup and info.separate_sync and info.composite_sync
    assert info.sync_on_green and info.serration


@pytest.mark.parametrize("key,mask", [
    ("blank_to_black_setup", 16), ("separate_sync", 8), ("composite_sync", 4), ("sync_on_green", 2), ("serration", 1),
])
def test_analog_input_individual_flags(lg_g4, key, mask):
    base = _edid(lg_g4, video_input=0x20 | int(key != "serration"))
    result = set_base_features(base, **{key: True})
    assert result.raw[20] == base.raw[20] | mask
    assert getattr(result.base.features.video_input, key) is True
    assert set_base_features(result, **{key: False}).raw == base.raw
    with pytest.raises(ValueError, match="analog video input"):
        set_base_features(lg_g4, **{key: False})
    with pytest.raises(ValueError, match="boolean"):
        set_base_features(base, **{key: 1})


def test_analog_revision_specific_serration_and_validation(lg_g4):
    modern = _edid(lg_g4, video_input=8)
    for invalid in (-1, 4, 2.0, "0", False):
        with pytest.raises(ValueError, match="analog_level"):
            set_base_features(modern, analog_level=invalid)
    with pytest.raises(ValueError, match="analog video input"):
        set_base_features(lg_g4, analog_level=0)
    with pytest.raises(ValueError, match="serration"):
        set_base_features(modern, sync_on_green=True)
    assert set_base_features(modern, sync_on_green=True, serration=True).raw[20] == 11
    old = _edid(lg_g4, revision=3, video_input=8)
    assert set_base_features(old, composite_sync=True).raw[20] == 12
    conflict = _edid(lg_g4, video_input=12)
    assert any("serration" in warning for warning in conflict.base.parse_warnings)
    assert set_base_features(conflict, analog_level=3).raw[20] == 108
    assert set_base_features(conflict, serration=True).raw[20] == 13


def test_colorimetry_profile_and_legacy_speaker_do_not_damage_surrounding_bits(lg_g4):
    source = _edid(lg_g4, "e3 05 02 fe 83 e0 41 e7")
    result = set_speaker_allocation(set_colorimetry(source, md0=True), tpls_tprs=True)
    assert result.cta.raw[4:12].hex() == "e30502ff83e041ef"
    assert result.cta.colorimetry.metadata_profiles == 15 and result.cta.speaker_allocation.tpls_tprs
    assert set_colorimetry(set_speaker_allocation(result, tpls_tprs=False), md0=False).raw == source.raw


def test_infoframes_table_example_and_typed_round_trip(lg_g4):
    # CTA-861-I §7.5.9 and example at offsets BA..C4. OUI is little-endian.
    code = "ea20000321fa1200010603"
    source = _edid(lg_g4, code)
    data = source.cta.records[0].decoded
    descriptors = [(1, 0x0012FA, b"\1"), (6, None, b""), (3, None, b"")]
    assert data.additional_vsifs == 3 and data.descriptors == descriptors and not data.processing_data
    assert set_infoframes(_edid(lg_g4), 3, descriptors).raw == source.raw
    new = set_infoframes(source, 0, list(reversed(descriptors)))
    assert new.cta.raw[4:15].hex() == "ea200000030621fa120001"
    assert set_infoframes(new, 3, descriptors).raw == source.raw


def test_future_processing_bytes_are_retained_and_priority_limits_checked(lg_g4):
    edid = _edid(lg_g4, "e5202000aa03")
    assert edid.cta.records[0].decoded.processing_data == b"\xaa"
    maximum = [(1, 0xFFFFFF, b"\x01" * 7), (1, 0, b"\x03" * 7)] + [(2, None, b"")] * 5
    result = set_infoframes(edid, 255, maximum)
    assert result.cta.raw[4:9] == bytes.fromhex("ff2020ffaa")
    assert result.cta.records[0].decoded.descriptors == maximum
    with pytest.raises(ValueError, match="31 payload"):
        set_infoframes(edid, 1, [*maximum, (2, None, b"")])


@pytest.mark.parametrize("invalid", [
    [(1, None, b"")], [(1, -1, b"")], [(1, 0x1000000, b"")], [(1, 0, b"x" * 8)],
    [(2, None, b"x")], [(2, 1, b"")], [(3, None, "")], [(True, None, b"")], [(1,)], [{}], "data",
])
def test_infoframe_types_and_lengths(lg_g4, invalid):
    with pytest.raises(ValueError):
        set_infoframes(_edid(lg_g4), 0, invalid)


@pytest.mark.parametrize("record", [
    "e2 20 00", "e3 20 01 00", "e3 20 20 00", "e4 20 00 00 00", "e6 20 00 00 01 20 21",
    "e7 20 00 00 21 20 21 22", "e4 01 8b 84 90", "e5 11 46 d0 00 70",
])
def test_truncated_auxiliary_metadata_is_bounded_to_one_record(lg_g4, record):
    src = _edid(lg_g4, record + " 41 10")
    first, second = src.cta.records
    assert first.error and first.decoded is None
    assert second.decoded[0].vic == 16
    assert src.cta.raw[4:4 + len(bytes.fromhex(record))] == bytes.fromhex(record)


def test_hdr10_plus_vendor_luminance_and_indexed_edit(lg_g4):
    # HDR10+ OUI 0x90848B, code 0x6d from an independent edid-decode sample.
    src = _edid(lg_g4, "e5 01 8b8490 01 41 10 e7 01 8b8490 6d abcd")
    first, _, last = src.cta.records
    assert first.decoded.application_version == 1 and first.decoded.peak_luminance_index == 0
    assert last.decoded.full_frame_peak_luminance_index == 3 and last.decoded.peak_luminance_index == 6
    with pytest.raises(ValueError, match="Ambiguous"):
        set_hdr10_plus(src, 2)
    with pytest.raises(ValueError, match="record_index"):
        set_hdr10_plus(src, 2, record_index=1)
    result = set_hdr10_plus(src, 2, peak_luminance_index=15, full_frame_peak_luminance_index=1, record_index=2)
    assert result.cta.raw[4:20] == bytes.fromhex("e5 01 8b8490 01 41 10 e7 01 8b8490 f6 abcd")
    assert set_hdr10_plus(_edid(lg_g4), 1).cta.records[0].payload == first.payload
    for value in (4, True, -1):
        with pytest.raises(ValueError, match="application_version"):
            set_hdr10_plus(src, value, record_index=2)


def test_dolby_audio_uses_its_own_tag_preserves_reserved_bits_and_marks_basic_audio(lg_g4):
    source = _edid(lg_g4, "e7 11 46d000 78 80 f2")
    info = source.cta.records[0].decoded
    assert info.version == 1 and info.height_zone and info.surround_zone and info.center_zone
    assert not info.headphone_only and not info.mat_pcm_48_only and info.extra == b"\xf2"
    result = set_dolby_audio(source, center_zone=False, headphone_only=True, mat_pcm_48_only=True)
    assert result.cta.raw[4:12] == bytes.fromhex("e7 11 46d000 e8 81 f2")
    assert result.cta.dolby_vision_vsdb is None
    empty = _edid(lg_g4)
    empty = parse_edid(empty.base.raw + checksum_block(b"\x02\x03\x04" + bytes(125)))
    added = set_dolby_audio(empty, center_zone=True, height_zone=True, surround_zone=True)
    assert added.cta.basic_audio and added.cta.records[0].payload.hex() == "1146d0007000"
    with pytest.raises(ValueError, match="version 1"):
        set_dolby_audio(_edid(lg_g4, "e6 11 46d000 71 00"), height_zone=False)


def test_auxiliary_metadata_in_nested_collection(lg_g4):
    source = _edid(lg_g4, "e5 01 8b8490 39", nested=True)
    updated = set_infoframes(set_hdr10_plus(source, 0), 1, [(7, None, b"")])
    rows = updated.displayid.nested_cta_records
    assert rows[0].decoded.peak_luminance_index == 3 and rows[0].decoded.application_version == 0
    assert rows[1].decoded.additional_vsifs == 1 and rows[1].decoded.descriptors[0][0] == 7


@pytest.mark.parametrize("nested", [False, True])
def test_product_information_precedence_and_identifier_order(lg_g4, nested):
    from edid_wizard.editor import inspect_document
    from edid_wizard.format import format_base_block
    from edid_wizard.validation import validate_export

    original = _edid(lg_g4, "41 01 e4 21 56 34 12", nested=nested)
    named = _edid(lg_g4, "41 01 e8 21 56 34 12 00 41 42 43", nested=nested)
    assert original.product_information.identifier == "12-34-56"
    assert original.product_information.version is None
    assert original.display_name == original.base.monitor_name
    assert named.product_information.version == 0
    assert named.display_name == "ABC" and named.base.monitor_name == lg_g4.base.monitor_name
    assert inspect_document(named)["display_name"] == "ABC"
    fields = format_base_block(named)
    assert fields["Monitor Name"] == "ABC"
    assert fields["Base Monitor Name"] == lg_g4.base.monitor_name
    assert fields["CTA Manufacturer ID"] == "12-34-56"
    validate_export(original.raw, named.raw)


@pytest.mark.parametrize("nested", [False, True], ids=["cta", "embedded"])
def test_activation_compares_every_product_identifier(lg_g4, nested):
    from edid_wizard.validation import validate_candidate, validate_export

    first = "41 01 e5 21 30 52 53 00"
    source = _edid(lg_g4, first + " e5 21 30 52 53 00", nested=nested)
    changed = _edid(lg_g4, first + " e5 21 53 52 30 00", nested=nested)
    assert source.base.manufacturer_id != "CID"
    assert source.raw[-1] == changed.raw[-1]
    assert source.product_information.identifier == changed.product_information.identifier == "53-52-30"
    validate_candidate(source.raw, source.raw)
    validate_candidate(source.raw, _edid(lg_g4, first, nested=nested).raw)
    validate_export(source.raw, changed.raw)
    with pytest.raises(ValueError, match="CTA product identifier"):
        validate_candidate(source.raw, changed.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_product_identifier_group_bit_warns_without_changing_the_record(lg_g4, nested):
    from edid_wizard.editor import inspect_document

    # Public JetKVM default at d5afd0ac2a15 and a comparison with only
    # the three identifier bytes reversed. Either order passes the checksum.
    source = _edid(lg_g4, "41 01 e5 21 30 52 53 00", nested=nested)
    other = _edid(lg_g4, "41 01 e5 21 53 52 30 00", nested=nested)
    assert source.raw[-1] == other.raw[-1]
    original = source.raw
    assert source.product_information.identifier == "53-52-30"
    assert other.product_information.identifier == "30-52-53"
    for doc in (source, other):
        assert doc.product_information.version == 0 and doc.product_information.name is None
        assert doc.display_name == lg_g4.base.monitor_name
    note, = (s for s in inspect_document(source)["warnings"] if "group bit" in s)
    assert "53-52-30" in note and "least significant first" in note
    assert not any("group bit" in s for s in inspect_document(other)["warnings"])
    assert source.raw == original

    duplicate = _edid(lg_g4, "41 01 e6 21 56 34 12 00 41 e5 21 56 34 12 00", nested=nested)
    assert duplicate.display_name == "A"
    note, = (s for s in inspect_document(duplicate)["warnings"] if "without a name" in s)
    assert "base name" not in note


def test_product_information_identity_and_future_versions(lg_g4):
    from edid_wizard.validation import validate_candidate, validate_export

    original = _edid(lg_g4, "41 01 e4 21 56 34 12")
    renamed = _edid(lg_g4, "41 01 e7 21 56 34 12 00 41 1b")
    assert renamed.display_name == "A\\x1b"
    validate_candidate(original.raw, renamed.raw)
    other = _edid(lg_g4, "41 01 e4 21 12 34 56")
    validate_export(original.raw, other.raw)
    with pytest.raises(ValueError, match="CTA product identifier"):
        validate_candidate(original.raw, other.raw)
    future = _edid(lg_g4, "41 01 e7 21 56 34 12 01 fe ff")
    assert future.product_information.version == 1 and future.product_information.name is None
    assert future.display_name == original.base.monitor_name
    validate_export(original.raw, future.raw)
    with pytest.raises(ValueError, match="vendor-specific"):
        validate_candidate(original.raw, future.raw)


def test_product_information_allows_repairs_and_only_first_controls_name(lg_g4):
    from edid_wizard.validation import validate_candidate, validate_export

    good = _edid(lg_g4, "41 01 e4 21 56 34 12")
    for records in ("e3 21 56 34", "e6 21 56 34 12 00 80", "ff 21 56 34 12 00" + " 61" * 26,
                    "e4 21 56 34 12 e6 21 56 34 12 00 41"):
        bad = _edid(lg_g4, "41 01 " + records)
        assert bad.display_name == good.base.monitor_name
        validate_export(bad.raw, good.raw)
        for check in validate_export, validate_candidate:
            with pytest.raises(ValueError, match="CTA product"):
                check(good.raw, bad.raw)


@pytest.mark.parametrize("nested", [False, True], ids=["cta", "embedded"])
def test_cid_cannot_delegate_to_an_inherited_truncated_pidb(lg_g4, nested):
    from edid_wizard.modifier.base import set_manufacturer_id
    from edid_wizard.validation import validate_export

    original = _edid(lg_g4, "41 01 e3 21 56 34", nested=nested)
    assert original.product_information.identifier is None
    delegated = set_manufacturer_id(original, "CID")
    with pytest.raises(ValueError, match="CID"):
        model_selector(delegated.raw)
    with pytest.raises(ValueError, match="CID requires"):
        validate_export(original.raw, delegated.raw)


@pytest.mark.parametrize("pidb,company", [
    ("e5 21 00 00 00 00", "00-00-00"),  # Three zero octets and version zero are present.
    ("e6 21 56 34 12 00 80", "12-34-56"),  # An inherited invalid name leaves the identifier readable.
    ("e7 21 56 34 12 01 fe ff", "12-34-56"),  # A future version leaves the rest of the payload opaque.
])
def test_cid_uses_the_identifier_independently_of_the_product_name(lg_g4, pidb, company):
    from edid_wizard.modifier.base import set_manufacturer_id
    from edid_wizard.validation import validate_export

    original = _edid(lg_g4, "41 01 " + pidb)
    delegated = set_manufacturer_id(original, "CID")
    validate_export(original.raw, delegated.raw)
    assert model_selector(delegated.raw) == f"CID{original.base.model_code:04X}-{company}"


@pytest.mark.parametrize("nested", [False, True], ids=["cta", "embedded"])
def test_cid_model_selector_uses_the_cta_company_and_base_product(lg_g4, nested):
    from edid_wizard.modifier.base import set_manufacturer_id

    original = _edid(lg_g4, "41 01 e4 21 56 34 12", nested=nested)
    delegated = set_manufacturer_id(original, "CIDB24A", cru_device_id=True)
    assert model_selector(delegated.raw) == "CIDB24A-12-34-56"


@pytest.mark.parametrize("nested", [False, True], ids=["cta", "embedded"])
def test_cid_model_selector_rejects_a_conflicting_second_pidb(lg_g4, nested):
    from edid_wizard.modifier.base import set_manufacturer_id

    source = _edid(lg_g4, "41 01 e4 21 56 34 12 e4 21 33 22 11", nested=nested)
    delegated = set_manufacturer_id(source, "CID")
    assert delegated.product_information.identifier == "12-34-56"
    with pytest.raises(ValueError, match="CID"):
        model_selector(delegated.raw)


def test_cid_model_selector_rejects_conflicting_identities_in_one_displayid_section(lg_g4):
    from edid_wizard.modifier.base import set_manufacturer_id

    source = set_manufacturer_id(_edid(lg_g4, "41 01", nested=True), "CIDB24A", cru_device_id=True)
    product = bytes.fromhex("4a b2 01 00 00 00 01 1a 00")
    first = encode_displayid(0x20, 0, bytes.fromhex("12 34 56") + product)
    second = encode_displayid(0x20, 0, bytes.fromhex("11 22 33") + product)
    base, section = source.base.raw, source.raw[128:]
    assert model_selector(base + pack_displayid(section, [first])) == "CIDB24A-12-34-56"
    with pytest.raises(ValueError, match="CID"):
        model_selector(base + pack_displayid(section, [first, second]))


def test_cid_model_selector_requires_agreement_between_displayid_and_cta(lg_g4):
    from edid_wizard.modifier.base import set_manufacturer_id
    from edid_wizard.modifier.displayid import set_displayid_product_identity
    from edid_wizard.validation import validate_candidate, validate_export

    def identified(pidb):
        source = _edid(lg_g4, "41 01 " + pidb, nested=True)
        delegated = set_manufacturer_id(source, "CIDB24A", cru_device_id=True)
        return set_displayid_product_identity(
            delegated.with_extension(1), create=True, manufacturer="12-34-56", product_code=1,
        ).raw

    displayid = identified("")
    agreed = identified("e4 21 56 34 12")
    conflict = identified("e4 21 12 34 56")
    assert model_selector(displayid) == model_selector(agreed) == "CIDB24A-12-34-56"
    validate_export(displayid, agreed)
    with pytest.raises(ValueError, match="CID"):
        model_selector(conflict)
    for check in validate_export, validate_candidate:
        with pytest.raises(ValueError, match="CID"):
            check(agreed, conflict)


def test_cid_with_truncated_pidb_needs_the_displayid_identity(lg_g4):
    from edid_wizard.modifier.base import set_manufacturer_id
    from edid_wizard.modifier.displayid import set_displayid_product_identity
    from edid_wizard.validation import validate_candidate, validate_export

    source = _edid(lg_g4, "41 01 e3 21 56 34", nested=True)
    missing = set_manufacturer_id(source, "CID")
    identified = set_displayid_product_identity(
        missing.with_extension(1), create=True, manufacturer="12-34-56", product_code=1,
    )
    validate_export(source.raw, identified.raw)
    assert model_selector(identified.raw) == f"CID{source.base.model_code:04X}-12-34-56"
    for check in validate_export, validate_candidate:
        with pytest.raises(ValueError, match="CID requires"):
            check(identified.raw, missing.raw)


def test_cid_requires_an_extended_manufacturer_id(lg_g4):
    from edid_wizard.modifier.base import set_manufacturer_id
    from edid_wizard.validation import validate_candidate, validate_export

    good = set_manufacturer_id(_edid(lg_g4, "41 01 e4 21 56 34 12"), "CID")
    missing = set_manufacturer_id(_edid(lg_g4, "41 01"), "CID")
    assert good.base.raw[8:10].hex() == "0d24"
    validate_export(missing.raw, good.raw)
    with pytest.raises(ValueError, match="CID"):
        model_selector(missing.raw)
    for check in validate_export, validate_candidate:
        with pytest.raises(ValueError, match="CID requires"):
            check(good.raw, missing.raw)
