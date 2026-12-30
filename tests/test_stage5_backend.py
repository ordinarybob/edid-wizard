"""Backend contract tests for Stage 5 (C1.16, C1.14, D2.29, X3.22)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from edid_wizard.layout import checksum_block, displayid_records, encode_displayid
from edid_wizard.modifier import (
    edit_list,
    set_displayid_brightness,
    set_displayid_interface,
    set_displayid_range,
    set_property_inclusion,
)
from edid_wizard.modifier._displayid_section import _Section
from edid_wizard.modifier.cta import _decode_max_lum
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.parser._common import BIT_DEPTHS, SAMPLE_RATES_KHZ, SRGB_CHROMATICITY
from edid_wizard.parser.cta import iter_vic_table
from edid_wizard.validation import DSC_SLICES, FRL_GBPS
from tests.test_cru_interchange_parity import _DUMMY, _NAME, _block, _edid
from tests.test_displayid_records import _did, _record, _section, _timing

_CVT_RANGE = bytes.fromhex("00 00 00 fd 0e 30 ff 01 91 11 04 11 1a 40 10 00 00 3c")
_CVT_LIMITS: tuple[int, int, int, int, float] = (48, 510, 256, 400, 168.5)


def _v2_range_record(min_clock_khz: int = 100000, max_clock_khz: int = 600000) -> bytes:
    payload = (
        (min_clock_khz - 1).to_bytes(3, "little")
        + (max_clock_khz - 1).to_bytes(3, "little")
        + bytes([48, 120, 0])
    )
    return encode_displayid(0x25, 0, payload)


def _did_raw(doc: EdidData) -> bytes:
    assert doc.displayid is not None
    return doc.displayid.raw


def _v2_interface_record(rgb_mask: int = 0x06) -> bytes:
    return encode_displayid(0x26, 0, bytes([rgb_mask]) + bytes(8))


# ---------------------------------------------------------------------------
# C1.16: _Section.select(..., row=None, create=True) appends when >= 2 match
# ---------------------------------------------------------------------------


def test_c116_displayid_range_create_appends_when_multiple_exist() -> None:
    first = _v2_range_record(100000, 400000)
    second = _v2_range_record(120000, 600000)
    doc = _did(first, second)

    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_range(doc, min_hz=50, create=False)

    appended = set_displayid_range(
        doc,
        min_clock_khz=50000,
        max_clock_khz=500000,
        min_hz=30,
        max_hz=144,
        create=True,
    )
    records = displayid_records(_did_raw(appended))
    assert len(records) == 3
    assert records[0].wire == first
    assert records[1].wire == second
    assert records[2].tag == 0x25
    assert records[2].payload[6:8] == bytes([30, 144])

    single = _did(first)
    updated = set_displayid_range(single, min_hz=60, create=True)
    single_records = displayid_records(_did_raw(updated))
    assert len(single_records) == 1
    assert single_records[0].payload[6] == 60


def test_c116_displayid_interface_create_appends_when_multiple_exist() -> None:
    first = _v2_interface_record(0x02)
    second = _v2_interface_record(0x06)
    doc = _did(first, second)

    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_interface(doc, rgb=[10], create=False)

    appended = set_displayid_interface(doc, rgb=[10, 12], create=True)
    records = displayid_records(_did_raw(appended))
    assert len(records) == 3
    assert records[0].wire == first
    assert records[1].wire == second
    assert records[2].tag == 0x26
    assert records[2].payload[0] == 0x0C

    single = _did(first)
    updated = set_displayid_interface(single, rgb=[8], create=True)
    single_records = displayid_records(_did_raw(updated))
    assert len(single_records) == 1
    assert single_records[0].payload[0] == 0x02


def test_c116_displayid_brightness_create_appends_when_multiple_exist() -> None:
    sdr = encode_displayid(0x2E, 0, bytes.fromhex("0080 d05f 0080"))
    doc = _did(sdr, sdr)

    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_brightness(doc, max_suggested_sdr_luminance=600, create=False)

    appended = set_displayid_brightness(doc, max_suggested_sdr_luminance=600, create=True)
    records = displayid_records(_did_raw(appended))
    assert len(records) == 3
    assert records[0].wire == sdr
    assert records[1].wire == sdr
    assert records[2].tag == 0x2E

    single = _did(sdr)
    updated = set_displayid_brightness(single, max_suggested_sdr_luminance=500, create=True)
    assert len(displayid_records(_did_raw(updated))) == 1


# ---------------------------------------------------------------------------
# C1.14: set_property_inclusion() ignores range_template when range excluded
# ---------------------------------------------------------------------------


def test_c114_property_inclusion_ignores_range_template_when_excluded() -> None:
    blank = parse_edid(_edid(descriptors=_DUMMY * 3))
    with_name = set_property_inclusion(blank, ["name"], name="Panel", range_template=b"bad")
    assert with_name.base.monitor_name == "Panel"
    assert with_name.base.display_range_limits is None

    # Unchecking an already-present CVT range descriptor with cru_inclusion=True matches the UI payload.
    raw_with_cvt = bytearray(_edid(descriptors=_NAME + _CVT_RANGE + _DUMMY))
    raw_with_cvt[24] |= 1
    doc_with_cvt = parse_edid(_block(bytes(raw_with_cvt[:127])))
    excluded = set_property_inclusion(
        doc_with_cvt,
        ["name"],
        limits=_CVT_LIMITS,
        range_template=_CVT_RANGE,
        cru_inclusion=True,
    )
    assert excluded.base.monitor_name == "Local panel"
    assert excluded.base.display_range_limits is None

    # Re-saving while CVT range stays excluded still accepts the saved template and fractional clock.
    kept_excluded = set_property_inclusion(
        excluded,
        ["name"],
        name="Panel Two",
        limits=_CVT_LIMITS,
        range_template=_CVT_RANGE,
        cru_inclusion=True,
    )
    assert kept_excluded.base.monitor_name == "Panel Two"
    assert kept_excluded.base.display_range_limits is None

    # When "range" IS included, invalid or conflicting templates remain rejected.
    with pytest.raises(ValueError, match="range template"):
        set_property_inclusion(blank, ["range"], limits=_CVT_LIMITS, range_template=b"bad")
    with pytest.raises(ValueError, match="range template"):
        set_property_inclusion(doc_with_cvt, ["range", "name"], limits=_CVT_LIMITS, range_template=_CVT_RANGE)
    with pytest.raises(ValueError, match="range template"):
        set_property_inclusion(blank, ["range"], range_template=_CVT_RANGE)

    # Invalid limits still fail even when "range" is excluded.
    with pytest.raises(ValueError):
        set_property_inclusion(blank, [], limits=(144, 24, 15, 170, 300.0))


# ---------------------------------------------------------------------------
# D2.29: DisplayID 1.3 -> 2.0 conversion and expected-value errors
# ---------------------------------------------------------------------------


def test_d229_to_displayid_2_conversion_and_expected_value_errors() -> None:
    ident = _record(0x00, b"ACM" + bytes.fromhex("3412 01000000 0a 18 00"))
    timing = _record(0x03, _timing(14850), 1)
    lossless_rng = _record(0x09, bytes.fromhex("000000 013a00 0000 0000 3078 0000 00"))
    lossless_iface = _record(0x0F, bytes.fromhex("00 00 07 0a 03 00 00 00 00 00"))
    raw = _edid(_section((ident + timing + lossless_rng + lossless_iface).ljust(121, b"\0"), version=0x12, product=3))
    base = bytearray(raw[:128])
    base[24] |= 4
    base[25:35] = SRGB_CHROMATICITY
    source = checksum_block(base) + raw[128:]
    rgbw = [code / 1024 for code in (655, 338, 307, 614, 154, 61, 320, 337)]

    with pytest.raises(ValueError, match=r"native_pixels=\[1920, 1080\]"):
        edit_list(parse_edid(source), "extension", "to-displayid-2", block=1, native_pixels=[1280, 720])

    with pytest.raises(ValueError, match="confirmed_native_rgbw="):
        edit_list(
            parse_edid(source),
            "extension",
            "to-displayid-2",
            block=1,
            native_pixels=[1920, 1080],
            confirmed_native_rgbw=[0.25] * 8,
        )

    with pytest.raises(ValueError, match="panel_features"):
        edit_list(
            parse_edid(source),
            "extension",
            "to-displayid-2",
            block=1,
            native_pixels=[1920, 1080],
            confirmed_native_rgbw=rgbw,
            panel_features=16,
        )

    converted = edit_list(
        parse_edid(source),
        "extension",
        "to-displayid-2",
        block=1,
        native_pixels=[1920, 1080],
        confirmed_native_rgbw=rgbw,
        panel_features=128,
    )
    tags = [r.tag for r in displayid_records(converted.extension(1).raw)]
    assert {0x20, 0x21, 0x22, 0x25, 0x26} <= set(tags)

    lossy_rng = _record(0x09, bytes.fromhex("000000 013a00 1e50 4000 3078 0a00 60"))
    lossy_raw = checksum_block(base) + _section((timing + lossy_rng).ljust(121, b"\0"), version=0x12, product=3)
    with pytest.raises(ValueError, match="static horizontal limits or flags"):
        edit_list(
            parse_edid(lossy_raw),
            "extension",
            "to-displayid-2",
            block=1,
            native_pixels=[1920, 1080],
            confirmed_native_rgbw=rgbw,
            panel_features=128,
        )


# ---------------------------------------------------------------------------
# X3.22: /api/hw-limits derived from modifier, parser, and validation constants
# ---------------------------------------------------------------------------


def _expected_vic_ranges() -> list[list[int]]:
    codes = [vic for vic, _ in iter_vic_table()]
    ranges: list[list[int]] = [[codes[0], codes[0]]]
    for code in codes[1:]:
        if code == ranges[-1][1] + 1:
            ranges[-1][1] = code
        else:
            ranges.append([code, code])
    return ranges


def test_x322_api_hw_limits_matches_canonical_constants() -> None:
    pytest.importorskip("flask")
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())
    resp = client.get("/api/hw-limits")
    assert resp.status_code == 200
    limits = resp.get_json()
    assert isinstance(limits, dict)

    assert limits["frl_rate"]["min"] == 0
    assert limits["frl_rate"]["max"] == len(FRL_GBPS) - 1
    assert limits["dsc_frl_rate"]["min"] == 0
    assert limits["dsc_frl_rate"]["max"] == len(FRL_GBPS) - 1
    assert limits["dsc_max_slices"]["max"] == len(DSC_SLICES) - 1

    assert limits["audio_sample_rate_khz"]["values"] == SAMPLE_RATES_KHZ
    assert limits["audio_sample_rate_khz"]["min"] == min(SAMPLE_RATES_KHZ)
    assert limits["audio_sample_rate_khz"]["max"] == max(SAMPLE_RATES_KHZ)
    assert limits["audio_lpcm_bit_depth"]["values"] == list(BIT_DEPTHS)
    assert limits["audio_lpcm_bit_depth"]["min"] == min(BIT_DEPTHS)
    assert limits["audio_lpcm_bit_depth"]["max"] == max(BIT_DEPTHS)

    max_lum_ceil = _decode_max_lum(255)
    assert limits["hdr_max_luminance_cd_m2"]["min"] == 50
    assert limits["hdr_max_luminance_cd_m2"]["max"] == max_lum_ceil
    assert limits["hdr_max_frame_avg_luminance_cd_m2"]["min"] == 50
    assert limits["hdr_max_frame_avg_luminance_cd_m2"]["max"] == max_lum_ceil
    assert limits["hdr_min_luminance_cd_m2"]["min"] == 0
    assert limits["hdr_min_luminance_cd_m2"]["exclusive_min"] is True
    assert limits["hdr_min_luminance_cd_m2"]["max"] == max_lum_ceil / 100

    assert limits["displayid_pixel_clock_khz"]["max"] == 1 << 24
    assert limits["displayid_type_i_pixel_clock_khz"]["max"] == (1 << 24) * 10

    vic_ranges = _expected_vic_ranges()
    assert limits["vic"]["ranges"] == vic_ranges
    assert limits["vic"]["min"] == vic_ranges[0][0]
    assert limits["vic"]["max"] == vic_ranges[-1][1]


def test_x322_hw_limits_dict_literal_has_no_duplicate_keys() -> None:
    app_path = Path(__file__).resolve().parents[1] / "edid_wizard" / "web" / "app.py"
    tree = ast.parse(app_path.read_text(encoding="utf-8"), filename=str(app_path))
    keys: list[str] | None = None
    for node in tree.body:
        if (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == "HW_LIMITS"
            and isinstance(node.value, ast.Dict)
        ):
            keys = [
                k.value for k in node.value.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)
            ]
            break
    assert keys is not None, "HW_LIMITS dict literal not found in app.py"
    assert len(keys) == len(set(keys))
    assert keys.count("colorimetry_dci_p3") == 1


# ---------------------------------------------------------------------------
# Challenger regressions (lists.py #1, _displayid_section.py #12, base.py #14)
# ---------------------------------------------------------------------------


def test_d229_test_equipment_with_1x_params_rejected_cleanly() -> None:
    params = _record(0x01, bytes.fromhex("0000 0000 0000 0000 00 00 00 07"))
    timing = _record(0x03, _timing(14850), 1)
    raw = _edid(_section((params + timing).ljust(121, b"\0"), version=0x12, product=1))
    with pytest.raises(
        ValueError,
        match="DisplayID test equipment cannot convert a 0x01 Display parameters record to DisplayID 2.x",
    ):
        edit_list(parse_edid(raw), "extension", "to-displayid-2", block=1)


def test_c116_descriptors_ambiguous_create_nonzero_index_raises() -> None:
    first = encode_displayid(0x2B, 0, bytes(7))
    second = encode_displayid(0x2B, 0, bytes(7))
    section = _Section(_did(first, second))
    with pytest.raises(ValueError, match="Ambiguous .* record_index for index 1"):
        section.descriptors(0x2B, None, 1, True)


def test_c114_excluded_range_surfaces_invalid_template_when_limits_supplied() -> None:
    blank = parse_edid(_edid(descriptors=_DUMMY * 3))
    with pytest.raises(ValueError, match="range template"):
        set_property_inclusion(blank, ["name"], name="Panel", limits=_CVT_LIMITS, range_template=b"bad")
