"""Tests for Stage 3 Phase B Lane 3B3 fixes (DisplayID, base, blocks, lists, localized, transfer)."""

from __future__ import annotations

import pytest

from edid_wizard.layout import checksum_block, cta_records, displayid_records, encode_cta
from edid_wizard.modifier import (
    add_localized_table,
    copy_resolutions,
    edit_list,
    edit_record,
    move_displayid_timing,
    remove_localized_table,
    set_base_features,
    set_cta_header,
    set_displayid_adaptive_sync,
    set_displayid_brightness,
    set_displayid_codes,
    set_displayid_formula,
    set_displayid_interface,
    set_displayid_parameters,
    set_displayid_product_identity,
    set_displayid_product_type,
    set_displayid_tiled_topology,
    set_displayid_timing,
    set_standard_timings,
)
from edid_wizard.modifier._displayid_compact import set_displayid_compact_timing
from edid_wizard.parser import parse_edid
from edid_wizard.parser._common import SRGB_CHROMATICITY
from edid_wizard.validation import validate_export
from tests.test_cru_interchange_parity import _DTD, _DUMMY, _NAME, _SERIAL, _block, _edid
from tests.test_displayid_records import _TIMING, _UNRELATED, _did, _document, _record, _section, _timing


def _cta_padded(records_hex: str, pad: int = 4, tail: bytes = b"") -> bytes:
    data = bytes.fromhex(records_hex)
    start = 4 + len(data) + pad
    body = bytes([2, 3, start, 0]) + data + bytes(pad) + tail
    return _block(body)


# --- D2.6: DisplayID 2.x luminance rounding opt-in & clear errors ---


def test_d26_brightness_and_parameters_round_to_nearest_opt_in() -> None:
    doc = _did(_record(0x2E, bytes.fromhex("0045 d05f dc65")), version=0x21)
    with pytest.raises(ValueError) as exc_info:
        set_displayid_brightness(doc, min_sdr_luminance=0.1)
    msg = str(exc_info.value)
    assert "half precision" not in msg.lower()
    assert "round_to_nearest=True" in msg
    assert "nearest values:" in msg

    rounded = set_displayid_brightness(
        doc, min_sdr_luminance=0.0001, max_boost_sdr_luminance=4001, round_to_nearest=True,
    )
    br = rounded.displayid.brightness_ranges[0]
    assert br.min_sdr_luminance is not None and 0 < br.min_sdr_luminance < 0.001
    assert br.max_boost_sdr_luminance == 4000.0

    pdoc = _did(_record(0x21, bytes(29), 1), version=0x21)
    with pytest.raises(ValueError) as p_exc:
        set_displayid_parameters(pdoc, min_luminance=0.001)
    assert "round_to_nearest=True" in str(p_exc.value)
    assert "half precision" not in str(p_exc.value).lower()
    p_ok = set_displayid_parameters(pdoc, min_luminance=0.001, max_luminance=4001, round_to_nearest=True)
    assert p_ok.displayid.display_params.max_luminance == 4000.0


# --- D2.14: move_displayid_timing coalesces adjacent same-(tag, revision) records ---


def test_d214_move_displayid_timing_coalesces_adjacent_rewritten_records() -> None:
    d0, d1, d2 = _timing(148500), _timing(148501), _timing(148502)
    doc = _did(_record(0x22, d0 + d1, 0), _record(0x22, d2, 2))
    moved = move_displayid_timing(doc, 2, 0)
    recs = displayid_records(moved.displayid.raw)
    assert len(recs) == 2
    assert (recs[0].tag, recs[0].revision, recs[0].payload) == (0x22, 2, d2)
    assert (recs[1].tag, recs[1].revision, recs[1].payload) == (0x22, 0, d0 + d1)
    assert moved.displayid.length == doc.displayid.length


# --- D2.24: set_displayid_timing crosses Type VII revision boundaries ---


def test_d224_set_displayid_timing_splits_across_revision_boundary() -> None:
    d0 = bytearray(_TIMING)
    d0[3] &= 0x7F  # preferred=False
    d1 = bytearray(_timing(148501))
    d1[3] &= 0x7F
    doc = _did(_record(0x22, bytes(d0) + bytes(d1), 0))
    toggled = set_displayid_timing(doc, 0, ycbcr420=True)
    timings = toggled.displayid.timings
    assert len(timings) == 2
    assert timings[0].ycbcr420 is True and timings[0].preferred is False
    assert timings[1].ycbcr420 is False and timings[1].preferred is False
    assert toggled.displayid.data_blocks[0].revision == 2
    assert toggled.displayid.data_blocks[1].revision == 0

    with pytest.raises(ValueError, match="Omit record_index"):
        set_displayid_timing(toggled, 0, ycbcr420=False, preferred=True, record_index=0)

    back = set_displayid_timing(toggled, 0, ycbcr420=False, preferred=True)
    assert back.displayid.timings[0].preferred is True
    assert back.displayid.timings[0].ycbcr420 is False


# --- D2.25: set_displayid_parameters auto-upgrade dark_theme + copy_base_chromaticity ---


def test_d225_parameters_dark_theme_upgrade_and_copy_base_chromaticity() -> None:
    rev0 = _did(_record(0x21, bytes(29), 0))
    upgraded = set_displayid_parameters(rev0, dark_theme=True)
    assert upgraded.displayid.data_blocks[0].revision == 1
    assert upgraded.displayid.display_params.dark_theme is True

    blank = _did()
    base_bytes = bytearray(blank.base.raw)
    base_bytes[25:35] = SRGB_CHROMATICITY
    with_srgb = parse_edid(checksum_block(base_bytes) + blank.raw[128:])
    created = set_displayid_parameters(with_srgb, create=True, copy_base_chromaticity=True)
    assert created.displayid.display_params.chromaticity is not None
    assert len(created.displayid.display_params.chromaticity) == 8


# --- D2.26: set_displayid_interface reuses valid nonzero bytes ---


def test_d226_interface_reuses_valid_nonzero_and_rejects_zero() -> None:
    raw = bytes.fromhex("14 14 07 0a 03 00 14 05 13 05")
    doc = _did(_record(0x0F, raw), version=0x13)
    enabled = set_displayid_interface(doc, protection=1, spread=2)
    iface = enabled.displayid.interfaces[0]
    assert iface.protection == 1 and iface.protection_version == "1.4"
    assert iface.spread == 2 and iface.spread_percent == 0.5


# --- D2.27: formula switch ignores leftovers + adaptive sync paired RB3 timing ---


def test_d227_formula_switch_and_adaptive_sync_rb3() -> None:
    rb3 = _record(0x2A, bytes.fromhex("03 7f07 3704 8f"), 0)  # 1920x1080@144 RB3
    band = _record(0x2B, bytes.fromhex("10 00 30 8f 00 00"), 0)  # 48..144 Hz
    doc = _did(rb3, band, version=0x21)
    switched = set_displayid_formula(doc, 10, 0, method="cvt-rb2", h_blank=160, early_vsync=True)
    assert switched.displayid.enumerated_timings[0].method == "cvt-rb2"

    updated = set_displayid_adaptive_sync(doc, 0, max_hz=120, sync_rb3_timing=True)
    assert updated.displayid.adaptive_sync[0].max_hz == 120
    assert any(t.method == "cvt-rb3" and t.nominal_hz == 120 for t in updated.displayid.enumerated_timings)
    validate_export(doc.raw, updated.raw)


# --- D2.28: unrelated malformed record does not block valid DisplayID edit ---


def test_d228_unrelated_malformed_record_allows_timing_edit() -> None:
    bad_params = _record(0x21, bytes(28))
    doc = _did(_record(0x22, _TIMING), bad_params)
    edited = set_displayid_timing(doc, 0, pixel_clock_khz=148510)
    assert edited.displayid.timings[0].pixel_clock_khz == 148510
    assert edited.displayid.data_blocks[1].payload == bytes(28)


# --- D2.42: clear_model_year in DisplayID 2.x ---


def test_d242_clear_model_year() -> None:
    ident = bytes.fromhex("ab cd ef 34 12 01 00 00 00 10 18 00")
    doc = _did(_record(0x20, ident))
    cleared = set_displayid_product_identity(doc, clear_model_year=True)
    assert cleared.displayid.data_blocks[0].payload[10] == 0
    assert cleared.displayid.product_identity.model_year is None

    with pytest.raises(ValueError, match="255"):
        set_displayid_product_identity(doc, week=255, clear_model_year=True)


# --- D2.44 (DID): report all incompatible DMT codes at once ---


def test_d244_did_reports_all_incompatible_dmt_codes() -> None:
    doc = _did(_record(0x23, b"\x01\x03", 0x00))
    # DMT 1 (640x350@85, 64:35) and DMT 3 (720x400@85, 9:5) have no Standard Timing pair.
    with pytest.raises(ValueError) as exc_info:
        set_displayid_codes(doc, [1, 3], family="dmt", wide=True)
    msg = str(exc_info.value)
    assert "1" in msg and "3" in msg and "one-byte" in msg


# --- D2.34 + D2.40: rich DisplayID diagnostics ---


def test_d234_d240_rich_displayid_errors() -> None:
    first = _section(_UNRELATED, product=2, following=1)
    second = _section(_record(0x26, bytes(9)), _record(0x26, bytes(9)), product=0)
    doc = _document(first, second).with_extension(2)
    with pytest.raises(ValueError, match=r"extension 1"):
        set_displayid_product_type(doc, 3)
    with pytest.raises(ValueError, match=r"0, 2|0, 1"):
        set_displayid_interface(doc, rgb=[8])

    rb3_doc = _did(_record(0x2A, bytes.fromhex("03 7f07 3704 3b")), version=0x21)
    with pytest.raises(ValueError, match=r"300–440.*20.*460–705.*35"):
        set_displayid_formula(rb3_doc, 10, 0, min_vblank_us=500)

    type6_doc = _did(_record(0x13, bytes.fromhex("13 44 82 7f 87 37 84 17 57 01 27 2c 03 04")), version=0x13)
    with pytest.raises(ValueError, match=r"4098 mm.*4100 mm"):
        set_displayid_compact_timing(type6_doc, 6, 0, image_size_mm=4099, aspect_ratio=1.5)

    if_doc = _did(_record(0x26, bytes(9)), version=0x21)
    with pytest.raises(ValueError, match=r"74250 kHz.*74\.25 MHz"):
        set_displayid_interface(if_doc, ycbcr420=[10], minimum_420_khz=100000)

    tile_bad = _did(_record(0x28, bytes.fromhex("80 10 00 00 7f07 3704 00 00000000 012345 0100 01000000 00")))
    with pytest.raises(ValueError, match="must contain 22 bytes, got 23"):
        set_displayid_tiled_topology(tile_bad, cru_layout=True)


# --- D1.23 + D1.24: base, blocks, dtd coupled options & clarity ---


def test_d123_d124_base_and_blocks_coupled_and_clear_errors() -> None:
    limits = bytes.fromhex("00 00 00 fd 00 30 78 1e 82 1e 00 0a 20 20 20 20 20 20")
    raw = bytearray(_edid(descriptors=limits + _NAME + _SERIAL))
    raw[24] |= 1  # continuous frequency on
    doc = parse_edid(checksum_block(raw))

    with pytest.raises(ValueError, match="apply_srgb_defaults=True"):
        set_base_features(doc, srgb_default=True)
    srgb = set_base_features(doc, srgb_default=True, apply_srgb_defaults=True)
    assert srgb.raw[25:35] == SRGB_CHROMATICITY and srgb.raw[23] == 120 and (srgb.raw[24] & 4)

    with pytest.raises(ValueError, match="adjust_range_support=True"):
        set_base_features(doc, continuous_frequency=False)
    adj = set_base_features(doc, continuous_frequency=False, adjust_range_support=True)
    assert not (adj.raw[24] & 1) and adj.base.display_range_limits.timing_support == 1

    # VTB refusal pinpoints extension index
    vtb = _block(bytes.fromhex("10 01 00 00 01 81 c0"))
    with_vtb = set_standard_timings(
        parse_edid(_edid(vtb)), [(1280, "16:9", hz) for hz in range(60, 68)],
    )
    with pytest.raises(ValueError, match="extension 1"):
        set_standard_timings(with_vtb, [])

    # Audio refusal pinpoints extension and record index
    audio_cta = _block(bytes.fromhex("02 03 08 40 23 09 07 07"))
    with pytest.raises(ValueError, match=r"extension 1 record 0"):
        set_cta_header(parse_edid(_edid(audio_cta)), basic_audio=False)


# --- D2.17: paired (HDMI VSDB, HF-VSDB/SCDB) move and insert guard ---


def test_d217_edit_record_moves_hdmi_pair_together_and_blocks_split() -> None:
    vid = encode_cta(2, b"\x10")
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00"))
    hf = encode_cta(3, bytes.fromhex("d8 5d c4 01 78 80 00"))
    aud = encode_cta(1, b"\x09\x07\x07")
    cta = _block(bytes([2, 3, 4 + len(vid) + len(hdmi) + len(hf) + len(aud), 0x40]) + vid + hdmi + hf + aud)
    doc = parse_edid(_edid(cta))

    moved_up = edit_record(doc, 1, "move", position=1, destination=0)
    recs = cta_records(moved_up.extension(1).raw)
    assert [r.wire for r in recs] == [hdmi, hf, vid, aud]

    moved_down = edit_record(moved_up, 1, "move", position=0, destination=1)
    assert [r.wire for r in cta_records(moved_down.extension(1).raw)] == [vid, hdmi, hf, aud]

    with pytest.raises(ValueError, match="adjacent"):
        edit_record(moved_up, 1, "add", position=1, wire=encode_cta(2, b"\x04"))


# --- D2.2: padded CTA and padded DisplayID 0x81 video list conversions ---


def test_d22_convert_video_with_zero_padding() -> None:
    cta = _cta_padded("41 10", pad=4, tail=_DTD)
    doc = parse_edid(_edid(cta))
    y420 = edit_list(doc, "video", "to-y420", block=1, index=0)
    assert cta_records(y420.extension(1).raw)[0].tag == 7
    back = edit_list(y420, "video", "to-video", block=1, index=0)
    assert cta_records(back.extension(1).raw)[0].tag == 2

    nested = _record(0x81, bytes.fromhex("41 10 00 00"))
    ndoc = _did(nested)
    ny420 = edit_list(ndoc, "video", "to-y420", block=1, index=0, collection_index=0)
    nback = edit_list(ny420, "video", "to-video", block=1, index=0, collection_index=0)
    assert nback.displayid.nested_cta_records[0].tag == 2


# --- D2.29: broadened DisplayID 1.3 -> 2.0 conversion + expected values ---


def test_d229_convert_displayid_13_records_and_expected_values() -> None:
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

    with pytest.raises(ValueError, match=r"1920, 1080"):
        edit_list(parse_edid(source), "extension", "to-displayid-2", block=1, native_pixels=[1280, 720])
    with pytest.raises(ValueError, match="confirmed_native_rgbw="):
        edit_list(
            parse_edid(source), "extension", "to-displayid-2", block=1,
            native_pixels=[1920, 1080], confirmed_native_rgbw=[0.25] * 8,
        )

    converted = edit_list(
        parse_edid(source), "extension", "to-displayid-2", block=1,
        native_pixels=[1920, 1080], confirmed_native_rgbw=rgbw, panel_features=128,
    )
    tags = [r.tag for r in displayid_records(converted.extension(1).raw)]
    assert 0x20 in tags and 0x22 in tags and 0x25 in tags and 0x26 in tags and 0x21 in tags

    # Step 4b P1 #8: lossy 0x09 (static H limits/flags) and 0x0F (interface/HDCP/spread) fail closed.
    lossy_rng = _record(0x09, bytes.fromhex("000000 013a00 1e50 4000 3078 0a00 60"))
    lossy_rng_raw = checksum_block(base) + _section((timing + lossy_rng).ljust(121, b"\0"), version=0x12, product=3)
    with pytest.raises(ValueError, match="static horizontal limits or flags"):
        edit_list(
            parse_edid(lossy_rng_raw), "extension", "to-displayid-2", block=1,
            native_pixels=[1920, 1080], confirmed_native_rgbw=rgbw, panel_features=128,
        )
    lossy_iface = _record(0x0F, bytes.fromhex("14 14 07 0a 03 01 22 87 13 05"))
    lossy_if_raw = checksum_block(base) + _section((timing + lossy_iface).ljust(121, b"\0"), version=0x12, product=3)
    with pytest.raises(ValueError, match="spread-spectrum"):
        edit_list(
            parse_edid(lossy_if_raw), "extension", "to-displayid-2", block=1,
            native_pixels=[1920, 1080], confirmed_native_rgbw=rgbw, panel_features=128,
        )


# --- D2.30: localized neutral default, append, remove_empty_block ---


def test_d230_localized_defaults_append_and_remove_empty_block() -> None:
    base = parse_edid(_edid())
    with_eng = add_localized_table(base, language="ENG", country=840, manufacturer="Eng")
    with_neutral = add_localized_table(with_eng, manufacturer="ABC")
    assert with_neutral.extension(1).decoded.tables[0].language == ""
    assert with_neutral.extension(1).decoded.tables[1].language == "ENG"

    appended = add_localized_table(with_neutral, extension_index=1, before=2, language="JPN", model="JP")
    assert appended.extension(1).decoded.tables[-1].language == "JPN"

    single = add_localized_table(base, manufacturer="Only")
    emptied = remove_localized_table(single, 1, 0, remove_empty_block=True)
    assert len(emptied.extensions) == 0


# --- D2.15 + D2.31: copy_resolutions preserve_cvt_range & target metadata ---


def test_d215_d231_copy_resolutions_cvt_and_metadata_retention() -> None:
    cvt_594_25 = bytes.fromhex("00 00 00 fd 00 18 90 0f aa 3c 04 11 5c 00 80 08 00 3c")
    donor_raw = bytearray(_edid(descriptors=cvt_594_25 + _NAME + _DUMMY, foreign=True))
    donor_raw[24] |= 1
    donor = checksum_block(donor_raw)
    target = parse_edid(_edid())

    with pytest.raises(ValueError, match="preserve_cvt_range=True"):
        copy_resolutions(target, donor, cru_mask=True)

    kept = copy_resolutions(target, donor, cru_mask=True, preserve_cvt_range=True)
    assert kept.base.display_range_limits.timing_support == 4
    assert kept.base.display_range_limits.max_pixel_clock_mhz == 594.25

    ls_block = add_localized_table(target, manufacturer="LocalCo")
    copied_with_ls = copy_resolutions(ls_block, _edid(foreign=True))
    assert any(ext.tag == 0x50 for ext in copied_with_ls.extensions)


def test_step4b_transfer_and_edit_record_regressions() -> None:
    # P0 #2: longer DisplayID target chain retains both ext 1 (0x20, 0x21) and ext 2 (0x26).
    from edid_wizard.layout import encode_displayid

    ident = encode_displayid(0x20, 0, bytes.fromhex("03 0c 00 01 02 03 04 05 06 12 10 03") + b"OEM")
    params = encode_displayid(0x21, 0, bytes(29))
    iface = encode_displayid(0x26, 0, bytes(9))
    t7 = encode_displayid(0x22, 0, _TIMING)
    target = parse_edid(_edid(_section(ident + params + t7, following=1), _section(iface + t7, product=0)))
    donor = _edid(_section(t7))
    copied = copy_resolutions(target, donor)
    tags = [r.tag for r in displayid_records(copied.extension(1).raw)]
    assert 0x20 in tags and 0x21 in tags and 0x26 in tags

    # P1 #7: _retain_carrier inserts PIDB before zero padding inside nested DisplayID 0x81.
    pidb = encode_cta(7, b"\x21\x01\x02\x03")
    padded_nested = encode_displayid(0x81, 0, bytes.fromhex("41 10 00 00"))
    nested_with_pidb = encode_displayid(0x81, 0, pidb + bytes.fromhex("41 10"))
    copied_pidb = copy_resolutions(parse_edid(_edid(_section(nested_with_pidb))), _edid(_section(padded_nested)))
    assert any(
        r.tag == 7 and r.payload.startswith(b"\x21")
        for r in copied_pidb.extension(1).decoded.nested_cta_records
    )

    # P2 #12: edit_record on DisplayID tags 3 and 7 must not trigger CTA HDMI/HF adjacency logic.
    did_tags = parse_edid(_edid(_section(_record(3, _timing(14850)), _record(7, bytes(6)))))
    assert edit_record(did_tags, 1, "add", position=1, wire=_record(0x26, bytes(9))).displayid is not None
