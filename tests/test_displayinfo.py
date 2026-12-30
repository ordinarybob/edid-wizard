"""VESA DI-EXT A. Physical extension, inspection, edits and delivery boundaries."""

from __future__ import annotations

import pytest

from edid_wizard.editor import inspect_document, review_document
from edid_wizard.format import format_all_fields
from edid_wizard.modifier.blocks import add_extension
from edid_wizard.modifier.goals import cap_refresh, limit_color_depth
from edid_wizard.parser import DisplayInfoBlock, DisplayInfoCurve, parse_displayinfo_block, parse_edid
from edid_wizard.parser.displayinfo import check_displayinfo_timing
from edid_wizard.signals import Signal, inventory
from edid_wizard.validation import validate_candidate, validate_export

# Independent reference bytes including the published checksums.
# https://glenwing.github.io/docs/VESA-EEDID-DI-EXT-A.pdf#page=46, Tables 7-1, 7-2, 7-3, 7-5.
_CRT = (
    bytes.fromhex(
        "40 01 03 41 00 00 00 d8 48 19 a5 00 a5 00 00 02 00 1a 00 28"
        " 80 00 00 00 00 00 42 01 00 80 00 00 08 08 08 00 00 00 00"
    )
    + bytes(88) + b"\x59"
)
_PROJECTOR = (
    bytes.fromhex(
        "40 01 02 41 00 00 00 d0 24 19 70 00 00 00 00 00 00 00 00 e4"
        " 09 60 70 17 00 19 43 01 00 80 00 00 08 08 08 00 00 00 e0"
    )
    + bytes(42) + bytes.fromhex(
        "6d 00 01 01 02 04 05 07 08 09 0b 0e 11 16 19 1e"
        " 23 29 30 38 42 4f 5b 7f a3 af bc c5 ce d4 d8"
        " e0 e5 e9 ed ef f3 f5 f6 f8 f9 fa fb fc fd fe 9c"
    )
)
_LCD = (
    bytes.fromhex(
        "40 01 00 00 00 00 00 00 00 00 00 00 00 00 01 00 03 1e 1e a8"
        " 0c 60 70 17 e8 12 82 01 00 80 00 00 08 08 08 00 00 00 e0"
    )
    + bytes(42) + bytes.fromhex(
        "8a 00 05 0e 23 4f bc e0 f3 fa fe 00 00 00 00 00"
        " 01 06 0f 24 50 bb df f2 f9 fe 00 00 00 00 00"
        " 00 04 0d 22 4e bd e1 f4 fb fe 00 00 00 00 00 40"
    )
)
_TV = (
    bytes.fromhex(
        "40 01 05 80 41 00 00 dc 24 19 70 00 00 00 00 02 00 1f 00 26"
        " 01 00 00 00 00 00 42 01 03 8f e0 00 08 08 08 08 08 08 f0"
    )
    + bytes(88) + b"\x53"
)


def _change(block: bytes, offset: int, data: bytes) -> bytes:
    assert 0 <= offset < offset + len(data) <= 127
    edited = bytearray(block)
    edited[offset:offset + len(data)] = data
    edited[127] = -sum(edited[:127]) % 256
    return bytes(edited)


def _edid(*blocks: bytes, revision: int = 4, digital: bool = True, clock: int = 14850) -> bytes:
    # 1080p60 with a continuous range wider than the interface limits.
    base = bytearray(128)
    base[:20] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 6d 34 12 01 02 03 04 04 1e 01 04")
    base[19:25] = bytes([revision, 0xA1 if digital else 8, 52, 29, 120, 3])
    base[38:54] = b"\x01\x01" * 8
    base[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
    base[54:56] = clock.to_bytes(2, "little")
    base[72:90] = bytes.fromhex("00 00 00 fd 00 32 78 1e a0 22 00 0a 20 20 20 20 20 20")
    base[90:108] = b"\0\0\0\xfc\0DI-EXT test\n "
    base[108:126] = b"\0\0\0\x10" + bytes(14)
    base[126] = len(blocks)
    base[127] = -sum(base[:127]) % 256
    return bytes(base) + b"".join(blocks)


def test_vesa_examples_decode_with_published_checksums() -> None:
    crt, projector, lcd, tv = (parse_displayinfo_block(raw) for raw in (_CRT, _PROJECTOR, _LCD, _TV))
    assert not any(block.parse_warnings for block in (crt, projector, lcd, tv))
    assert crt.interface_code == 3 and crt.data_format_code == 0x48 and crt.interface_version == "1.0"
    assert crt.hdcp and crt.data_enable_high and crt.shift_clock == "Rising"
    assert (crt.min_clock_mhz, crt.max_clock_mhz, crt.crossover_mhz) == (25, 165, 165)
    assert crt.subpixel_configuration == "Stripe" and crt.legacy_modes and not crt.frame_lock
    assert (crt.horizontal_pitch_mm, crt.vertical_pitch_mm) == (0.26, None)
    assert not crt.interlaced and not crt.fixed_pixel_format and not crt.curves
    assert projector.crossover_mhz is None and projector.scaler and projector.standalone_projector
    assert projector.view_direction == "Direct and reflected" and projector.fixed_pixel_format
    assert projector.vertical_conversion_hz == 60 and projector.horizontal_conversion_khz == 64
    assert projector.conversion == "Both" and projector.interlaced
    assert projector.curves == (DisplayInfoCurve("White", (*_PROJECTOR[82:127], 255)),)
    assert lcd.interface == "Analog" and lcd.min_clock_mhz is lcd.max_clock_mhz is None
    assert lcd.horizontal_conversion_khz == 48.40 and lcd.orientation_type == "Rotating (default)"
    assert lcd.subpixel_layout == "RGB" and lcd.subpixel_shape == "Rectangular"
    assert [c.channel for c in lcd.curves] == ["Blue", "Green", "Red"]
    assert [c.samples[:2] for c in lcd.curves] == [(0, 5), (1, 6), (0, 4)]
    assert all(len(c.samples) == 11 and c.samples[-2:] == (254, 255) for c in lcd.curves)
    assert tv.interface_version == "A" and tv.double_clocking and tv.ddc_ci
    assert tv.default_color == "BGR" and tv.preferred_color == "Component video"
    assert len(tv.supported_colors) == 8 and tv.supported_colors[-1] == "YPbPr 274M"
    assert tv.bgr_depths == tv.component_depths == (8, 8, 8)
    assert tv.aspect_modes == ("Full", "Zoom", "Squeeze", "Variable")


def test_ordered_distinct_metadata_survives_text_json_and_timing_inventory() -> None:
    raw = _edid(_CRT, _PROJECTOR, _LCD)
    edid = parse_edid(raw)
    assert edid.raw == raw and edid.extra_blocks == [_CRT, _PROJECTOR, _LCD]
    assert edid.displayid is None and edid.cta is None
    assert all(isinstance(ext.decoded, DisplayInfoBlock) for ext in edid.extensions)
    assert inventory(edid) == inventory(parse_edid(_edid()))
    text = dict(format_all_fields(edid))
    assert text["Extension 1 · DI-EXT Pixel Clock per Link"] == "25–165 MHz"
    assert text["Extension 2 · DI-EXT Scaler Vertical Output"] == "60.00 Hz"
    assert text["Extension 3 · DI-EXT Red Luminance"].endswith("254, 255 (last point implicit)")
    inspected = inspect_document(edid)
    assert inspected["extensions"][2]["decoded"]["curves"][1]["samples"] == [*_LCD[97:107], 255]
    assert inspected["extensions"][1]["decoded"]["raw"] == _PROJECTOR.hex()


@pytest.mark.parametrize(("version", "name"), [
    ("00 00 00 00", None), ("7f 63 ff 63", "63.99 rev 255.99"),
    ("80 5a 00 00", "Z"), ("c0 22 02 1d", "2024-02-29"), ("c0 ff 0c 1f", "2245-12-31"),
])
def test_interface_version_variants(version: str, name: str | None) -> None:
    result = parse_displayinfo_block(_change(_CRT, 3, bytes.fromhex(version)))
    assert not result.parse_warnings and result.interface_version == name


def test_bit_order_clock_units_and_ignored_orientation() -> None:
    raw = _change(_CRT, 7, bytes.fromhex("ae 48 01 fe ff 02 01 04 04 05 ff 01 de 3f e0 01 00 fe ff fd"))
    raw = _change(raw, 27, bytes.fromhex("0e 04 00 0c 80 01 02 03 04 05 10 50"))
    info = parse_displayinfo_block(raw)
    assert not info.parse_warnings
    assert info.max_clock_mhz == 65534 and info.crossover_mhz == 258
    assert info.data_enable_high is False and info.packetized_video and info.shift_clock == "Falling"
    assert info.transparent_background and info.physical_implementation == "Eyepiece"
    assert info.scaler and info.conditional_update and info.frame_lock and info.image_centering and info.interlaced
    assert not info.legacy_modes and info.stereo_video == "Line interleave"
    assert info.vertical_conversion_hz == 0.01 and info.horizontal_conversion_khz == 655.34
    assert info.orientation == "Portrait" and info.zero_pixel == "Lower right" and info.standalone_projector
    assert info.scan_direction == "Fast on minor axis"
    assert info.bgr_depths == (1, 2, 3) and info.component_depths == (4, 5, 16) and info.dithering
    assert info.supported_colors == ("M-2", "Monochrome") and info.aspect_modes == ("Zoom", "Variable")
    ignored = parse_displayinfo_block(_change(raw, 26, b"\x3f"))
    assert not ignored.parse_warnings
    assert ignored.orientation is None and ignored.scan_direction is None and ignored.standalone_projector is None


@pytest.mark.parametrize(("control", "count", "channels"), [(0x6D, 45, 1), (0x5F, 31, 1), (0x8F, 15, 3), (0x8B, 11, 3)])
def test_transfer_layouts_have_fixed_stride_and_implicit_last_point(control: int, count: int, channels: int) -> None:
    width = 45 // channels
    table = b"".join(bytes(range(i, i + count)).ljust(width, b"\0") for i in range(channels))
    raw = _change(_CRT, 81, bytes([control]) + table)
    info = parse_displayinfo_block(raw)
    assert not info.parse_warnings and len(info.curves) == channels
    for i, curve in enumerate(info.curves):
        assert curve.samples == (*range(i, i + count), 255)


@pytest.mark.parametrize(("offset", "data", "issue"), [
    (2, "0b", "Reserved interface"), (3, "01", "Unused interface"),
    (3, "40 64", "fractional"), (3, "40 00 00 64", "fractional"),
    (3, "80 ff", "ASCII"), (3, "80 41 01", "Unused interface"), (3, "c0 21 02 1d", "date"),
    (7, "40", "polarity"), (7, "01", "Reserved bits"), (8, "49", "disagree"), (8, "20", "Reserved data"),
    (9, "ff", "clock limits"), (9, "00", "clock limits"), (10, "ff ff", "clock limits"),
    (10, "18 00", "clock limits"), (12, "ff ff", "crossover"),
    (14, "05", "layout"), (15, "05", "configuration"), (16, "06", "shape"),
    (19, "01", "Reserved bits"), (20, "40", "stereo"), (21, "01", "Reserved bits"),
    (21, "20", "vertical"), (22, "01 00", "vertical"), (21, "40 00 00 ff ff", "horizontal"),
    (26, "46", "scan direction"), (27, "0f", "default color"), (28, "05", "preferred color"),
    (27, "0e", "Default color"), (28, "03", "Preferred color"),
    (30, "01", "Reserved bits"), (31, "01", "Reserved bits"), (32, "11", "color depth"),
    (37, "ff", "color depth"), (38, "01", "Reserved bits"),
    (39, "01", "Reserved bytes"), (55, "01", "Reserved bytes"), (80, "01", "Reserved bytes"),
    (81, "01", "Unused transfer"), (82, "01", "Unused transfer"), (81, "c0", "Reserved transfer"),
    (81, "40", "count"), (81, "6e", "count"), (81, "90", "count"), (81, "bf", "count"),
    (81, "41 ff", "implicit"), (81, "41 01 02", "padding"), (81, "81 00 01", "padding"),
])
def test_malformed_fields_remain_inspectable_but_cannot_activate(offset: int, data: str, issue: str) -> None:
    block = _change(_CRT, offset, bytes.fromhex(data))
    raw = _edid(block)
    document = parse_edid(raw)
    info = document.extension(1).decoded
    assert isinstance(info, DisplayInfoBlock) and info.raw == block
    assert any(issue in w for w in info.parse_warnings)
    assert any("Extension 1: DI-EXT" in w for w in document.parse_warnings)
    assert dict(format_all_fields(document))["DI-EXT Payload"] == block[1:127].hex(" ").upper()
    from edid_wizard.validation import validate_candidate_report

    rep = validate_candidate_report(raw, raw)
    assert rep.ok and any(i.code == "di_ext_warning" for i in rep.warnings)
    with pytest.raises(ValueError, match="DI-EXT"):
        validate_candidate(_edid(_CRT), raw)


def test_damaged_or_unknown_layout_is_opaque() -> None:
    for block in (_CRT[:127], _CRT + b"\0", _change(_CRT, 0, b"\x70")):
        with pytest.raises(ValueError, match="128-byte DI-EXT"):
            parse_displayinfo_block(block)
    for block in (_change(_CRT, 1, b"\x00"), _change(_CRT, 1, b"\x02"), _CRT[:-1] + b"\0"):
        raw = _edid(block)
        doc = parse_edid(raw)
        ext = doc.extension(1)
        assert ext.raw == block and ext.decoded is None and ext.error
        assert dict(format_all_fields(doc))["Extension 1 Payload"] == block[1:127].hex(" ").upper()
        assert inventory(doc).unresolved
        with pytest.raises(ValueError, match="DI-EXT|checksum"):
            validate_candidate(raw, raw)
    old = _edid(_CRT, revision=2)
    with pytest.raises(ValueError, match="EDID 1.3"):
        validate_candidate(old, old)


def test_clock_splitting_applies_to_high_resolution_only_above_crossover() -> None:
    def check(raw: bytes, clock: int) -> None:
        check_displayinfo_timing(Signal(1920, 1080, 60, pixel_clock_khz=clock), parse_edid(_edid(raw)))

    single = _change(_PROJECTOR, 10, bytes.fromhex("a5 00 ff ff"))
    high_color = _change(_change(_CRT, 2, b"\x04"), 8, b"\x49")
    for info in (single, high_color, _CRT):
        check(info, 25000)
        check(info, 165000)
        with pytest.raises(ValueError, match="per-link"):
            check(info, 24999)
    for info in (single, high_color):
        with pytest.raises(ValueError, match="per-link"):
            check(info, 165001)
    check(_CRT, 165001)
    check(_CRT, 330000)
    with pytest.raises(ValueError, match="per-link"):
        check(_CRT, 330001)
    with pytest.raises(ValueError, match="pixel clock"):
        check(_CRT, 0)


def test_analog_input_ignores_digital_link_data_only() -> None:
    high_clock = Signal(3840, 2160, 60, pixel_clock_khz=594000)
    interlaced = Signal(1920, 1080, 60, interlaced=True, pixel_clock_khz=74250)
    for raw in (_CRT, _LCD):
        doc = parse_edid(_edid(raw, digital=False))
        check_displayinfo_timing(high_clock, doc)
        with pytest.raises(ValueError, match="interlaced"):
            check_displayinfo_timing(interlaced, doc)
    check_displayinfo_timing(interlaced, parse_edid(_edid(_PROJECTOR)))


def test_delivery_checks_against_original_interface_and_modes() -> None:
    single = _change(_PROJECTOR, 10, bytes.fromhex("a5 00 ff ff"))
    source = _edid(single)
    validate_candidate(source, source)
    validate_candidate(source, _edid(single, clock=16500))
    for deliver in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match="DI-EXT per-link"):
            deliver(source, _edid(single, clock=16501))
    for changed in (_edid(), _edid(_CRT), _edid(single, single), _edid(_change(single, 82, b"\x01"))):
        with pytest.raises(ValueError, match="DI-EXT"):
            validate_candidate(source, changed)
    with pytest.raises(ValueError, match="DI-EXT"):
        validate_candidate(_edid(), source)
    # An untouched timing can survive an existing reporting discrepancy.
    validate_candidate(_edid(_PROJECTOR), _edid(_PROJECTOR))


@pytest.mark.parametrize("legacy", [_PROJECTOR, _TV])
def test_digital_zero_crossover_can_be_preserved_or_repaired_but_not_authored(legacy: bytes) -> None:
    example = _edid(legacy)
    corrected = _edid(_change(legacy, 12, b"\xff\xff"))
    message = "DI-EXT crossover 0000h"
    assert any(message in w for w in inspect_document(parse_edid(example))["warnings"])
    assert not any(message in w for w in inspect_document(parse_edid(corrected))["warnings"])
    validate_candidate(example, example)
    validate_export(example, corrected)
    validate_export(example, _change(example, 23, b"\x79"))
    for source, target in ((corrected, example), (_edid(), example), (example, _edid(legacy, legacy))):
        with pytest.raises(ValueError, match=message):
            validate_export(source, target)
    with pytest.raises(ValueError, match="DI-EXT"):
        validate_candidate(example, corrected)


@pytest.mark.parametrize(
    "before,after,existing,added",
    [
        pytest.param((_PROJECTOR,), (_PROJECTOR, _PROJECTOR), (1,), (2,), id="duplicate"),
        pytest.param((_PROJECTOR,), (_TV,), (), (1,), id="changed-interface"),
        pytest.param((_TV,), (_change(_TV, 8, b"\x15"),), (), (1,), id="changed-mapping"),
        pytest.param((_PROJECTOR, _CRT), (_CRT, _PROJECTOR), (2,), (), id="moved"),
    ],
)
def test_digital_zero_advice_follows_each_interface_and_mapping(before, after, existing, added) -> None:
    report = review_document(_edid(*before), _edid(*after))
    assert report["valid_export"] == (not added)
    for field, indices in (("existing_warnings", existing), ("new_warnings", added)):
        messages = [w for w in report[field] if "DI-EXT crossover 0000h" in w]
        assert [w.partition(":")[0] for w in messages] == [f"Extension {i}" for i in indices]


def test_crossover_is_explicit_for_single_link_data_even_on_consumer_interface() -> None:
    assert not parse_displayinfo_block(_change(_TV, 12, b"\xff\xff")).parse_warnings
    assert any("crossover" in w for w in parse_displayinfo_block(_change(_TV, 12, b"\xa5\0")).parse_warnings)
    assert not any("DI-EXT crossover" in w for w in inspect_document(parse_edid(_edid(_LCD)))["warnings"])


def test_first_cta_exposes_lower_clock_below_di_ext_minimum() -> None:
    # VIC 83 in standards/cta/vic.csv. 1680×720p60, totals 2200×750, positive sync.
    # The first CTA makes Linux pair the 99,000 kHz DTD with 98,901 kHz (59.940 Hz).
    dtd = bytes.fromhex("ac 26 90 08 62 d0 1e 20 04 28 55 40 08 22 21 00 00 1e")

    def pair(minimum_mhz: int) -> tuple[bytes, bytes]:
        info = _change(_CRT, 9, bytes([minimum_mhz]))
        original = _change(_edid(info), 54, dtd)
        return original, add_extension(parse_edid(original), "cta").raw

    original, with_cta = pair(99)
    validate_export(original, with_cta)
    with pytest.raises(ValueError, match=r"1680×720p 59\.940 Hz conflicts with DI-EXT per-link"):
        validate_candidate(original, with_cta)
    validate_candidate(*pair(98))
    # A gamma edit inherits the same out-of-range clock without exposing a new one.
    validate_candidate(with_cta, _change(with_cta, 23, b"\x79"))


def test_refresh_cap_keeps_legacy_flag_and_scaler_metadata() -> None:
    single = _change(_PROJECTOR, 10, bytes.fromhex("a5 00 ff ff"))
    single = _change(single, 22, (12000).to_bytes(2, "little"))
    doc = parse_edid(_edid(_CRT, single))
    result = cap_refresh(doc, 60)
    assert result.raw[128:] == _CRT + single
    assert not inventory(result).above(60)
    validate_candidate(doc.raw, result.raw)


def test_depth_limit_protects_independent_component_and_bgr_input_depths() -> None:
    assert limit_color_depth(parse_edid(_edid(_CRT)), 8).raw == _edid(_CRT)
    for offset in (32, 33, 34, 35, 36, 37):
        block = _change(_TV, offset, b"\x0a")
        doc = parse_edid(_edid(_CRT, block))
        with pytest.raises(ValueError, match="DI-EXT 2.*10 bits"):
            limit_color_depth(doc, 8)
        assert limit_color_depth(doc, 10).raw == doc.raw
    high_color = _change(_change(_CRT, 2, b"\x04"), 8, b"\x49")
    high_color = _change(high_color, 32, bytes(3))
    with pytest.raises(ValueError, match="DI-EXT.*high color"):
        limit_color_depth(parse_edid(_edid(high_color)), 12)
    assert limit_color_depth(parse_edid(_edid(high_color)), 16).raw == _edid(high_color)
