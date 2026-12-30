"""Independent byte-level checks of decoding, physical selection and delivery."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.diagnostics import observations
from edid_wizard.format import (
    format_audio_block,
    format_base_features,
    format_cta_block,
    format_dtd_line,
    format_hdmi_vsdb,
    format_hf_vsdb,
)
from edid_wizard.modes import CTA_MODES
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_draft, validate_export

_DTD = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
_VII = bytes.fromhex("13 44 02 04 7f 07 17 01 57 80 2b 00 37 04 2c 00 03 80 04 00")


def _checksum(raw: bytes | bytearray) -> bytes:
    assert len(raw) <= 128
    body = bytes(raw[:127]).ljust(127, b"\0")
    return body + bytes([-sum(body) & 255])


def _raw(*extensions: bytes, revision: int = 4, count: int | None = None) -> bytes:
    base = bytearray(128)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 1e 6d")
    base[18:21] = bytes([1, revision, 128])
    base[38:54] = b"\1" * 16
    base[54:72] = _DTD
    base[72:126] = (b"\0\0\0\x10" + bytes(14)) * 3
    base[126] = len(extensions) if count is None else count
    return _checksum(base) + b"".join(extensions)


def _cta(data: bytes, flags: int = 0) -> bytes:
    return _checksum(bytes([2, 3, len(data) + 4, flags]) + data)


def _did(data: bytes, *, version: int = 0x20, product: int = 2, following: int = 0) -> bytes:
    section = bytes([version, len(data), product, following]) + data
    return _checksum(b"\x70" + section + bytes([-sum(section) & 255]))


@pytest.mark.parametrize("location", ["base", "cta", "vtb", "displayid"])
def test_reject_zero_geometry_across_delivery_paths(location):
    bad = b"\1" + bytes(17)
    damaged = bytearray(_raw())
    damaged[54:72] = bad
    raw = {
        "base": _checksum(damaged),
        "cta": _raw(_checksum(b"\x02\x03\x04\0" + bad)),
        "vtb": _raw(_checksum(b"\x10\x01\x01\0\0" + bad)),
        "displayid": _raw(_did(b"\x22\x02\x14" + bytes(20))),
    }[location]
    assert parse_edid(raw).raw == raw
    for check in (validate_candidate, validate_export):
        with pytest.raises(ValueError, match="geometry"):
            check(_raw(), raw)
    with pytest.raises(ValueError, match="geometry"):
        validate_draft(raw)


def test_changed_displayid_identity_cannot_disappear_on_decode_error():
    good = b"\x20\0\x0c" + bytes.fromhex("00 11 22 34 12 01 00 00 00 22 19 00")
    malformed = good[:6] + bytes.fromhex("be ba 01 00 00 00 7f 19 00")
    baseline = _raw(_did(good))
    candidate = _raw(_did(malformed))
    assert parse_edid(baseline).displayid.product_identity.product_code == 0x1234
    assert any("week" in warning for warning in parse_edid(candidate).parse_warnings)
    with pytest.raises(ValueError, match="week"):
        validate_candidate(baseline, candidate)
    duplicate = _raw(_did(good + good[:6] + b"\xbe\xba" + good[8:]))
    assert parse_edid(duplicate).displayid.product_identity.product_code == 0x1234
    with pytest.raises(ValueError, match="Duplicate"):
        validate_candidate(baseline, duplicate)


def test_new_displayid_420_requires_support():
    baseline = _raw(_did(b"\x22\x02\x14" + _VII))
    candidate = _raw(_did(b"\x22\x02\x14" + _VII[:3] + b"\x84" + _VII[4:]))
    assert not parse_edid(baseline).displayid.timings[0].ycbcr420
    assert parse_edid(candidate).displayid.timings[0].ycbcr420
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(baseline, candidate)


@pytest.mark.parametrize("container", ["displayid", "cta", "nested"])
@pytest.mark.parametrize("tag,flags,data,index,mask,feature", [
    (0x22, 2, _VII, 3, 128, "4:2:0"),
    (0x22, 2, _VII, None, 8, "DSC"),
    (0x23, 1, bytes([72, 73]), None, 32, "4:2:0"),
    (0x2A, 0, bytes.fromhex("03 7f07 3704 3b"), 0, 128, "4:2:0"),
])
def test_transport_claims_follow_each_timing(container, tag, flags, data, index, mask, feature):
    def document(enable):
        payload = bytearray(data)
        revision = flags
        if enable and index is None:
            revision |= mask
        elif enable:
            payload[index] |= mask
        if container == "displayid":
            return _raw(_did(bytes([tag, revision, len(payload)]) + payload))
        wire = bytes([0xE2 + len(payload), tag, revision]) + payload
        if container == "nested":
            return _raw(_did(bytes([0x81, 0, len(wire)]) + wire))
        return _raw(_cta(wire))

    original, expanded = document(False), document(True)
    if container == "displayid" and tag == 0x23:
        assert all(t.ycbcr420 for t in parse_edid(expanded).displayid.enumerated_timings)
    validate_draft(expanded)
    if container != "displayid" and feature == "DSC":
        # CTA-861.7 §7.5.17.1 reserves DSC_PT even though native DisplayID
        # exposes it. A draft may preserve it and a comparison may clear it.
        with pytest.raises(ValueError, match="DSC"):
            validate_export(original, expanded)
    else:
        validate_export(original, expanded)
    validate_candidate(expanded, original)
    with pytest.raises(ValueError, match=feature):
        validate_candidate(original, expanded)


def test_transport_cannot_move_to_another_timing_or_resolution():
    a, b = bytes.fromhex("23 21 01 48"), bytes.fromhex("23 01 01 49")
    original = _raw(_did(a + b))
    validate_candidate(original, _raw(_did(b + a)))
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(original, _raw(_did(a[:3] + b[3:] + b[:3] + a[3:])))
    vfdb = _raw(_cta(bytes.fromhex("c2 00 08")))
    expanded = _raw(_cta(bytes.fromhex("c2 80 08")))
    validate_candidate(expanded, vfdb)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(vfdb, expanded)


def test_unknown_displayid_bytes_can_be_preserved_in_place():
    original = _raw(_did(bytes.fromhex("7e 00 04 00 11 22 01")))
    changed = _raw(_did(bytes.fromhex("7e 00 04 00 11 22 02")))
    validate_candidate(original, original)
    validate_draft(changed)
    with pytest.raises(ValueError, match="DisplayID"):
        validate_candidate(original, changed)
    validate_draft(_raw(_checksum(b"\xffopaque")))


def test_extended_type_vii_retains_wire_stride_and_reports_linux_omission():
    raw = _raw(_did(b"\x22\x12\x2a" + _VII + b"\x99" + _VII + b"\x77"))
    doc = parse_edid(raw)
    assert [t.offset for t in doc.displayid.timings] == [8, 29]
    edited = mod.set_displayid_timing(doc, 1, pixel_clock_khz=145023)
    assert edited.raw[128 + 28:128 + 32] == b"\x99" + (145023 - 1).to_bytes(3, "little")
    assert edited.raw[128 + 32:128 + 50] == raw[128 + 32:128 + 50]
    validate_draft(edited.raw)
    validate_export(raw, edited.raw)
    validate_candidate(raw, raw)
    with pytest.raises(ValueError, match="58.595 Hz.*no original display range"):
        validate_candidate(raw, edited.raw)
    # Generic DRM skips the carrier. Other readers still see the changed clock.
    base = bytearray(raw[:128])
    base[24] |= 1
    base[72:90] = bytes.fromhex("00 00 00 fd 00 30 4b 1e 50 10 01 0a") + b" " * 6
    supported = _checksum(base)
    validate_candidate(supported + raw[128:], supported + edited.raw[128:])
    assert any("skips extended DisplayID Type VII" in issue for issue in observations(edited))
    mixed = parse_edid(_raw(_did(b"\x22\x02\x14" + _VII, version=0x13)))
    assert any("another DisplayID version" in warning for warning in mixed.parse_warnings)


@pytest.mark.parametrize("extension", [
    _did(b"\x22\x12\x15" + _VII + b"\x99"),
    _did(bytes.fromhex("2a 00 06 03 7f07 3704 3b")),
    _did(bytes.fromhex("23 01 01 48")),
    _cta(b"\xf6\x22\x02" + _VII),
    _cta(bytes.fromhex("c2 00 08")),
    _checksum(bytes.fromhex("10 01 00 01 00 1b 24 3f")),  # VTB with just a CVT code.
])
def test_linux_needs_one_mode_it_will_enumerate(extension):
    # The display already lacks its preferred DTD. Removing its established
    # VGA mode isolates the Linux reader check from descriptor conformance.
    base = bytearray(_raw(extension)[:128])
    base[54:72] = base[72:90]
    candidate = _checksum(base) + extension
    base[35] = 0x20  # 640x480 at 60 Hz
    raw = _checksum(base) + extension
    validate_candidate(raw, raw)
    validate_draft(candidate)
    validate_export(raw, candidate)
    with pytest.raises(ValueError, match="usable by the generic Linux DRM"):
        validate_candidate(raw, candidate)


def test_vtb_standard_list_cannot_bypass_unused_base_slots():
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    clean = _raw(_checksum(bytes.fromhex("10 01 00 00 00 00 00")))
    raw = _raw(_checksum(bytes.fromhex("10 01 00 00 01 81 00")))
    with pytest.raises(ValueError, match="eight base standard"):
        validate_draft(raw)
    # D3.3: untouched factory VTB quirk passes with advisory; introducing it still blocks.
    for report_fn, validate in (
        (validate_export_report, validate_export),
        (validate_candidate_report, validate_candidate),
    ):
        rep = report_fn(raw, raw)
        assert rep.ok and any(i.code == "vtb_link_issue" for i in rep.warnings)
        with pytest.raises(ValueError, match="eight base standard"):
            validate(clean, raw)


@pytest.mark.parametrize("payload,reason", [
    (b"\x22\x52\x64" + (_VII + bytes(5)) * 4, "20-byte units"),
    (b"\x22\x02\x14" + _VII[:3] + b"\x14" + _VII[4:], "progressive"),
    (b"\x22\x02\x14" + _VII[:4] + b"\xff\xff" + _VII[6:], "16-bit"),
])
def test_linux_misinterpretation_is_an_activation_error_only(payload, reason):
    from edid_wizard.validation import validate_candidate_report

    raw = _raw(_did(payload))
    clean = _raw()
    validate_draft(raw)
    validate_export(raw, raw)
    assert any(reason in issue for issue in observations(parse_edid(raw)))
    # D3.10: untouched factory DRM misread emits advisory; introducing it blocks activation.
    rep = validate_candidate_report(raw, raw)
    assert rep.ok and any(i.code == "existing_drm_mode_issue" and reason in i.message for i in rep.warnings)
    with pytest.raises(ValueError, match=reason):
        validate_candidate(clean, raw)


def test_linux_interlaced_fields_need_a_recognized_frame_size():
    from edid_wizard.validation import validate_candidate_report

    data = bytearray(_raw())
    data[54:72] = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 00 9e")
    standard = _checksum(data)
    validate_candidate(standard, standard)
    data[56:59] = bytes.fromhex("00 18 51")
    custom = _checksum(data)
    validate_draft(custom)
    validate_export(custom, custom)
    # D3.10: untouched factory interlaced quirk emits advisory; introducing it blocks activation.
    rep = validate_candidate_report(custom, custom)
    assert rep.ok and any(i.code == "existing_drm_mode_issue" and "field height" in i.message for i in rep.warnings)
    with pytest.raises(ValueError, match="field height"):
        validate_candidate(standard, custom)


def test_revision_limits_digital_depth_edits_and_standard_timing_aspect():
    old = parse_edid(_raw(revision=3))
    with pytest.raises(ValueError, match="EDID 1.4"):
        mod.set_base_features(old, digital_bit_depth=3)
    current = mod.set_base_features(parse_edid(_raw()), digital_bit_depth=3)
    assert current.raw[20] == 0xB0
    legacy = bytearray(_raw(revision=2))
    legacy[38:40] = b"\x81\0"
    mode = parse_edid(_checksum(legacy)).base.standard_timings[0]
    assert mode.h_active == mode.v_active == 1280
    legacy[18] = 2
    with pytest.raises(ValueError, match="Unsupported EDID"):
        validate_draft(_checksum(legacy))


def test_override_first_audio_insertion_and_file_length():
    raw = _raw(_cta(bytes.fromhex("e2 78 02 41 10")), _cta(b""), count=1)
    validate_complete_edid(raw)
    with pytest.raises(ValueError, match="HF-EEODB"):
        validate_complete_edid(raw[:256])
    with pytest.raises(ValueError, match="HF-EEODB"):
        validate_complete_edid(_raw(_cta(bytes.fromhex("41 10 e2 78 02")), _cta(b"")))
    updated = mod.add_audio_format(parse_edid(raw), 2, 6, [32, 44.1, 48], max_bitrate_kbps=640)
    assert updated.raw[126] == 1 and updated.raw[132:135] == bytes.fromhex("e2 78 02")
    assert updated.raw[131] == updated.raw[259] == 64
    validate_draft(updated.raw)


def test_cta_and_displayid_damage_does_not_redirect_edits(lg_g4):
    bad_cta = _checksum(b"\x02\x03\x01")
    doc = parse_edid(_raw(bad_cta, lg_g4.cta.raw))
    assert doc.cta_index == 2
    edited = mod.set_allm(doc, False)
    assert [i for i, (a, b) in enumerate(zip(doc.raw, edited.raw, strict=True)) if a != b] == [336, 383]
    with pytest.raises(ValueError, match="Extension 1"):
        validate_draft(edited.raw)

    first = _did(b"\x22\x02\x14" + _VII, following=1)
    last = _did(b"\x22\x02\x14" + _VII, product=0)
    validate_draft(_raw(first, last))
    with pytest.raises(ValueError, match="count"):
        validate_draft(_raw(first))
    with pytest.raises(ValueError, match="version"):
        validate_draft(_raw(first, _did(b"", version=0x13, product=0)))
    damaged = _checksum(first[:8] + b"\x80" + first[9:])
    doc = parse_edid(_raw(damaged, last))
    assert doc.displayid_index == 2 and doc.extension(1).error
    edited = mod.set_displayid_timing(doc, 0, h_active=1280)
    assert edited.raw[:256] == doc.raw[:256]
    assert edited.raw[268:270] == (1279).to_bytes(2, "little")
    with pytest.raises(ValueError, match="checksum"):
        validate_draft(edited.raw)


def test_base_revision_range_and_interlaced_presentation():
    b = bytearray(_raw())
    b[16:18] = bytes([255, 35])
    b[21:23] = bytes([0, 79])
    b[54:72] = bytes.fromhex("01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 00 94")
    b[72:90] = bytes.fromhex("00 00 00 fd 0a 28 69 1e 91 86 04 11 16 40 10 00 00 3c")
    doc = parse_edid(_checksum(b))
    info = format_base_features(doc)
    assert "Manufacture Date" not in info and info["Model Year"] == "2025"
    assert doc.base.features.aspect_ratio == pytest.approx(100 / 178)
    timing = doc.base.detailed_timings[0]
    assert timing.serrated and timing.v_sync_positive is None
    assert format_dtd_line(timing) == "1920x1080i @ 60.00 Hz field rate (30.00 frames/s)"
    limits = doc.base.display_range_limits
    assert (limits.max_v_rate_hz, limits.max_h_rate_khz, limits.max_pixel_clock_mhz) == (360, 400, 1338.75)
    updated = mod.set_display_range_limits(doc, max_pixel_clock_mhz=1400)
    assert (updated.raw[81], updated.raw[84]) == (140, 2)
    assert updated.base.display_range_limits.max_pixel_clock_mhz == 1400


def test_high_rate_codes_and_hidden_records_follow_the_same_cap():
    assert set(CTA_MODES) == {*range(1, 128), *range(193, 220)}
    for mode in CTA_MODES.values():
        fields = 2 if mode.interlaced else 1
        assert mode.refresh_hz == round(mode.pixel_clock_khz * 1000 * fields / (mode.h_total * mode.v_total))
    assert [CTA_MODES[code].width for code in (193, 209, 217)] == [5120, 7680, 10240]
    plain = _cta(bytes.fromhex("44 10 db da 76"))
    nested = _did(bytes.fromhex("81 00 02 41 3f"), version=0x13)
    doc = parse_edid(_raw(plain, nested))
    assert {m.code for m in inventory(doc).above(100)} == {63, 118, 219}
    limited = mod.cap_refresh(doc, 100)
    assert [m.code for m in inventory(limited).modes if m.code] == [16, 218]
    assert limited.raw[:128] == doc.raw[:128] and not limited.displayid.nested_cta_records
    validate_candidate(doc.raw, limited.raw)
    for extension in (_did(b"\x22\x02\x14" + _VII), _cta(b"\xf6\x22\x02" + _VII)):
        signal = inventory(parse_edid(_raw(extension))).modes[-1].signal
        assert (signal.width, signal.height, signal.pixel_clock_khz) == (1920, 1080, 148500)


def test_hdmi_3d_masks_require_support_for_each_svd_occurrence():
    # The second occurrence of VIC 16 is at global SVD position 2.
    first = _cta(bytes.fromhex("42 10 04"))
    second = _did(bytes.fromhex("81 00 02 41 10"))
    hdmi = bytes.fromhex("03 0c 00 10 00 00 00 20")

    def document(suffix):
        raw = hdmi + bytes.fromhex(suffix)
        return _raw(first, second, _cta(bytes([0x60 + len(raw)]) + raw))

    masked = document("c0 04 00 01 00 04")
    assert [s.vic_index for s in parse_edid(masked).cta.cta_3d_structures] == []
    third = parse_edid(masked).with_extension(3).cta
    assert [(s.vic_index, s.structure_type) for s in third.cta_3d_structures] == [(2, 0)]
    validate_candidate(masked, masked)
    validate_candidate(masked, document("80 01 20"))
    validate_candidate(masked, document("00 00"))
    for suffix in ("c0 04 00 01 00 02", "c0 04 00 01 00 05", "a0 02 00 01", "80 02 28 60"):
        with pytest.raises(ValueError, match="3D"):
            validate_candidate(masked, document(suffix))
    with pytest.raises(ValueError, match="3D"):
        validate_candidate(document("00 00"), document("80 00"))


def test_hdmi_profiles_latency_and_variable_refresh_sentinels(lg_g4):
    assert mod.set_hdmi_content_types(lg_g4, game=True).raw == lg_g4.raw
    legacy = bytes.fromhex("6c 03 0c 00 10 00 00 00 c8 0b 10 15 1a")
    info = format_hdmi_vsdb(parse_edid(_raw(_cta(legacy))))
    assert info["HDMI Content Type Game"] == "True"
    kinds = ("Video", "Audio", "Interlaced Video", "Interlaced Audio")
    assert [info[f"HDMI {kind} Latency (ms)"] for kind in kinds] == ["20", "30", "40", "50"]
    for prefix in ("6a d8 5d c4", "ea 79 00 00"):
        forum = bytes.fromhex(prefix + " 01 78 80 60 02")
        for low, high, expected in [(40, 0, True), (0, 120, False), (49, 144, False), (48, 100, True)]:
            doc = parse_edid(_raw(_cta(legacy + forum + bytes([low, high]))))
            assert doc.cta.hf_vsdb.vrr_enabled is expected
            assert mod.set_allm(doc, False).cta.hf_vsdb.raw_payload[7:] == bytes([0, low, high])
    info = format_hf_vsdb(lg_g4)
    assert (info["DSC Max Slices"], info["DSC Max Chunk (bytes)"]) == ("4", "6144")


def test_basic_audio_and_split_records_preserve_codec_meaning():
    for flags in (0, 64):
        doc = parse_edid(_raw(_cta(b"", flags)))
        assert format_cta_block(doc)["Basic Audio"] == str(bool(flags))
        assert not doc.cta.audio_data_block
    descriptors = bytes.fromhex("23 09 07 01 23 15 07 50 26 57 07 03 ff 7f 6f 83 4f 00 00")
    doc = parse_edid(_raw(_cta(descriptors, 64)))
    audio = format_audio_block(doc)
    assert "640 kbit/s" in audio["Audio 2"] and "44.1" in audio["Audio 2"]
    assert "flags 0x03" in audio["Audio 3"] and "kbit/s" not in audio["Audio 3"]
    assert "16ch" in audio["Audio 4"] and "16, 20, 24 bit" in audio["Audio 4"]
    assert "88.2" in audio["Audio 4"] and "176.4" in audio["Audio 4"]
    updated = mod.remove_audio_format(doc, 1)
    assert [d.raw for d in updated.cta.audio_data_block] == [d.raw for i, d in enumerate(doc.cta.audio_data_block)
                                                            if i != 1]
    validate_candidate(doc.raw, updated.raw)


def test_dynamic_hdr_and_dolby_profiles_use_version_specific_bytes(lg_g4):
    one = bytes.fromhex("e8 07 03 01 00 01 02 03 00")
    split = bytes.fromhex("e5 07 03 01 00 01 e4 07 02 03 00")
    dolby = bytes.fromhex("eb 01 46 d0 00 28 15 06 01 80 70 88")
    for data in (one, split):
        doc = parse_edid(_raw(_cta(data + dolby)))
        assert doc.cta.hdr_dynamic.supported_types == [1, 3]
        profile = doc.cta.dolby_vision_vsdb.profile
        assert profile.version == 1 and profile.dm_version == 4 and profile.supports_global_dimming
    assert lg_g4.cta.dolby_vision_vsdb.profile.version == 2
    with pytest.raises(ValueError, match="dynamic HDR"):
        validate_draft(_raw(_cta(bytes.fromhex("e4 07 03 01 00") + dolby)))


def test_displayid_identity_dispatch_and_precise_parameter_nibbles():
    identity = bytes.fromhex("00 00 0c 53 41 4d 34 12 01 00 00 00 22 19 00")
    params = bytes.fromhex("01 00 0c eb 17 74 0d 00 0f 70 08 80 78 4e 97")
    modes = bytes.fromhex("05 00 06 04 ef 3b 04 9f 3b 07 00 01 01")
    interface = bytes.fromhex("0f 00 0a a4 14 06 0a 03 00 00 00 00 00")
    raw = _raw(_did(identity + params + modes + interface, version=0x13))
    doc = parse_edid(raw)
    assert doc.displayid.product_identity.manufacturer == "SAM"
    updated = mod.set_displayid_product_identity(doc, product_code=0xBABE)
    assert updated.raw[136:141] == b"SAM\xbe\xba"
    assert updated.raw[141:128 + 5 + doc.displayid.length] == raw[141:128 + 5 + doc.displayid.length]
    with pytest.raises(ValueError, match="identity"):
        validate_candidate(raw, updated.raw)
    assert doc.displayid.interface_features.interface_type == "DisplayPort" and doc.displayid.eotf is None
    assert [t.h_active for t in doc.displayid.enumerated_timings] == [1920, 1280, 640]
    p = doc.displayid.display_params
    assert (p.gamma, p.aspect_ratio, p.color_depth, p.native_color_depth) == (2.2, 1.78, 10, 8)
    oversized = _raw(_did(b"\x01\0\x0d" + params[3:] + b"\xff", version=0x13))
    assert parse_edid(oversized).displayid.display_params is None
    with pytest.raises(ValueError, match="must contain 12 bytes"):
        validate_draft(oversized)


def test_amd_v3_variable_size_and_support_are_independent():
    original = bytes.fromhex("1a 00 00 03 01 28 90 00 00 00 00 00 00 68 01")
    for extra in range(7):
        payload = original + bytes([3] * extra)
        doc = parse_edid(_raw(_cta(bytes([0x60 + len(payload)]) + payload)))
        assert doc.cta.amd_vsdb.max_refresh_rate_hz == (3432 if extra == 6 else 360)
        assert doc.cta.amd_vsdb.freesync_supported
    disabled = parse_edid(_raw(_cta(b"\x6f" + original[:4] + b"\0" + original[5:])))
    assert not disabled.cta.amd_vsdb.freesync_supported
    with pytest.raises(ValueError, match="AMD VSDB"):
        validate_draft(_raw(_cta(b"\x6e" + original[:-1])))
