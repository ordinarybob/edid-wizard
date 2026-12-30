"""Wire-level inspection and comparison, including fields hidden by earlier summaries."""

import json

import pytest

from edid_wizard import cli
from edid_wizard.diff import compare_documents, diff_edid_fields_text
from edid_wizard.editor import editor_catalog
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
from tests.test_cru_interchange_parity import _cta as _cta_block
from tests.test_cru_interchange_parity import _edid
from tests.test_displayid_controls import _AS, _IF1, _IF2, _RANGE1, _RANGE2
from tests.test_displayid_records import _section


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


def test_cta_timing_options_keep_one_entry_per_video_code(lg_g4):
    vics = [8, 12, 23, 27, 29, 36, 16]
    source = _document(lg_g4, _cta(encode_cta(2, bytes(vics))))
    modes = format_video_modes(source)
    catalog = editor_catalog()["cta_modes"]
    assert len(modes) == len(vics)
    assert catalog["16"]["transmission"] == ""
    for vic in vics[:-1]:
        note = catalog[str(vic)]["transmission"]
        assert note and note in modes[f"VIC {vic}"]
    assert "262 lines at 60.054 Hz, 263 lines at 59.826 Hz" in modes["VIC 8"]
    assert "Each pixel sent twice" in modes["VIC 8"]
    assert "312 lines at 50.080 Hz, 313 lines at 49.920 Hz, 314 lines at 49.761 Hz" in modes["VIC 23"]
    assert "54 MHz" in modes["VIC 12"]
    assert "AVI must specify a pixel repetition code (0–9)" in modes["VIC 27"]
    assert "AVI must specify a pixel repetition code (0, 1)" in modes["VIC 29"]
    assert "AVI must specify a pixel repetition code (0, 1, 3)" in modes["VIC 36"]


def test_cta_transmission_notes_distinguish_source_and_display_requirements():
    notes = {int(vic): mode["transmission"] for vic, mode in editor_catalog()["cta_modes"].items()}
    # CTA-861-I §4, Table 1 note q and §6.4.1 Table 16 have different scopes.
    assert {v for v, note in notes.items() if "all listed line counts at 4:3" in note} == {8, 12, 23, 27}
    assert {v for v, note in notes.items() if "all listed line counts at 16:9" in note} == {9, 13, 24, 28}
    required = {10, 11, 12, 13, 14, 15, 25, 26, 27, 28}
    sink = "support AVI InfoFrames and every listed repetition code"
    assert {v for v, note in notes.items() if sink in note} == required
    assert {v for v, note in notes.items() if "AVI must specify" in note} == required | {29, 30, 35, 36, 37, 38}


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


def _vendor_edit(mixed):
    original = _edid(_section(bytes.fromhex("7e 00 04 00 11 22 01")))
    wire = bytes.fromhex("7e 00 04 00 11 22 02")
    base = bytearray(original[:128])
    plan = []
    if mixed:
        base[23] = 130
        plan.append({"type": "set_base_features", "params": {"gamma": 2.3}})
    params = {"index": 1, "action": "replace", "position": 0, "wire": wire.hex()}
    plan.append({"type": "edit_record", "params": params})
    return original, checksum_block(base) + _section(wire), plan


@pytest.mark.parametrize("mixed", [False, True], ids=["vendor-only", "gamma-and-vendor"])
def test_cli_diff_and_modify_preview_show_displayid_vendor_edit(tmp_path, capsys, mixed):
    original, changed, plan = _vendor_edit(mixed)
    source, candidate = tmp_path / "original.bin", tmp_path / "changed.bin"
    edits, target = tmp_path / "plan.json", tmp_path / "draft.bin"
    source.write_bytes(original)
    candidate.write_bytes(changed)
    edits.write_text(json.dumps(plan), encoding="utf-8")
    expected = [
        "Gamma: 2.2 -> 2.3",
        "Extension 1 · DID Record 0 (0x7E) · payload bytes [3]: 01 -> 02",
    ] if mixed else ["extensions[1].displayid.records[0].payload: 00112201 -> 00112202"]
    command = ["diff", str(source), str(candidate)]
    assert cli.main(command) == 0
    assert capsys.readouterr().out.splitlines() == expected
    assert cli.main([*command, "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["identical"]
    # Base gamma and checksum, then vendor data and the embedded DisplayID checksum.
    offsets = [23, 127, 139, 140] if mixed else [139, 140]
    assert report["total_byte_changes"] == len(offsets)
    assert report["byte_changes"] == [
        {"offset": f"0x{i:04X}", "original": f"0x{original[i]:02X}", "modified": f"0x{changed[i]:02X}"}
        for i in offsets
    ]
    assert cli.main(["modify", str(source), "--plan", str(edits), "-o", str(target), "--draft", "--dry-run"]) == 0
    preview = capsys.readouterr().out.splitlines()
    assert [line for line in preview if line.startswith("  ")] == [
        "  " + line.replace(" -> ", " → ") for line in expected
    ]
    assert source.read_bytes() == original and not target.exists()


def _transfer_record(flags, sample, control=0x80):
    return encode_displayid(0x0E, flags, bytes([control, 4, 0, sample, 0x80]))


def test_displayid_transfer_diff_keeps_single_path_and_unchanged_first_record():
    def document(*records):
        return parse_edid(_edid(_section(*records, version=0x12)))

    first = _transfer_record(0, 0x40)
    old = document(first)
    changed = document(_transfer_record(0, 0x41))
    assert _compare(old, changed)["field_diffs"] == [
        {"field": "extensions[1].displayid.eotf.curves[0]", "original": "004080", "modified": "004180"},
    ]
    assert "DID Transfer Curves" in format_displayid(old)
    line, = diff_edid_fields_text(old, changed)
    assert line.startswith("DID Transfer Curves: ")
    for flags, suffix in ((0x11, "eotf.curves[0]"), (0x02, "payload")):
        added = document(first, _transfer_record(flags, 0x30))
        for source, target in ((old, added), (added, old)):
            fields = [row["field"] for row in _compare(source, target)["field_diffs"]]
            assert f"extensions[1].displayid.records[1].{suffix}" in fields
            assert not any(".records[0]." in field or ".displayid.eotf" in field for field in fields)
            lines = diff_edid_fields_text(source, target)
            curve, = [line for line in lines if "DID Transfer Curves" in line]
            assert curve.startswith("DID Transfer Curves · Record 1: ")


def test_displayid_transfer_diff_reports_decoded_and_opaque_records_once():
    def document(delta):
        return parse_edid(_edid(_section(
            _transfer_record(0, 0x40 + delta),
            _transfer_record(2, 0x20 + delta),  # Unsupported revision.
            _transfer_record(0x11, 0x30 + delta),
            _transfer_record(0x21, 0x40, 0 if delta else 0x80),  # Same samples, white selector removed.
            version=0x12,
        )))

    old, new = document(0), document(1)
    changes = _compare(old, new)["field_diffs"]
    assert len(changes) == 4
    assert {row["field"]: (row["original"], row["modified"]) for row in changes} == {
        "extensions[1].displayid.records[0].eotf.curves[0]": ("004080", "004180"),
        "extensions[1].displayid.records[1].payload": ("8004002080", "8004002180"),
        "extensions[1].displayid.records[2].eotf.curves[0]": ("003080", "003180"),
        "extensions[1].displayid.records[3].eotf.control": (0x80, 0),
    }
    lines = diff_edid_fields_text(old, new)
    assert len(lines) == 4
    for i in range(4):
        assert any(f"DID Transfer Curves · Record {i}" in line for line in lines)


@pytest.mark.parametrize("tag,flags,payload", [
    (0x09, 1, _RANGE1), (0x0F, 1, _IF1), (0x25, 2, _RANGE2), (0x26, 1, _IF2), (0x2B, 1, _AS),
])
def test_displayid_opaque_metadata_beside_a_decoded_peer(tag, flags, payload):
    def document(product, raw):
        return parse_edid(_edid(_section(
            encode_displayid(tag, flags, raw), encode_displayid(tag, 0, payload),
            version=0x12 if tag < 0x20 else 0x20, product=product,
        )))

    # A named change in the same section disables the generic byte fallback.
    revised = bytes([payload[0] ^ 1]) + payload[1:]
    old, new = document(2, payload), document(3, revised)
    changes = _compare(old, new)["field_diffs"]
    assert changes == [
        {"field": "extensions[1].displayid.product_type", "original": 2, "modified": 3},
        {"field": "extensions[1].displayid.records[0].payload", "original": payload.hex(), "modified": revised.hex()},
    ]
    assert any(f"DID Record 0 (0x{tag:02X}) · payload bytes [0]" in line for line in diff_edid_fields_text(old, new))


def test_opaque_diff_skips_decoded_displayid_fields_and_unchanged_bytes():
    def document(brightness, rgb, vendor):
        return parse_edid(_edid(_section(
            bytes.fromhex(f"2e 00 06 00 {brightness} d0 5f dc 65"),
            bytes.fromhex(f"7e 00 05 3a 02 92 {rgb} 00"),
            bytes.fromhex("7e 00 04 ab cd ef 99"),
            bytes.fromhex(f"7e 00 06 00 11 22 {vendor}"),
        )))

    old = document("45", "00", "01 aa cc")
    new = document("46", "80", "02 aa e7")
    lines = diff_edid_fields_text(old, new)
    assert len(lines) == 3
    assert "Minimum SDR Luminance" in lines[0] and "DID DisplayPort" in lines[1]
    assert lines[2] == "Extension 1 · DID Record 3 (0x7E) · payload bytes [3, 5]: 01 CC -> 02 E7"


def test_api_mixed_edit_keeps_displayid_payload_and_physical_offsets():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client, delivery

    original, changed, plan = _vendor_edit(True)
    client = authenticated_client(create_app())
    response = client.post("/api/modify", json={"edid_hex": original.hex(), "modifications": plan})
    assert response.status_code == 200
    result = response.json
    assert result["edid_hex"] == changed.hex()
    assert result["document"]["extensions"][0]["records"][0]["wire"] == "7e000400112202"
    comparison = client.post("/api/diff", json={"original_hex": original.hex(), "modified_hex": changed.hex()})
    assert comparison.json == result["diff"]
    assert [row["offset"] for row in result["diff"]["byte_changes"]] == ["0x0017", "0x007F", "0x008B", "0x008C"]
    assert result["diff"]["field_diffs"] == [
        {"field": "base.features.gamma", "original": 2.2, "modified": 2.3},
        {"field": "extensions[1].displayid.records[0].payload", "original": "00112201", "modified": "00112202"},
    ]
    assert result["review"]["can_draft"] and not result["review"]["can_activate"]
    ticket = delivery(result, original.hex())
    assert client.post("/api/export", json={**ticket, "draft": True}).data == changed


def test_inspect_keeps_invalid_brightness_record_without_nonfinite_json(tmp_path, capsys):
    wire = bytes.fromhex("2e 00 06 00 7c d0 5f dc 65")
    path = tmp_path / "infinite-brightness.bin"
    path.write_bytes(_edid(_section(wire)))
    assert cli.main(["inspect", str(path), "--json"]) == 0
    document = json.loads(capsys.readouterr().out)
    json.dumps(document, allow_nan=False)
    section, = document["extensions"]
    assert section["records"][0]["wire"] == wire.hex()
    assert section["decoded"]["brightness_ranges"] == []
    assert any("Invalid brightness luminance at payload byte 0" in note for note in document["warnings"])


def test_conflicting_hdmi_records_do_not_present_an_inferred_limit():
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    original = _edid(_cta_block("65 03 0c 00 10 00"))
    added = {"type": "edit_record", "params": {"index": 1, "action": "add", "wire": "65030c002000"}}
    client = authenticated_client(create_app())
    response = client.post("/api/modify", json={"edid_hex": original.hex(), "modifications": [added]})
    assert response.status_code == 200
    document, review = response.json["document"], response.json["review"]
    assert document["limits"] is None and any(
        "Conflicting HDMI capability blocks" in w for w in document["warnings"]
    )
    assert not review["valid_export"] and not review["can_activate"]
    assert any("Conflicting HDMI capability blocks" in e for e in review["errors"])
