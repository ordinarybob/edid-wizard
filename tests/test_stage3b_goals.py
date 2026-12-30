"""Stage 3B Lane 1 tests: nominal caps, depth restrictions, VRR goals, and timing planning."""

from __future__ import annotations

import pytest

from edid_wizard.layout import ExtensionSpaceError, checksum_block, cta_records, encode_cta, encode_displayid
from edid_wizard.modifier.base import set_established_timings
from edid_wizard.modifier.goals import cap_refresh, limit_color_depth, set_vrr_goal
from edid_wizard.modifier.program import PlannedTiming, plan_timing, program_timing
from edid_wizard.parser import parse_edid
from edid_wizard.parser._cta_aux import HDR10_PREFIX, OUI_UWA
from edid_wizard.parser.cta import AMD_DRM_MAX_LENGTH, OUI_DOLBY
from edid_wizard.signals import inventory
from edid_wizard.validation import displayid_rb3_rates, validate_candidate, validate_export
from tests.test_goals import _cta, _did, _document
from tests.test_signal_limits_checks import FULL_HD, edid, limits

_DTD_1440P144 = bytes.fromhex("76 e2 00 50 a0 a0 55 50 08 20 35 00 55 50 21 00 00 1a")
_DTD_1080P5994 = bytes.fromhex("f3 39 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
_DTD_1080P60_BORDER = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 08 00 1e")
_DTD_720P60 = bytes.fromhex("01 1d 00 72 51 d0 1e 20 6e 28 55 00 08 22 21 00 00 1e")
_FORUM_9B_MODE_REL = encode_cta(3, bytes.fromhex("d85dc4 01 78 80 60 00 28"))


def _filler_vsdbs(total_bytes: int) -> list[bytes]:
    chunks: list[bytes] = []
    remaining = total_bytes
    idx = 0
    while remaining > 0:
        wire_len = min(32, remaining)
        if remaining - wire_len in (1, 2, 3):
            wire_len -= 4
        payload_len = wire_len - 1
        chunks.append(encode_cta(3, bytes([0x01, 0x02, idx]) + bytes(payload_len - 3)))
        remaining -= wire_len
        idx += 1
    return chunks


def _dp_edid(*extensions: bytes, low: int = 48, high: int = 144, timings: tuple[bytes, ...] = (FULL_HD,)):
    span = limits(low=low, high=high, h_low=15, h_high=240, mhz=650, support=1)
    return parse_edid(edid(*extensions, timings=timings, span=span, revision=4, continuous=True, interface=0x85))


def test_cap_refresh_nominal_keeps_cvt_rb3_and_adaptive_sync(lg_g4):
    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 8f 03 7f07 3704 a4"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 a4 00 00"))
    source = _document(lg_g4, _did(rb3, adaptive), modern=True)

    nom = cap_refresh(source, 144)
    assert 144 in displayid_rb3_rates(inventory(nom))
    assert 165 not in displayid_rb3_rates(inventory(nom))
    assert [(r.min_hz, r.max_hz) for r in nom.displayid.adaptive_sync] == [(48, 144)]
    validate_candidate(source.raw, nom.raw)

    strict = cap_refresh(source, 144, strict=True)
    assert not displayid_rb3_rates(inventory(strict))
    assert not strict.displayid.adaptive_sync
    validate_candidate(source.raw, strict.raw)


def test_cap_refresh_nominal_keeps_dmt_60_and_dp_vrr():
    source = set_established_timings(_dp_edid(), ["800x600@60"])
    nom = cap_refresh(source, 60)
    assert any(m.signal.width == 800 and m.signal.height == 600 and m.signal.hz > 60.3 for m in inventory(nom).modes)
    assert bool(nom.raw[24] & 1)
    assert nom.base.display_range_limits.max_v_rate_hz == 60
    validate_candidate(source.raw, nom.raw)

    strict = cap_refresh(source, 60, strict=True)
    assert not any(m.signal.width == 800 and m.signal.height == 600 for m in inventory(strict).modes)
    assert not (strict.raw[24] & 1)


def test_cap_refresh_cvt_nominal_vs_strict_names_clock_and_limit():
    # EDID 1.4 CVT descriptor: 600 - 0.25 = 599.75 MHz; floors to 590 MHz when disabling inference.
    cvt_span = bytes([0, 0, 0, 0xFD, 0, 48, 120, 15, 170, 60, 4, 0x11, 0x04, 0xF0, 0xC0, 0x38, 0x00, 0x3C])
    # CTA VIC 97 = 3840x2160@60 at 594 MHz (> 590 MHz floored limit, <= 599.75 MHz CVT limit).
    source = parse_edid(
        edid(_cta(encode_cta(2, bytes([97]))), timings=(FULL_HD,), span=cvt_span, revision=4, continuous=True)
    )
    nom = cap_refresh(source, 60)
    assert bool(nom.raw[24] & 1)
    validate_candidate(source.raw, nom.raw)

    with pytest.raises(ValueError, match=r"599\.75.*590(?:\.0)? MHz.*594\.000 MHz"):
        cap_refresh(source, 60, strict=True)


def test_limit_color_depth_allows_hdr10_plus_hdr_vivid_and_microsoft_vsdb():
    hdr10 = encode_cta(7, HDR10_PREFIX + b"\x01")
    vivid = encode_cta(7, b"\x01" + OUI_UWA + b"\x01")
    ms_vsdb = encode_cta(3, b"\x5c\x12\xca\x01" + bytes(17))
    source = parse_edid(edid(_cta(hdr10, vivid, ms_vsdb), revision=4, interface=0xA0))

    result = limit_color_depth(source, 8)
    assert result.base.features.video_input.bit_depth == 8
    wires = [r.wire for r in cta_records(result.cta.raw)]
    assert wires == [hdr10, vivid, ms_vsdb]
    validate_candidate(source.raw, result.raw)


def test_limit_color_depth_dolby_messages_and_unknown_context(lg_g4):
    with pytest.raises(ValueError) as exc_info:
        limit_color_depth(lg_g4, 10)
    msg = str(exc_info.value)
    assert "remove_dolby_vision" not in msg
    assert "max_bpc" not in msg
    assert "Remove Dolby Vision from this EDID" in msg
    assert "12-bit" in msg
    assert "HDR10" in msg and "HLG" in msg

    malformed_dv = encode_cta(7, b"\x01" + OUI_DOLBY + bytes(5))
    bad_dv_doc = parse_edid(edid(_cta(malformed_dv), revision=4, interface=0xA0))
    with pytest.raises(ValueError) as bad_info:
        limit_color_depth(bad_dv_doc, 12)
    bad_msg = str(bad_info.value)
    assert "malformed Dolby Vision" in bad_msg
    assert "remove_dolby_vision" not in bad_msg
    assert "Remove Dolby Vision from this EDID" in bad_msg

    vendor_did = _did(encode_displayid(0x7E, 0, b"\x01\x02\x03\x04"))
    with pytest.raises(ValueError, match=r"DisplayID \(extension 1\).*record 1.*0x7E.*03-02-01"):
        limit_color_depth(_document(lg_g4, vendor_did), 8, remove_dolby_vision=True)

    iface = encode_displayid(0x26, 0, bytes.fromhex("0c 00 00 00 00 00 00 00 00"))
    with pytest.raises(ValueError, match=r"RGB.*10 bpc.*12 bpc.*Choose at least 10 bpc"):
        limit_color_depth(_document(lg_g4, _did(iface)), 8, remove_dolby_vision=True)

    reserved_iface = encode_displayid(0x26, 0, bytes.fromhex("80 00 00 00 00 00 00 00 00"))
    with pytest.raises(ValueError, match=r"Reserved DisplayID interface depth bits.*RGB"):
        limit_color_depth(_document(lg_g4, _did(reserved_iface)), 8, remove_dolby_vision=True)


def test_limit_color_depth_sets_undefined_edid14_base_depth_at_8bpc():
    source = parse_edid(edid(revision=4, interface=0x80))
    assert source.base.features.video_input.bit_depth == 0
    result = limit_color_depth(source, 8)
    assert result.base.features.video_input.bit_depth == 8
    validate_candidate(source.raw, result.raw)


def test_limit_color_depth_blocks_dropping_required_dsc_422():
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    forum = encode_cta(3, bytes.fromhex("d85dc4 01 78 80 20 00 00 00 83 25 3f"))
    vdb = encode_cta(2, bytes([199]))  # 8K60 requiring DSC 4:2:2 on FRL 2.
    source = parse_edid(edid(_cta(vdb, hdmi, forum, flags=0x30), revision=4, interface=0xB0))
    with pytest.raises(ValueError, match=r"CTA YCbCr 4:2:2.*DSC 4:2:2.*cap the refresh rate first"):
        limit_color_depth(source, 10)


def test_set_vrr_goal_allows_sub_100_fractional_mode_relative():
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    source = parse_edid(edid(_cta(hdmi, _FORUM_9B_MODE_REL), timings=(_DTD_1080P5994,), revision=4))
    result = set_vrr_goal(source, 48, 60)
    assert result.cta.hf_vsdb.vrr_min_hz == 48
    assert result.cta.hf_vsdb.vrr_max_hz == 0
    validate_candidate(source.raw, result.raw)


def test_set_vrr_goal_warns_sub_100_rates_and_chains_cap_refresh_first(lg_g4):
    with pytest.raises(ValueError, match=r"60 Hz.*70 Hz.*120 Hz.*144 Hz.*drops the VRR ceiling to 70 Hz"):
        set_vrr_goal(lg_g4, 48, 90)

    dp = _dp_edid(timings=(_DTD_1440P144, FULL_HD))
    narrowed = set_vrr_goal(dp, 48, 120, cap_refresh_first=True)
    assert narrowed.base.display_range_limits.min_v_rate_hz == 48
    assert narrowed.base.display_range_limits.max_v_rate_hz == 120
    assert not inventory(narrowed).above(120)
    validate_candidate(dp.raw, narrowed.raw)


def test_set_vrr_goal_dp_edid14_min_60_allows_inferred_59_modes():
    dp = _dp_edid(timings=(FULL_HD,))
    result = set_vrr_goal(dp, 60, 144)
    assert result.base.display_range_limits.min_v_rate_hz == 60
    assert result.base.display_range_limits.max_v_rate_hz == 144
    validate_candidate(dp.raw, result.raw)

    with_vga = set_established_timings(dp, ["640x480@60"])
    with pytest.raises(ValueError, match=r"640×480p 59\.940 Hz"):
        set_vrr_goal(with_vga, 60, 144)


def test_tight_cta_9_byte_hf_vsdb_and_vfdb_split_error(lg_g4):
    # Fill CTA to exactly 123 data+descriptor bytes around HDMI VSDB + 9-byte mode-relative HF-VSDB.
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    chunks = _filler_vsdbs(123 - len(hdmi) - len(_FORUM_9B_MODE_REL))
    did_143 = lg_g4.extension(3).raw
    tight = parse_edid(edid(_cta(hdmi, *chunks, _FORUM_9B_MODE_REL), did_143, timings=(FULL_HD,), revision=4))
    updated = set_vrr_goal(tight, 48, 144)
    assert len(updated.cta.hf_vsdb.raw_payload) == 9
    assert updated.cta.hf_vsdb.vrr_min_hz == 48
    assert updated.cta.hf_vsdb.vrr_max_hz == 0
    validate_candidate(tight.raw, updated.raw)

    # Leave exactly 1 free byte in CTA with a shared 50/60/100/120 Hz VFDB (grows by +2 bytes on cap 100).
    vfdb = bytes.fromhex("c3 c1 88 86")
    fillers = _filler_vsdbs(123 - 1 - len(vfdb))
    tight_vfdb = parse_edid(edid(_cta(vfdb, *fillers), timings=(FULL_HD,), revision=4))
    with pytest.raises(ExtensionSpaceError, match=r"VFDB.*RID 8.*\+2 byte"):
        cap_refresh(tight_vfdb, 100)


def test_cap_refresh_slot0_promotion_skips_bordered_and_synthesizes():
    # (a) First CTA DTD is bordered; second is borderless -> promote second.
    with_cta_dtds = parse_edid(
        edid(_cta(dtds=[_DTD_1080P60_BORDER, _DTD_720P60]), timings=(_DTD_1440P144,), revision=4)
    )
    promoted = cap_refresh(with_cta_dtds, 60)
    assert promoted.base.raw[54:72] == _DTD_720P60
    assert promoted.cta.detailed_timings[0].h_border == 8
    validate_candidate(with_cta_dtds.raw, promoted.raw)

    # (b) No CTA DTD, surviving CTA VIC 16 -> synthesize base slot-0 DTD.
    vic_only = parse_edid(edid(_cta(encode_cta(2, bytes([16]))), timings=(_DTD_1440P144,), revision=4))
    synth_vic = cap_refresh(vic_only, 60)
    assert synth_vic.base.detailed_timings[0].h_active == 1920
    assert synth_vic.base.detailed_timings[0].v_active == 1080
    validate_export(vic_only.raw, synth_vic.raw)

    # (c) No CTA DTD, surviving DisplayID Type I 1920x1080@60 -> synthesize base slot-0 DTD.
    did1 = _did(
        encode_displayid(3, 0, bytes.fromhex("013a00 00 7f07 1701 5780 2b00 3704 2c00 0380 0400")),
        version=0x13,
    )
    did_only = parse_edid(edid(did1, timings=(_DTD_1440P144,), revision=4))
    synth_did = cap_refresh(did_only, 60)
    assert synth_did.base.detailed_timings[0].h_active == 1920
    validate_export(did_only.raw, synth_did.raw)


def test_plan_timing_auto_target_and_method_and_rb3(lg_g4):
    # Full-base 4K HDMI 2.1 OLED (with existing DisplayID 2.0): 4K120 lands in Type VII without creating a block.
    with_did2 = _document(lg_g4, lg_g4.extension(2).raw, _did(version=0x20))
    plan_4k = plan_timing(with_did2, 3840, 2160, 120, method="auto", target="auto")
    assert isinstance(plan_4k, PlannedTiming)
    assert plan_4k.target == "displayid" and plan_4k.kind == 7 and not plan_4k.created_displayid

    # Full-base with free CTA room: 1080p60 skips full base and lands in CTA.
    full_base_cta = parse_edid(
        edid(_cta(), timings=(FULL_HD, FULL_HD, FULL_HD, FULL_HD), revision=4)
    )
    plan_1080 = plan_timing(full_base_cta, 1920, 1080, 60, method="auto", target="auto")
    assert plan_1080.target == "cta" and plan_1080.kind == 0

    no_did_base = bytearray(lg_g4.base.raw)
    no_did_base[126] = 1
    no_did = parse_edid(checksum_block(no_did_base) + lg_g4.extension(2).raw)
    plan_new = plan_timing(no_did, 3840, 2160, 120, method="auto", target="auto")
    assert plan_new.target == "displayid" and plan_new.kind == 7 and plan_new.created_displayid
    assert any("DisplayID 2.0" in note for note in plan_new.auto_notes)
    applied = program_timing(no_did, 3840, 2160, 120, method="auto", target="auto")
    assert applied.displayid is not None and applied.displayid.version_major == 2

    # LG G4 base and CTA are full, while its DisplayID 1.2 block has room for a Type I timing.
    plan_lg = plan_timing(lg_g4, 3840, 2160, 120, method="auto", target="auto")
    assert plan_lg.target == "displayid" and plan_lg.kind == 1 and not plan_lg.created_displayid

    with pytest.raises(ValueError, match="empty descriptor slot"):
        program_timing(lg_g4, 1920, 1080, 60, target="base")

    # 600 MHz TMDS/DP picks cvt-rb2 on DisplayID 2.0 (base DTD skips cvt-rb2 due to v_front_porch=89 > 63).
    dp_600 = parse_edid(edid(
        _did(version=0x20),
        span=limits(low=48, high=144, h_low=15, h_high=240, mhz=600, support=1),
        revision=4,
    ))
    plan_600 = plan_timing(dp_600, 2560, 1440, 144, method="auto", target="displayid")
    assert plan_600.method == "cvt-rb2"

    # DisplayID 1.x timing range with min_h_blank=160 skips cvt-rb2 (80 px) and selects cvt-rb (160 px).
    did_range = encode_displayid(9, 0, bytes.fromhex("000000 ffff0f 10 ff a000 30 90 1000 60"))
    did1_doc = _document(lg_g4, _did(did_range, version=0x13), modern=True)
    plan_hblank = plan_timing(did1_doc, 2560, 1440, 144, method="auto", target="displayid")
    assert plan_hblank.method == "cvt-rb"

    # Interlaced method="auto" avoids cvt-rb2 and cvt-rb3.
    plan_i = plan_timing(dp_600, 1920, 1080, 60, method="auto", target="base", interlaced=True)
    assert plan_i.method not in ("cvt-rb2", "cvt-rb3")

    # CVT-RB3 timing on DisplayID 2.x registers in displayid_rb3_rates().
    did2_doc = _document(lg_g4, _did(version=0x20), modern=True)
    rb3_doc = program_timing(did2_doc, 2560, 1440, 144, method="cvt-rb3", target="displayid")
    assert 144 in displayid_rb3_rates(inventory(rb3_doc))


def test_program_timing_error_hygiene(lg_g4):
    with pytest.raises(ValueError, match=r"YCbCr 4:2:0.*DisplayID 2\.x.*CTA 4:2:0"):
        program_timing(lg_g4, 3840, 2160, 120, target="base", ycbcr420=True)
    with pytest.raises(ValueError, match=r"native list order"):
        program_timing(lg_g4, 1920, 1080, 60, target="base", preferred=True)
    for bad_kwargs, leaked in (
        ({"create": "yes"}, "create"),
        ({"target": "displayid", "stereo_mode": 1}, "stereo_mode"),
    ):
        with pytest.raises(ValueError) as exc_info:
            program_timing(lg_g4, 1920, 1080, 60, **bad_kwargs)
        assert leaked not in str(exc_info.value)


def test_goals_tolerate_dual_amd_and_dsc_selector_8():
    amd_v1 = encode_cta(3, bytes.fromhex("1a0000 01 03 30 90 00"))
    amd_v3 = encode_cta(3, bytes.fromhex("1a0000 03 03 30 78 00 0000000000 7800"))
    hdmi = encode_cta(3, bytes.fromhex("030c00 1000 00 44"))
    # DSC slice selector 8 (unmodeled in parser/cta.py DSC_SLICES).
    forum_sel8 = encode_cta(3, bytes.fromhex("d85dc4 01 78 80 60 00 28 90 83 68 3f"))
    source = parse_edid(edid(_cta(hdmi, forum_sel8, amd_v1, amd_v3), timings=(FULL_HD,), revision=4))
    capped = cap_refresh(source, 120)
    assert capped.cta.hf_vsdb.vrr_max_hz <= 120
    assert limit_color_depth(source, 10).raw


def test_goals_error_message_hygiene(lg_g4):
    with pytest.raises(ValueError) as cap_err:
        cap_refresh(lg_g4, 0)
    assert "max_hz" not in str(cap_err.value)

    with pytest.raises(ValueError) as vrr_err:
        set_vrr_goal(lg_g4, 40, 0)
    assert "(0, 0)" not in str(vrr_err.value)

    narrowed = set_vrr_goal(lg_g4, 48, 120)
    with pytest.raises(ValueError) as low_err:
        set_vrr_goal(narrowed, 40, 120)
    assert "below" in str(low_err.value) and "exceeds" not in str(low_err.value)

    rb3 = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77 03 7f07 3704 63"))
    adaptive = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00"))
    with pytest.raises(ValueError, match=r"available CVT-RB3 rates: 100 Hz, 120 Hz"):
        set_vrr_goal(_document(lg_g4, _did(rb3, adaptive), modern=True), 48, 110)

    overlong_amd = encode_cta(3, bytes.fromhex("1a0000 03 03 30 78") + bytes(AMD_DRM_MAX_LENGTH))
    overlong_doc = parse_edid(edid(_cta(overlong_amd), timings=(FULL_HD,), revision=4))
    with pytest.raises(ValueError, match=str(AMD_DRM_MAX_LENGTH)):
        set_vrr_goal(overlong_doc, 48, 100)


def test_step4b_program_refresh_and_vrr_regressions():
    from edid_wizard.modifier._adaptive import _block_can_grow_one
    from edid_wizard.modifier._refresh import _synthesize_slot0_dtd, _try_encode_signal_as_dtd
    from edid_wizard.signals import Mode, Signal

    # P0 #1: target="auto" finds space inside an existing DisplayID 2.0 block (raw[2] == 121).
    t7_rec = encode_displayid(0x22, 0, bytes.fromhex("13 44 02 00 7f 07 17 01 57 80 2b 00 37 04 2c 00 03 80 04 00"))
    did2_body = bytes([0x20, 121, 2, 0]) + t7_rec.ljust(121, b"\0")
    did2 = checksum_block((b"\x70" + did2_body + bytes([-sum(did2_body) & 255])).ljust(128, b"\0"))
    full_base = edid(did2, timings=(FULL_HD, FULL_HD, FULL_HD, FULL_HD), revision=4)
    planned = plan_timing(parse_edid(full_base), 2560, 1440, 120, method="auto", target="auto")
    assert planned.target == "displayid" and planned.created_displayid is False

    # P1 #9: optional DisplayID ycbcr420=True still checks full-rate RGB link budget.
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44"))  # 340 MHz TMDS max
    hdmi_did = parse_edid(edid(_cta(hdmi), did2, timings=(FULL_HD, FULL_HD, FULL_HD, FULL_HD), revision=4))
    plan_rgb = plan_timing(hdmi_did, 3840, 2160, 60, target="displayid", ycbcr420=True)
    assert any("HDMI link budget" in msg for msg in plan_rgb.constraint_issues)

    # P0 #3a: interlaced DTD synthesis halves v_fp/v_sw.
    sig_i = Signal(1920, 1080, 50.0, True, 72000, 2304, 1250, None, (48, 44, 46, 10, 1, 1))
    dtd_i = _try_encode_signal_as_dtd(sig_i)
    assert dtd_i is not None
    v_fp_i = (dtd_i[10] >> 4) | (((dtd_i[11] >> 2) & 3) << 4)
    v_sw_i = (dtd_i[10] & 0x0F) | ((dtd_i[11] & 3) << 4)
    assert v_fp_i == 23 and v_sw_i == 5

    # P0 #3b & #3c: slot-0 synthesis excludes 4:2:0-only and 10 kHz-rounded clock over cap.
    sig_420 = Signal(3840, 2160, 60.0, False, 594000, 4400, 2250, None, (176, 88, 8, 10, 1, 1))
    inv_420 = inventory(parse_edid(edid(timings=(FULL_HD,), revision=4)))
    inv_only = type(inv_420)(
        modes=(Mode(1, "CTA 4:2:0 only", 0, 0, sig_420, 97),),
        unresolved=(),
    )
    assert _synthesize_slot0_dtd(inv_only, set(), 60, nominal=True) is None

    sig_round = Signal(600, 480, 59.99857, False, 19268, 641, 501, None, (8, 16, 4, 4, 1, 1))
    inv_round = type(inv_420)(
        modes=(Mode(1, "DisplayID 22", 0, 0, sig_round),),
        unresolved=(),
    )
    assert _synthesize_slot0_dtd(inv_round, set(), 60, nominal=False) is None

    # P1 #5: _block_can_grow_one uses parsed wire length on DisplayID 2.0 nested 0x81.
    nested_body = bytes([0x20, 121, 2, 0]) + encode_displayid(0x81, 0, _FORUM_9B_MODE_REL).ljust(121, b"\0")
    nested_did_raw = checksum_block((b"\x70" + nested_body + bytes([-sum(nested_body) & 255])).ljust(128, b"\0"))
    nested_did = parse_edid(edid(nested_did_raw, revision=4))
    assert _block_can_grow_one(nested_did, 1, parent_len=len(_FORUM_9B_MODE_REL)) is True

    # P1 #6b: set_vrr_goal(..., 48, 144, cap_refresh_first=True) on 165 Hz + 143.988 Hz HDMI sink.
    hdmi_600 = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 78"))
    dtd_165 = bytes.fromhex("05 91") + FULL_HD[2:]  # 1920x1080 @ 165.000 Hz (371.25 MHz)
    dtd_143988 = bytes.fromhex("76 e2 00 50 a0 a0 55 50 08 20 35 00 55 50 21 00 00 1a")  # 2560x1440 @ 143.999 Hz
    hf_165 = encode_cta(3, bytes.fromhex("d85dc4 01 78 80 60 00 28 a5"))
    hdmi_165 = parse_edid(edid(_cta(hdmi_600, hf_165), timings=(dtd_143988, dtd_165), revision=4))
    capped = set_vrr_goal(hdmi_165, 48, 144, cap_refresh_first=True)
    assert capped.cta.hf_vsdb.vrr_max_hz == 144
