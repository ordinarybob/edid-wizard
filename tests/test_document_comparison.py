"""Wire-level inspection and comparison, including fields hidden by earlier summaries."""

import json

import pytest

from edid_wizard.diff import compare_documents, diff_edid_fields_text
from edid_wizard.format import (
    format_all_fields,
    format_audio_block,
    format_base_features,
    format_displayid,
    format_hdr,
    format_hf_vsdb,
    format_video_modes,
    format_warnings,
)
from edid_wizard.layout import checksum_block, encode_cta, encode_displayid, pack_cta
from edid_wizard.modifier import (
    set_base_features,
    set_detailed_timing,
    set_displayid_timing,
    set_hdr_static,
    set_max_frl_rate,
    set_monitor_name,
    set_serial_number,
)
from edid_wizard.modifier.hdmi import set_allm
from edid_wizard.parser import parse_edid


def _document(lg, *extensions):
    base = bytearray(lg.base.raw)
    base[126] = len(extensions)
    return parse_edid(checksum_block(base) + b"".join(extensions))


def _cta(*records):
    return pack_cta(checksum_block(bytes([2, 3, 4]).ljust(128, b"\0")), records)


def _did(*records):
    data = b"".join(records)
    payload = bytes([0x12, len(data), 0, 0]) + data
    return checksum_block((bytes([0x70]) + payload + bytes([-sum(payload) & 255])).ljust(128, b"\0"))


def _compare(old, new):
    report = compare_documents(old, new)
    assert report["total_field_changes"] == len(report["field_diffs"]) > 0
    assert report["total_byte_changes"] > 0
    assert json.loads(json.dumps(report, allow_nan=False)) == report
    assert not any(
        isinstance(row[side], (dict, list)) for row in report["field_diffs"] for side in ("original", "modified")
    )
    assert not any(row["field"].endswith(".raw") for row in report["field_diffs"])
    assert diff_edid_fields_text(old, new)
    return report


def test_identical_documents_have_no_changes(lg_g4):
    assert compare_documents(lg_g4, parse_edid(lg_g4.raw)) == {
        "field_diffs": [],
        "byte_changes": [],
        "total_field_changes": 0,
        "total_byte_changes": 0,
    }


def test_monitor_name_delimiters_survive_native_comparison(lg_g4):
    old = set_monitor_name(lg_g4, "A -> B")
    new = set_monitor_name(lg_g4, "C: D -> E")
    [change] = _compare(old, new)["field_diffs"]
    assert change["field"].endswith(".monitor_name")
    assert change["original"] == "A -> B" and change["modified"] == "C: D -> E"


def test_gamma_metadata_and_identity_are_independently_visible(lg_g4):
    modified = set_base_features(lg_g4, gamma=2.21)
    modified = set_hdr_static(modified, metadata_type1=False)
    modified = set_serial_number(modified, 1234)
    fields = dict(format_all_fields(modified))
    assert fields["Gamma"] == "2.21" and fields["HDR Static Metadata Type 1"] == "False"
    assert fields["Serial Number"] == "1234"
    report = _compare(lg_g4, modified)
    assert [row["modified"] for row in report["field_diffs"]] == [1234, 2.21, False]
    lines = diff_edid_fields_text(lg_g4, modified)
    assert any("Gamma: 2.2 -> 2.21" in line for line in lines)
    assert any("Metadata Type 1: True -> False" in line for line in lines)


def test_hdr_change_exact_byte_locations(lg_g4):
    result = _compare(lg_g4, set_hdr_static(lg_g4, metadata_type1=False))
    assert [row["offset"] for row in result["byte_changes"]] == ["0x0160", "0x017F"]
    assert result["field_diffs"] == [
        {
            "field": "extensions[2].cta.records[7].hdr_static.static_metadata_type1",
            "original": True,
            "modified": False,
        }
    ]


def test_displayid_porch_change_exact_byte_locations(lg_g4):
    changed = set_displayid_timing(lg_g4, 0, h_front_porch=49)
    result = _compare(lg_g4, changed)
    assert result["total_byte_changes"] == 2
    assert [row["offset"] for row in result["byte_changes"]] == ["0x0190", "0x01FE"]
    assert result["field_diffs"] == [
        {
            "field": "extensions[3].displayid.records[0].timings[0].h_front_porch",
            "original": 48,
            "modified": 49,
        }
    ]
    assert "DID Timing 1 Horizontal Front Porch (px): 48 -> 49" in diff_edid_fields_text(lg_g4, changed)


def test_base_descriptor_porch_edit_is_not_just_a_checksum(lg_g4):
    previous = lg_g4.base.detailed_timings[0].h_front_porch
    modified = set_detailed_timing(lg_g4, 0, h_front_porch=previous + 1)
    [field] = _compare(lg_g4, modified)["field_diffs"]
    assert field["field"] == "base.descriptors[0].h_front_porch"
    assert field["modified"] == previous + 1
    assert any("Front Porch" in line for line in diff_edid_fields_text(lg_g4, modified))


def test_luminance_uses_physical_units_and_preserves_encoded_values(lg_g4):
    source = _document(lg_g4, _cta(encode_cta(7, bytes.fromhex("06 04 01 80 60 80"))))
    data = format_hdr(source)
    assert data["Max Luminance (cd/m²)"] == "800" and data["Max Luminance Code"] == "128"
    assert data["Max Frame Avg Luminance (cd/m²)"] == "400"
    assert float(data["Min Luminance (cd/m²)"]) == pytest.approx(8 * (128 / 255) ** 2)
    clear = set_hdr_static(source, luminance_codes=[0, 0, 0])
    assert format_hdr(clear)["Max Luminance (cd/m²)"] == "unspecified"
    assert any(row["field"].endswith(".max_luminance_code") for row in _compare(source, clear)["field_diffs"])


def test_hf_codes_are_labelled_separately_from_physical_limits(lg_g4):
    data = format_hf_vsdb(lg_g4)
    assert data["Max FRL Rate"] == "5" and data["Max FRL (Gbit/s)"] == "40"
    assert data["DSC Slice Selector"] == "3" and data["DSC Max Slices"] == "4"
    assert data["DSC Chunk Code"] == "5" and data["DSC Max Chunk (KiB)"] == "6"
    assert data["DSC Max Chunk (bytes)"] == "6144"
    report = _compare(lg_g4, set_max_frl_rate(lg_g4, 3))
    assert report["field_diffs"] == [
        {
            "field": "extensions[2].cta.records[4].hf_vsdb.max_frl_rate",
            "original": 5,
            "modified": 3,
        }
    ]


def test_aspect_and_model_year_represent_the_declared_alternatives(lg_g4):
    base = bytearray(lg_g4.base.raw)
    base[126] = 0
    base[19] = 4
    base[16] = 255
    base[21:23] = bytes([79, 0])
    result = format_base_features(parse_edid(checksum_block(base)))
    assert result["Screen Aspect Ratio"] == "1.78:1" and "Screen Size" not in result
    assert result["Model Year"] == str(1990 + base[17]) and "Manufacture Date" not in result
    base[16] = 0
    base[21:23] = bytes([0, 79])
    portrait = format_base_features(parse_edid(checksum_block(base)))
    assert float(portrait["Screen Aspect Ratio"].split(":")[0]) == pytest.approx(1 / 1.78)
    assert "week unspecified" in portrait["Manufacture Date"]
    base[21:23] = bytes(2)
    assert format_base_features(parse_edid(checksum_block(base)))["Screen Size"] == "unspecified"


def test_displayid_declared_depth_and_aspect_are_independent(lg_g4):
    params = bytes.fromhex("70 17 2f 0d 80 07 38 04 00 78 4e 97")
    source = _document(lg_g4, _did(encode_displayid(1, 0, params)))
    result = format_displayid(source)
    assert result["DID Image Size"] == "600.0 x 337.5 mm"
    assert result["DID Declared Aspect Ratio"] == "1.78:1"
    assert result["DID Color Depth"] == "10 bit"
    assert result["DID Native Color Depth"] == "8 bit"
    assert result["DID Gamma"] == "2.2"


def test_unsupported_audio_shows_exact_bytes_without_assuming_a_codec(lg_g4):
    def audio(wire):
        return _document(lg_g4, _cta(encode_cta(1, bytes.fromhex(wire + " 79 04 38"))))

    old, new = audio("87 84 aa"), audio("fb 84 fd")
    assert format_audio_block(old)["Audio 1"] == "Other (format 0), hex 87 84 aa"
    assert format_audio_block(new)["Audio 1"] == "Other (extension 31), hex fb 84 fd"
    assert "DRA (extension 7), 2ch, 48 kHz" in format_audio_block(new)["Audio 2"]
    assert compare_documents(old, new)["field_diffs"] == [{
        "field": "extensions[1].cta.records[0].audio_data_block[0].payload",
        "original": "8784aa", "modified": "fb84fd",
    }]


def test_duplicate_vics_and_audio_profiles_survive_presentation(lg_g4):
    source = _document(lg_g4, _cta(encode_cta(2, bytes([0x90, 16])), encode_cta(1, bytes.fromhex("79 04 21 71 04 01"))))
    modes = format_video_modes(source)
    assert len(modes) == 2
    assert "native" in modes["VIC 16 (SVD 1)"] and "native" not in modes["VIC 16 (SVD 2)"]
    line = format_audio_block(source)["Audio 1"]
    assert "extension 4" in line and "flags 0x01" in line and "48 kHz" in line
    assert "profile 1" in format_audio_block(source)["Audio 2"]


def test_repeated_records_in_a_later_extension_select_a_single_field(lg_g4):
    forum = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 60 03"))
    original = _document(lg_g4, _cta(forum), _cta(forum, forum))
    modified = set_allm(original.with_extension(2), False, record_index=1)
    report = _compare(original, modified)
    assert report["field_diffs"] == [
        {
            "field": "extensions[2].cta.records[1].hf_vsdb.allm",
            "original": True,
            "modified": False,
        }
    ]
    assert any("Extension 2" in line and "Record 1" in line for line in diff_edid_fields_text(original, modified))
    assert compare_documents(original, original.with_extension(2))["field_diffs"] == []


def test_appended_empty_extension_counts_actual_offsets_only(lg_g4):
    old = _document(lg_g4)
    new = _document(lg_g4, _cta())
    for before, after in ((old, new), (new, old)):
        report = _compare(before, after)
        assert report["byte_changes"][0]["offset"] == "length_mismatch"
        assert report["total_byte_changes"] == 130 and len(report["byte_changes"]) == 131


def test_unknown_and_rejected_physical_sections_stay_visible(lg_g4):
    bad = checksum_block(bytes([2, 3, 1]).ljust(128, b"\0"))
    unknown = bytearray(bytes([0xEF, 2, 3]).ljust(128, b"\0"))
    old = _document(lg_g4, bad, _cta(), checksum_block(unknown))
    unknown[54] = 0xCA
    changed = _document(lg_g4, bad, _cta(), checksum_block(unknown))
    fields = dict(format_all_fields(changed))
    assert "Extension 1 Error" in fields and "Extension 3 Payload" in fields
    assert "Extension 2 · CTA Revision" in fields
    assert format_warnings(changed)
    report = _compare(old, changed)
    assert any(row["field"] == "extensions[3].bytes[54]" for row in report["field_diffs"])


def test_vtb_descriptor_and_opaque_record_are_both_accounted_for(lg_g4):
    row = lg_g4.base.raw[54:72]
    vtb = checksum_block((bytes([16, 1, 1, 0, 0]) + row).ljust(128, b"\0"))
    old = _document(lg_g4, vtb, _cta(encode_cta(3, bytes.fromhex("12 34 56 78"))))
    modified = bytearray(vtb)
    modified[13] += 1
    changed = _document(lg_g4, checksum_block(modified), _cta(encode_cta(3, bytes.fromhex("12 34 56 79"))))
    report = _compare(old, changed)
    assert "VTB DTD 1" in dict(format_all_fields(changed))
    assert any(row["field"] == "extensions[1].vtb.detailed_timings[0].h_front_porch" for row in report["field_diffs"])
    assert any(row["field"] == "extensions[2].cta.records[0].payload" for row in report["field_diffs"])
