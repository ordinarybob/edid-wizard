"""Tests for edid_wizard.format — the shared formatter module.

These tests cover the public API surface:

* The ``hex_dump`` helper (canonical home after W8 deletion of the
  ``edid_wizard.web.app._hex_dump`` alias).
* The public ``format_dtd_line`` helper (was private ``_format_dtd``).

The bulk of formatter behaviour is exercised through ``tests/test_gui.py``,
which imports the helpers from ``edid_wizard.format`` directly.
"""

from __future__ import annotations

from argparse import Namespace

import pytest

from edid_wizard import format as fmt
from edid_wizard.cli import cmd_inspect
from edid_wizard.modifier.displayid import set_displayid_brightness, set_displayid_parameters
from edid_wizard.parser import BaseBlock, CtaBlock, EdidData
from edid_wizard.parser.models import (
    DetailedTiming,
    DisplayIdBlock,
    DisplayIdDisplayParams,
    DisplayIdTiming,
)
from tests.test_displayid_records import _UNRELATED, _did, _document, _record, _section

# ---------------------------------------------------------------------------
# hex_dump (moved from edid_wizard.web.app._hex_dump)
# ---------------------------------------------------------------------------


class TestHexDump:
    def test_empty_input_returns_empty_list(self):
        assert fmt.hex_dump(b"") == []

    def test_offsets_are_zero_padded_uppercase_hex(self):
        rows = fmt.hex_dump(b"\x00" * 48)
        assert [r["offset"] for r in rows] == ["0000", "0010", "0020"]

    def test_hex_column_uppercase_space_separated(self):
        rows = fmt.hex_dump(b"\x01\x02\xab")
        assert rows[0]["hex"] == "01 02 AB"

    def test_ascii_column_substitutes_dot_for_non_printable(self):
        rows = fmt.hex_dump(b"A\x00B")
        assert rows[0]["ascii"] == "A.B"

    def test_ascii_column_html_escapes_metacharacters(self):
        rows = fmt.hex_dump(b"<>&\"'")
        ascii_col = rows[0]["ascii"]
        assert "&lt;" in ascii_col
        assert "&gt;" in ascii_col
        assert "&amp;" in ascii_col
        assert "&quot;" in ascii_col
        # html.escape(quote=True) renders single quote as &#x27;
        assert "&#x27;" in ascii_col
        for raw in ("<", ">", '"', "'"):
            assert raw not in ascii_col

    def test_rows_have_at_most_sixteen_hex_bytes(self):
        rows = fmt.hex_dump(b"\xff" * 40)
        for row in rows:
            assert len(row["hex"].split()) <= 16


# ---------------------------------------------------------------------------
# format_dtd_line (public name for the old private _format_dtd)
# ---------------------------------------------------------------------------


def _make_dtd(*, interlaced: bool = False, zero: bool = False) -> DetailedTiming:
    if zero:
        return DetailedTiming(
            pixel_clock_khz=0,
            h_active=0, h_blanking=0, h_front_porch=0, h_sync_width=0,
            v_active=0, v_blanking=0, v_front_porch=0, v_sync_width=0,
            h_image_size_mm=0, v_image_size_mm=0,
            h_sync_positive=False, v_sync_positive=False, interlaced=interlaced,
        )
    return DetailedTiming(
        pixel_clock_khz=74250 if interlaced else 148500,
        h_active=1920, h_blanking=280, h_front_porch=88, h_sync_width=44,
        v_active=540 if interlaced else 1080, v_blanking=22 if interlaced else 45,
        v_front_porch=2 if interlaced else 4, v_sync_width=5,
        h_image_size_mm=600, v_image_size_mm=340,
        h_sync_positive=True, v_sync_positive=True, interlaced=interlaced,
    )


class TestFormatDtdLine:
    def test_progressive_has_no_interlace_suffix(self):
        out = fmt.format_dtd_line(_make_dtd(interlaced=False))
        assert "1920x1080 " in out
        assert "1920x1080i" not in out

    def test_interlaced_appends_i_suffix(self):
        out = fmt.format_dtd_line(_make_dtd(interlaced=True))
        assert out == "1920x1080i @ 60.00 Hz field rate (30.00 frames/s)"

    def test_zero_totals_do_not_divide_by_zero(self):
        out = fmt.format_dtd_line(_make_dtd(zero=True))
        assert "0.00 Hz" in out

    def test_legacy_private_alias_points_to_same_function(self):
        assert fmt._format_dtd is fmt.format_dtd_line


# ---------------------------------------------------------------------------
# format_all_fields integration with a minimal synthetic EDID
# ---------------------------------------------------------------------------


def _make_minimal_edid(*, cta: CtaBlock | None = None) -> EdidData:
    base = BaseBlock(
        raw=b"\x00" * 128,
        manufacturer_id="TST",
        model_code=0,
        serial_number=0,
        edid_version=1,
        edid_revision=4,
        extension_count=0,
        checksum=0,
    )
    return EdidData(
        raw=b"\x00" * 128, base=base, cta=cta,
        extra_blocks=[], parse_warnings=[],
    )


class TestFormatAllFieldsMinimal:
    def test_has_base_block_header(self):
        rows = fmt.format_all_fields(_make_minimal_edid())
        assert any("Base Block" in label for label, _ in rows)

    def test_no_cta_section_when_absent(self):
        rows = fmt.format_all_fields(_make_minimal_edid())
        assert not any("CTA-861" in label for label, _ in rows)

    def test_cta_section_present_when_cta_block(self):
        cta = CtaBlock(raw=b"\x00" * 128, revision=3)
        rows = fmt.format_all_fields(_make_minimal_edid(cta=cta))
        assert any("CTA-861" in label for label, _ in rows)


# ---------------------------------------------------------------------------
# KILL5.F: post-S20 format.py survivors in format_displayid
# ---------------------------------------------------------------------------


def _make_edid_with_displayid(did: DisplayIdBlock) -> EdidData:
    base = BaseBlock(
        raw=b"\x00" * 128,
        manufacturer_id="TST",
        model_code=0,
        serial_number=0,
        edid_version=1,
        edid_revision=4,
        extension_count=0,
        checksum=0,
    )
    return EdidData(
        raw=b"\x00" * 128, base=base, displayid=did,
        extra_blocks=[], parse_warnings=[],
    )


@pytest.mark.parametrize("basis", [0, 0x40], ids=["xy", "uv"])
def test_displayid_values_can_be_reused_in_single_field_edits(basis, tmp_path, capsys):
    # DisplayID 2.1a Tables 4-10 through 4-15. The RGBW codes include shared nibbles.
    panel = bytes.fromhex("5802 5401 000f 7008") + bytes([basis | 8]) + bytes.fromhex(
        "3d8a54 cda499 66620f 014554 d063 dc65 662e a3 78"
    )
    brightness = _record(0x2E, bytes.fromhex("0045 d05f dc65"))

    def profile(payload):
        return _did(_UNRELATED, _record(0x21, payload, 0x81), brightness, version=0x21)

    original = profile(panel)
    fields = fmt.format_displayid(original)
    path = tmp_path / "parameters.bin"
    path.write_bytes(original.raw)
    assert cmd_inspect(Namespace(file=str(path))) == 0
    output = capsys.readouterr().out
    assert f"Chromaticity: {fields['DID Chromaticity']}" in output
    assert "Min Luminance (cd/m²): 0.0999755859375" in output
    coords = [float(s) for s in fields["DID Chromaticity"].split(", ")]
    assert coords[0] == 2621 / 4096
    assert fields["DID Min Luminance (cd/m²)"] == "0.0999755859375"
    assert set_displayid_parameters(
        original, chromaticity=coords, gamma=float(fields["DID Gamma"]),
        max_luminance=float(fields["DID Max Luminance (cd/m²)"]),
        peak_luminance=float(fields["DID Peak Luminance (cd/m²)"]),
        min_luminance=float(fields["DID Min Luminance (cd/m²)"]),
    ).raw == original.raw

    # Increment only the last coordinate, preserving the other half of the packed byte.
    coords[-1] += 1 / 4096
    for edit, offset, new in [
        ({"chromaticity": coords}, 19, "55"),
        ({"min_luminance": 0.0625}, 25, "002c"),
        ({"native_color_depth": 12}, 27, "a4"),
        ({"gamma": 2.21}, 28, "79"),
    ]:
        expected = bytearray(panel)
        patch = bytes.fromhex(new)
        expected[offset:offset + len(patch)] = patch
        assert set_displayid_parameters(original, **edit).raw == profile(bytes(expected)).raw


def test_displayid_adaptive_readout_uses_rb3_timings_from_a_continuation():
    band = _record(0x2B, bytes.fromhex("10 00 30 77 00 00"))
    rates = (60, 72, 75, 85, 90, 100, 120)
    timings = _record(0x2A, b"".join(bytes.fromhex("03 7f07 3704") + bytes([hz - 1]) for hz in rates))
    doc = _document(_section(band), _section(timings, product=0))

    label = "DID Adaptive Sync 1 calculated rates"
    fields = fmt.format_displayid(doc)
    assert fields["DID Record 0"] == "tag 0x2B, revision 0x00, 6 bytes"
    summary = fields[label]
    upper, *shown, omitted = summary.split(" · ")
    assert upper == "descriptor upper 120.078 Hz"
    assert len(shown) == 6 and shown[0].startswith("RB3 1920×1080 @ 120 Hz")
    assert omitted == "1 more RB3 timing"
    assert [(key, value) for key, value in fmt.format_all_fields(doc) if key.endswith(label)] == [
        (f"Extension 1 · {label}", summary),
    ]


def test_truncated_adaptive_descriptor_keeps_its_size_without_calculated_rates():
    doc = _did(_record(0x2B, b"\x10"))
    assert fmt.displayid_adaptive_rates(doc) == {}
    fields = fmt.format_displayid(doc)
    assert fields["DID Record 0"] == "tag 0x2B, revision 0x00, 1 byte"
    assert not any("Adaptive Sync" in key for key in fields)


def test_absent_sdr_brightness_adds_no_luminance_fields():
    assert not any("SDR Luminance" in field for field in fmt.format_displayid(_did(_UNRELATED)))


@pytest.mark.parametrize(("payload", "minimum", "suggested", "boost"), [
    ("01 00 00 80 00 60", "5.960464477539063e-08", "unspecified", "512"),
    ("00 80 00 5c 00 80", "unspecified", "256", "unspecified"),
])
def test_sdr_brightness_keeps_each_physical_value_and_unit(tmp_path, capsys, payload, minimum, suggested, boost):
    edid = _did(_UNRELATED, _record(0x2E, bytes.fromhex(payload)))
    expected = {
        "Record 1 · Full Coverage · Minimum SDR Luminance (cd/m²)": minimum,
        "Record 1 · Full Coverage · Maximum Suggested SDR Luminance (cd/m²)": suggested,
        "Record 1 · Maximum Boost SDR Luminance (cd/m²)": boost,
    }
    rows = {key.removeprefix("DID "): value for key, value in fmt.format_all_fields(edid) if "SDR Luminance" in key}
    assert rows == expected
    if minimum != "unspecified":
        value = float(rows["Record 1 · Full Coverage · Minimum SDR Luminance (cd/m²)"])
        assert set_displayid_brightness(edid, min_sdr_luminance=value).raw == edid.raw

    path = tmp_path / "brightness.bin"
    path.write_bytes(edid.raw)
    assert cmd_inspect(Namespace(file=str(path))) == 0
    output = capsys.readouterr().out
    for label, value in expected.items():
        assert f"{label}: {value}" in output


class TestKill5FFormatDisplayidVImageSize:
    """Survivor: format.py L240 ``v_mm = dp.v_image_size_um / 1000``
    (Div_BitXor mutation).

    For ``v_image_size_um = 337500``, integer XOR vs true division gives:
        original:  337500 / 1000  = 337.5         (formatted "337.5")
        mutated:   337500 ^ 1000  = 338500        (formatted "338500.0")

    Pinning the formatted vertical image size to the exact "x 337.5 mm"
    substring kills the BitXor mutation (and any other numeric op that
    yields a non-337.5 result).
    """

    def test_v_image_size_formatted_as_true_division(self):
        dp = DisplayIdDisplayParams(
            h_image_size_um=600_000,
            v_image_size_um=337_500,
            h_pixel_count=3840,
            v_pixel_count=2160,
            feature_bits=0,
            gamma=2.2,
            aspect_ratio=1.78,
            color_depth=10,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[],
            raw=b"\x00" * 128,
            display_params=dp,
        )
        result = fmt.format_displayid(_make_edid_with_displayid(did))
        # Original:        "600.0 x 337.5 mm"
        # XOR mutant:      "<something>.<X> x 338500.0 mm" or "600984.0 x ..."
        assert result["DID Image Size"] == "600.0 x 337.5 mm"


class TestKill5FFormatDisplayidTotalH:
    """Survivor: format.py L247 ``total_h = t.h_active + t.h_blank``
    (Add_RShift mutation).

    For h_active=1920, h_blank=80: original total_h = 2000.
    Mutated: ``1920 >> 80`` = 0 (Python shifts to zero for shift >= width).
    Downstream this makes ``total_h * total_v = 0`` so the conditional
    sends refresh to 0.0, formatted "0.00 Hz" instead of "60.00 Hz".
    """

    def test_timing_refresh_uses_h_active_plus_h_blank(self):
        timing = DisplayIdTiming(
            pixel_clock_khz=148500,
            h_active=1920, h_blank=80,
            h_front_porch=8, h_sync_width=32, h_sync_positive=True,
            v_active=1080, v_blank=30,
            v_front_porch=3, v_sync_width=5, v_sync_positive=True,
            interlaced=False, preferred=True,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[timing],
            raw=b"\x00" * 128,
        )
        result = fmt.format_displayid(_make_edid_with_displayid(did))
        line = result["DID Timing 1"]
        # Original total_h=2000, total_v=1110, refresh = 148500*1000/(2000*1110)
        # ~= 66.89 Hz. Pin to substring so we kill both addition and the
        # downstream division mutations in one assertion.
        assert "1920x1080" in line
        assert "@ 66.89 Hz" in line


class TestKill5FFormatDisplayidRefreshDiv:
    """Survivor: format.py L249 ``t.pixel_clock_khz * 1000 / (total_h * total_v)``
    (Div_BitXor mutation on the second `/`).

    Original is a float divide. ``float ^ int`` would raise TypeError —
    the mutation actually crashes for the non-zero branch. Pin the
    success path to ensure the operator stays as division.

    Note: the inner branch is gated by ``if total_h and total_v else 0``;
    when both are truthy (our 1920x1080 timing above), the division
    expression executes and any non-divide replacement either crashes
    or yields a wildly different number.
    """

    def test_refresh_exact_value_for_pinned_timing(self):
        timing = DisplayIdTiming(
            pixel_clock_khz=148500,
            h_active=1920, h_blank=80,
            h_front_porch=8, h_sync_width=32, h_sync_positive=True,
            v_active=1080, v_blank=30,
            v_front_porch=3, v_sync_width=5, v_sync_positive=True,
            interlaced=False, preferred=True,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[timing],
            raw=b"\x00" * 128,
        )
        result = fmt.format_displayid(_make_edid_with_displayid(did))
        line = result["DID Timing 1"]
        # Exact refresh value: 148500 * 1000 / (2000 * 1110) = 66.8918..
        # Formatted with .2f precision -> "66.89".
        assert "66.89" in line
        # And the alternative branch (refresh==0) is NOT taken.
        assert "0.00 Hz" not in line

    def test_zero_total_h_falls_to_zero_branch(self):
        """The ``if total_h and total_v else 0`` branch is the safety
        net: when either total is zero, refresh becomes 0.0 instead of
        crashing.  Pin the 0.00 Hz substring so a mutation that flips
        the conditional (e.g. ``or`` instead of ``and``) is detected.
        """
        timing = DisplayIdTiming(
            pixel_clock_khz=148500,
            h_active=0, h_blank=0,
            h_front_porch=0, h_sync_width=0, h_sync_positive=True,
            v_active=0, v_blank=0,
            v_front_porch=0, v_sync_width=0, v_sync_positive=True,
            interlaced=False, preferred=True,
        )
        did = DisplayIdBlock(
            version_major=2, version_minor=0, length=0,
            product_type=0, extension_count=0,
            data_blocks=[], timings=[timing],
            raw=b"\x00" * 128,
        )
        result = fmt.format_displayid(_make_edid_with_displayid(did))
        assert "0.00 Hz" in result["DID Timing 1"]
