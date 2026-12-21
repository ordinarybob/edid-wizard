"""The operation contract is independent of web forms and CLI option order."""

import json
from argparse import Namespace

import pytest

from edid_wizard.editor import (
    edit_document,
    editor_catalog,
    inspect_document,
    parse_operations,
    preview_timing,
    review_document,
)
from edid_wizard.layout import checksum_block, encode_cta
from edid_wizard.modifier.dispatch import apply_modifications_from_args
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from tests.test_signal_limits_checks import cta, displayid, edid


def op(name, **params):
    return {"type": name, "params": params}


def test_consistent_views(lg_g4):
    catalog = json.loads(json.dumps(editor_catalog(), allow_nan=False))
    assert (len(catalog["cta_modes"]), len(catalog["dmt_modes"])) == (154, 88)
    assert {"exact", "automatic-pc", "manual", "manual-vtotal", "cvt-rb2"} <= set(catalog["timing_methods"])
    assert catalog["operations"]["set_cta_header"]["params"]["ycbcr444"]["type"] == "bool"
    assert catalog["operations"]["set_displayid_timing"]["params"]["index"]["required"]
    d = json.loads(json.dumps(inspect_document(lg_g4), allow_nan=False))
    assert d["size"] == 512
    assert d["free_descriptors"] == 0
    assert [(e["index"], e["tag"], e["free"]) for e in d["extensions"]] == [
        (1, 240, None), (2, 2, 1), (3, 112, 58),
    ]
    assert d["extensions"][1]["header"]["basic_audio"]
    assert d["extensions"][1]["records"][0]["name"] == "TV resolutions"
    assert len(d["modes"]) == 48 and not d["unresolved"]
    assert d["limits"]["dsc_slices"] == 4
    assert edit_document(lg_g4.raw, []).raw == lg_g4.raw


def test_current_manufacturer_quirks_remain_visible(lg_g4_raw):
    review = review_document(lg_g4_raw, lg_g4_raw)
    assert review["valid_export"] and review["can_activate"] and not review["changed"]
    # The decoder notices describe what the display already supplied.
    notices = [w for w in review["existing_warnings"] if "DisplayID 1.x" in w]
    assert len(notices) == 2 and all("edid-decode" in w for w in notices)
    assert any("product type 0" in w for w in notices)
    assert any("preferred timing" in w for w in notices)
    assert not review["errors"] and not review["activation_errors"]
    assert any("sRGB" in w for w in review["existing_warnings"])
    assert review["new_warnings"] == []
    fixed = edit_document(lg_g4_raw, [
        op("set_displayid_product_type", product_type=3), op("set_displayid_timing", index=0, preferred=True),
        op("set_base_features", srgb_default=True),
    ])
    after = review_document(lg_g4_raw, fixed.raw)
    assert not any("product type" in w or "preferred timing" in w or "sRGB" in w for w in after["warnings"])
    assert not any("omits its display parameters" in w for w in after["new_warnings"])
    assert after["valid_export"] and after["can_activate"]


@pytest.mark.parametrize("target", ["base", "cta", "displayid", "vtb"])
def test_program_full_frame(lg_g4_raw, target):
    program = op("program_timing", width=2560, height=1440, refresh_hz=100, target=target)
    operations = []
    if target == "base":
        program["params"]["replace_index"] = 0
    if target in ("cta", "vtb"):
        operations.append(op("add_extension", kind=target))
        program["extension"] = 3 if target == "cta" else 4
    operations.append(program)
    out = edit_document(lg_g4_raw, operations)
    assert edit_document(lg_g4_raw, parse_operations(json.dumps(operations))).raw == out.raw
    results = [m for m in inventory(out).modes if m.signal.width == 2560 and abs(m.signal.hz - 100) < 0.01]
    assert len(results) == 1
    assert results[0].block == {"base": 0, "cta": 3, "vtb": 4, "displayid": 3}[target]
    review = review_document(lg_g4_raw, out.raw)
    assert review["valid_export"] and review["can_activate"], review


def test_interlace_inventory_uses_field_rate(lg_g4_raw):
    d = edit_document(lg_g4_raw, [
        op("program_timing", width=1920, height=1080, target="base", method="automatic-hdtv",
           refresh_hz=60, interlaced=True, replace_index=0),
    ])
    t = d.base.detailed_timings[0]
    assert (t.v_active, t.frame_v_active, t.frame_v_total) == (540, 1080, 1125)
    assert t.refresh_rate == pytest.approx(60)
    assert t.frame_rate == pytest.approx(30)
    projected = inspect_document(d)["base"]["detailed_timings"][0]
    assert projected["refresh_rate"] == pytest.approx(60) and projected["frame_v_active"] == 1080


@pytest.mark.parametrize("width,line_rate,reason", [
    (3, 60, "below the character-cell width"),
    (1920, 10, "non-positive horizontal blanking"),
])
def test_gtf_line_rate_errors_match_preview(width, line_rate, reason):
    source = edid()
    step = op("program_timing", method="gtf", width=width, height=1080, h_rate_khz=line_rate, replace_index=0)
    with pytest.raises(ValueError, match=reason):
        preview_timing(source, step)
    with pytest.raises(ValueError, match=reason):
        edit_document(source, [step])


def test_hdr_average_cannot_replace_the_peak_for_a_minimum():
    source = edid(cta("e3 06 04 01"))
    average = op("set_hdr_static", max_frame_avg_luminance_cd_m2=400)
    minimum = op("set_hdr_static", min_luminance_cd_m2=0.32)
    with pytest.raises(ValueError, match="Operation 2: min_luminance_cd_m2 requires max_luminance_cd_m2"):
        edit_document(source, [average, minimum])
    peak = op("set_hdr_static", max_luminance_cd_m2=800)
    result = edit_document(source, [average, peak, minimum])
    assert result.cta.records[0].payload == bytes.fromhex("06 04 01 80 60 33")


def test_cru_tile_behavior_and_bezel_flag():
    source = edid(displayid("28 00 16 00 10 00 00 7f 07 37 04 00 00 00 00 00 01 23 45 34 12 01 00 00 00"))
    name = "set_displayid_tiled_topology"
    with pytest.raises(ValueError, match="partial_tile_behavior=2 out of range"):
        edit_document(source, [op(name, cru_layout=True, partial_tile_behavior=2)])
    result = edit_document(source, [op(name, cru_layout=True, partial_tile_behavior=1, pixel_multiplier=2)])
    assert result.displayid.data_blocks[0].payload[0] == 0x48
    assert result.displayid.tiled_topology.pixel_multiplier == 2


def test_legacy_interface_cannot_take_displayid_2_color_flags():
    legacy = "0f 00 0a a4 14 06 0a 03 00 00 00 00 00"
    source = edid(displayid(legacy))
    with pytest.raises(ValueError, match="record 0 is not tag 0x26"):
        edit_document(source, [op("set_displayid_interface", record_index=0, color_eotf_flags=1)])
    result = edit_document(source, [op("set_displayid_interface", create=True, color_eotf_flags=1)])
    interface, = result.displayid.interfaces
    assert (interface.record_index, interface.color_eotf_flags) == (1, 1)
    assert result.displayid.raw[5:18] == bytes.fromhex(legacy)


def test_reserved_type_viii_family_is_preserved_but_never_selected_as_cta():
    source = edid(displayid("23 c0 01 10"))
    with pytest.raises(ValueError, match="No such DisplayID code list"):
        edit_document(source, [op("set_displayid_codes", family="cta", codes=[4])])
    result = edit_document(source, [op("set_displayid_codes", family="cta", codes=[4], create=True)])
    codes, = result.displayid.code_lists
    assert (codes.record_index, codes.family, codes.codes) == (1, "cta", [4])
    assert result.displayid.raw[5:9] == bytes.fromhex("23 c0 01 10")
    assert any("Unsupported DisplayID Type VIII" in w for w in result.displayid.parse_warnings)


def test_full_dtd_remove_then_add(lg_g4):
    args = Namespace(remove_dtd=1, add_resolution="1920x1080@60", target="base")
    result = apply_modifications_from_args(lg_g4, args)
    assert len(result.base.detailed_timings) == len(lg_g4.base.detailed_timings)
    assert result.base.detailed_timings[-1].h_active == 1920
    assert result.base.detailed_timings[0] == lg_g4.base.detailed_timings[0]


def test_operation_selection_cannot_redirect(lg_g4_raw):
    d = edit_document(lg_g4_raw, [op("add_extension", kind="cta")])
    assert d.extension(3).tag == 2 and d.extension(4).tag == 0x70
    program = op("program_timing", width=1920, height=1080, refresh_hz=60, target="cta")
    with pytest.raises(ValueError, match="Choose a physical"):
        edit_document(d.raw, [program])
    with pytest.raises(ValueError, match="readable"):
        edit_document(d.raw, [dict(program, extension=4)])
    second = edit_document(d.raw, [dict(program, extension=3)])
    assert d.raw[:384] == second.raw[:384] and d.raw[512:] == second.raw[512:]
    assert d.extension(3).raw != second.extension(3).raw
    with pytest.raises(ValueError, match="only once"):
        edit_document(d.raw, [dict(program, extension=3, params=dict(program["params"], extension_index=2))])


def test_cta_copy_destination_is_independent_of_the_previous_step():
    source = edid(cta())
    add = op("add_extension", kind="cta")
    pair = edit_document(source, [add]).raw
    copy = op("move_detailed_timing", index=0, destination=0, copy=True, destination_target="cta")
    for before, steps in ((source, [add, copy]), (pair, [copy])):
        with pytest.raises(ValueError, match="Choose destination_extension_index"):
            edit_document(before, steps)

    for index in (1, 2):
        selected = op("move_detailed_timing", **copy["params"], destination_extension_index=index)
        grouped = edit_document(source, [add, selected])
        assert grouped.raw == edit_document(pair, [selected]).raw
        assert grouped.extension(index).raw[4:22] == source[54:72]
        assert grouped.extension(3 - index).raw == cta()
        repeat = dict(op("move_detailed_timing", target="cta", index=0, destination=1, copy=True), extension=index)
        assert edit_document(grouped.raw, [repeat]).extension(index).raw[4:40] == source[54:72] * 2

    # A unique destination needs no extra selector.
    single = edit_document(source, [copy])
    assert single.extension(1).raw[4:22] == source[54:72]


def test_nested_selection_cannot_hide_a_physical_cta_block():
    source = edid(cta(), displayid("81 00 02 41 10"))
    nested = dict(op("set_video_mode", index=0, native=True), extension=2, collection=0)
    changed = edit_document(source, [nested]).raw
    insert = op("insert_cta_block")
    for before, steps in ((source, [nested, insert]), (changed, [insert])):
        with pytest.raises(ValueError, match="already has a CTA"):
            edit_document(before, steps)

    # An unambiguous physical destination is still available after a nested edit.
    copy = op("move_detailed_timing", index=0, destination=0, copy=True, destination_target="cta")
    assert edit_document(source, [nested, copy]).raw == edit_document(changed, [copy]).raw


def test_standard_timing_offsets_are_block_relative_and_do_not_affect_equality():
    vtb = checksum_block(bytes.fromhex("10 01 00 01 01 1b 24 3f d1 c0").ljust(128, b"\0"))
    base = bytearray(edid(vtb)[:128])
    base[38:54] = bytes.fromhex("0101 01c0 00ff 8100 0000 0101 0101 0101")
    base[108:126] = b"\0\0\0\xfa\0" + bytes.fromhex("0101 8100 0101 0101 0101 0101") + b"\n"
    doc = parse_edid(checksum_block(base) + vtb)
    assert doc.base.standard_timings[1] == doc.base.additional_standard_timings[0]
    view = inspect_document(doc)
    assert [r["offset"] for r in view["base"]["standard_timings"]] == [40, 44]
    assert view["base"]["additional_standard_timings"][0]["offset"] == 115
    assert view["extensions"][0]["decoded"]["standard_timings"][0]["offset"] == 8


def test_standard_rows_and_raw_record(lg_g4_raw):
    program = [
        op("set_standard_timings", timings=[{"h_active": 1280, "aspect_ratio": "16:9", "refresh_rate": 60}]),
        op("add_extension", kind="cta"),
        op("edit_record", index=3, action="add", wire=encode_cta(2, b"\x10").hex()),
    ]
    result = edit_document(lg_g4_raw, program)
    assert result.base.standard_timings[0].v_active == 720
    assert result.extension(3).raw[4:6] == b"\x41\x10"
    assert result.raw[128:256] != lg_g4_raw[128:256]  # updated map
    assert result.raw[256:384] + result.raw[512:] == lg_g4_raw[256:512]


@pytest.mark.parametrize("bad", [
    op("set_model_code", model_code=2.1),
    op("set_model_code", model_code="2"),
    op("set_model_code", model_code=True),
    op("set_model_code", model_code=2, field=44),
    op("set_allm", enabled="false"),
    op("set_base_features", gamma=float("inf")),
    op("set_base_features", gamma=10**400),
    op("set_displayid_timing", index=False),
    op("set_speaker_allocation", fc=1),
    op("set_display_range_limits", formula_data="A"),
    op("set_standard_timings", timings=[{"h_active": 1280, "aspect_ratio": "16:9"}]),
    op("set_established_timings", timings="1024x768@60"),
    op("add_video_mode", vic=16, native="no"),
    op("program_timing", width=1.4, height=10, refresh_hz=60),
    op("set_manufacturer_id", manufacturer_id=123),
    {"type": "set_monitor_name", "params": None},
    {"type": ["set_allm"], "params": {"enabled": False}},
    {"type": "set_allm", "extension": True, "params": {"enabled": False}},
    {"type": "remove_extension", "params": {"index": 1}, "ignored": 1},
    {"type": "add_extension", "params": {"kind": "cta", "copy_from": 3}},
])
def test_no_silent_coercion_or_ignored_edits(lg_g4_raw, bad):
    with pytest.raises(ValueError, match="Operation 2"):
        edit_document(lg_g4_raw, [op("set_model_code", model_code=732), bad])


@pytest.mark.parametrize("spec", [
    "null", "{}", "[1,2]", '[{"type":"set_model_code","type":"set_serial_number"}]',
    '[{"params":{"foo":NaN}}]', '[{"params":{"foo":1e987}}]', "[" * 3100 + "]" * 3100,
])
def test_plan_structure(spec):
    with pytest.raises(ValueError):
        parse_operations(spec)


def test_malformed_extension_detected_before_edits(lg_g4_raw):
    damaged = bytearray(lg_g4_raw)
    damaged[-3] ^= 1
    source = bytes(damaged)
    d = inspect_document(parse_edid(source))
    assert d["extensions"][-1]["error"]
    assert not review_document(source, source)["valid_export"]
    with pytest.raises(ValueError, match="checksum"):
        edit_document(source, [op("set_base_features", gamma=2.1)])
    fixed = edit_document(source, [op("remove_extension", index=3)])
    assert len(fixed.raw) == 256  # a lone CTA no longer needs an extension block map
    assert fixed.raw[128:] == source[256:384]
    assert checksum_block(fixed.raw[-128:]) == fixed.raw[-128:]


def test_unsafe_design_is_inspectable_but_cannot_be_delivered(lg_g4_raw):
    d = edit_document(lg_g4_raw, [op("set_max_frl_rate", new_frl_rate=6)])
    assert d.raw != lg_g4_raw
    review = review_document(lg_g4_raw, d.raw)
    assert not review["can_activate"] and not review["valid_export"]
    assert any("FRL" in e for e in review["errors"])


def test_displayid_remove_then_add_in_the_same_physical_block(lg_g4):
    args = Namespace(remove_dtd=1, add_resolution="2560x1440@100", target="displayid", extension=3)
    result = apply_modifications_from_args(lg_g4, args)
    explicit = edit_document(lg_g4.raw, [
        dict(op("remove_displayid_timing", index=1), extension=3),
        dict(op("program_timing", width=2560, height=1440, refresh_hz=100, target="displayid"), extension=3),
    ])
    assert result.raw == explicit.raw
    assert lg_g4.raw[:384] == result.raw[:384]
    assert len(lg_g4.displayid.timings) == len(result.displayid.timings)
    with pytest.raises(ValueError, match="readable"):
        apply_modifications_from_args(lg_g4, Namespace(remove_dtd=1, target="displayid", extension=2))


def test_gamma_change_reconciles_the_default_color_space(lg_g4):
    standard = edit_document(lg_g4.raw, [op("set_base_features", srgb_default=True)])
    assert standard.raw[24] & 4
    gamma = edit_document(standard.raw, [op("set_base_features", gamma=2.1)])
    assert gamma.raw[23] == 110 and not gamma.raw[24] & 4
    assert standard.raw[25:35] == gamma.raw[25:35]
    with pytest.raises(ValueError, match="gamma 2.2"):
        edit_document(standard.raw, [op("set_base_features", srgb_default=True, gamma=2.1)])
    assert standard.raw == edit_document(standard.raw, [op("set_base_features", gamma=2.2)]).raw


def test_selective_transfer_is_a_typed_operation(lg_g4_raw):
    from edid_wizard.interchange import copy_resolutions

    source = edit_document(lg_g4_raw, [
        op("set_model_code", model_code=1),
        op("program_timing", width=2560, height=1440, refresh_hz=100, target="displayid"),
    ])
    result = edit_document(lg_g4_raw, [op("copy_resolutions", source=source.raw.hex())])
    assert result.raw == copy_resolutions(parse_edid(lg_g4_raw), source.raw).raw
    assert result.raw[8:16] == lg_g4_raw[8:16]
    assert result.displayid.timings == source.displayid.timings
    assert editor_catalog()["operations"]["copy_resolutions"]["params"]["source"]["required"]


def test_operation_error_reports_one_based_failure_without_committing(lg_g4_raw):
    from edid_wizard.editor import OperationError

    ops = [op("set_model_code", model_code=0), op("not_an_operation")]
    with pytest.raises(OperationError) as error:
        edit_document(lg_g4_raw, ops)
    assert error.value.index == 2
    assert error.value.reason.startswith("Unknown modification type")
    assert parse_edid(lg_g4_raw).base.model_code != 0
