"""Cross-block color declarations, including previously unknown fields on the wire."""

import pytest

from edid_wizard._capabilities import declaration_issues
from edid_wizard.format import format_base_features, format_colorimetry, format_displayid, format_hdr
from edid_wizard.modifier import set_displayid_interface, set_displayid_parameters, set_hdr_static
from edid_wizard.modifier.goals import limit_color_depth
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_base_extensions import _declaration_source, _mutate
from tests.test_cta_records import _cta, _nested
from tests.test_displayid_records import _record, _section

_NO_LUMINANCE = b"\x00\x80" * 3
_CURVE = "a7 00 20 40 60 80 a0 c0"


def _parameters(gamma=120, levels=_NO_LUMINANCE, features=0, panel=0):
    return _record(0x21, bytes(8) + bytes([features]) + bytes(12) + levels + bytes([panel, gamma]))


def _interface(code, mask=0):
    return _record(0x26, bytes(6) + mask.to_bytes(2, "little") + bytes([1, code]))


def _reject_new(source, bad, issue):
    validate_draft(bad)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=issue):
            validate(source, bad)
    # Keeping a pre-existing fault during an unrelated edit remains possible.
    validate_candidate(bad, _mutate(bad, 16, b"\x0c"))


def test_gamma_reference_depends_on_revision_and_actual_transfer_data():
    old = _declaration_source(revision=3)
    unspecified = _mutate(old, 23, b"\xff")
    validate_export(old, unspecified)
    assert format_base_features(parse_edid(unspecified))["Gamma"] == "unspecified"
    for extension in (_cta(), _cta("e3 06 0f 01"), _nested("e3 06 04 01"), _section(_parameters(gamma=255))):
        source = _declaration_source(extension)
        _reject_new(source, _mutate(source, 23, b"\xff"), "gamma 0xFF")
    for extension in (_cta(_CURVE), _nested(_CURVE), _section(_parameters())):
        source = _declaration_source(extension)
        validate_export(source, _mutate(source, 23, b"\xff"))


def test_white_point_indices_and_extension_references():
    descriptor = bytes.fromhex("00 00 00 fb 00 02 01 50 54 78 03 0b 50 54 8c 0a 20 20")
    source = _declaration_source(_cta(), slot=descriptor)
    _reject_new(source, _mutate(source, 118, b"\x02"), "white point indices")
    with_curve = _declaration_source(_cta(_CURVE), slot=descriptor)
    for offset in (117, 122):
        _reject_new(source, _mutate(source, offset, b"\xff"), "white point .* gamma")
        validate_export(with_curve, _mutate(with_curve, offset, b"\xff"))


def test_analog_monochrome_keeps_white_but_has_no_rgb_primaries():
    source = _mutate(_declaration_source(), 20, b"\x08")
    mono = _mutate(source, 24, bytes([source[24] & ~28]) + bytes.fromhex("00 0f 0000 0000 0000 50 54"))
    for offset in range(25, 33):
        _reject_new(mono, _mutate(mono, offset, b"\x10"), "monochrome")
    digital = _mutate(mono, 20, b"\x80")
    validate_export(digital, _mutate(digital, 25, b"\x10"))


@pytest.mark.parametrize("color_first", [False, True])
@pytest.mark.parametrize("flag", ["04", "08", "0c"])
def test_ictcp_requires_pq_or_hlg_across_physical_and_nested_cta(color_first, flag):
    def document(color, gamma):
        cdb, static = "e3 05 00 " + color, "e3 06 " + gamma + " 01"
        a, b = (cdb, static) if color_first else (static, cdb)
        return _declaration_source(_cta(a), _nested(b))

    source = document("00", "03")
    _reject_new(source, document("40", "03"), "ICtCp requires PQ or HLG")
    valid = document("40", flag)
    validate_export(source, valid)
    with pytest.raises(ValueError, match="Original display does not advertise"):
        validate_candidate(source, valid)


def test_first_static_metadata_and_colorimetry_block_are_effective():
    for a, b in (("e3 06 01 01", "e3 06 04 01"), ("e3 05 80 00", "e3 05 80 80")):
        source = _declaration_source(_cta(a), _nested(b))
        swapped = _declaration_source(_cta(b), _nested(a))
        with pytest.raises(ValueError, match="first block"):
            validate_candidate(source, swapped)
    source = _declaration_source(_cta("e3 06 01 01"), _nested("e3 06 04 01 e3 05 00 00"))
    ignored = _declaration_source(_cta("e3 06 01 01"), _nested("e3 06 04 01 e3 05 00 40"))
    _reject_new(source, ignored, "ICtCp requires PQ or HLG")


@pytest.mark.parametrize("limited", ["e3 06 01 01", "e3 06 05 00"])
def test_linux_hdr_flags_follow_last_physical_then_last_embedded_record(limited):
    full = "e3 06 05 01"
    for before, after in (
        ((_cta(full + limited),), (_cta(full),)),
        ((_cta(full), _nested(limited)), (_cta(full), _nested(full))),
        ((_nested(full + limited), _cta(full)), (_nested(full + full), _cta(full))),
    ):
        source, changed = _declaration_source(*before), _declaration_source(*after)
        validate_export(source, changed)
        with pytest.raises(ValueError, match="exposed by Linux DRM"):
            validate_candidate(source, changed)
    # Changing an intermediate physical record cannot expand the last nested one.
    source = _declaration_source(_nested(full), _cta(limited))
    validate_candidate(source, _declaration_source(_nested(full), _cta(full)))


def _non_desktop_change(before, after):
    validate_export(before, after)
    with pytest.raises(ValueError, match="non-desktop"):
        validate_candidate(before, after)


def _microsoft_usage(version, flags):
    return f"75 5c12ca {version:02x} {flags:02x} 00112233445566778899aabbccddeeff"


@pytest.mark.parametrize("collection", [_cta, _nested])
def test_linux_non_desktop_microsoft_usage_before_and_after_edit(collection):
    def document(wire=""):
        return _declaration_source(collection("e3 06 01 01 " + wire))

    # drm_parse_microsoft_vsdb ignores the desktop bit before version 3.
    ordinary = document()
    for version, usage in ((1, 7), (1, 0x47), (2, 8), (2, 0x48), (3, 4), (3, 0x24)):
        _non_desktop_change(document(_microsoft_usage(version, usage)), ordinary)

    desktop = document(_microsoft_usage(3, 0x44))
    specialized = document(_microsoft_usage(3, 4))
    _non_desktop_change(desktop, specialized)
    _non_desktop_change(specialized, desktop)
    for before in (desktop, document(_microsoft_usage(4, 4)), document("65 5c12ca 03 04")):
        validate_candidate(before, ordinary)


def test_linux_non_desktop_skips_analog_and_pre_13_extensions():
    source = _declaration_source(_cta(_microsoft_usage(1, 7)))
    target = _declaration_source(_cta())
    for offset, value in ((19, b"\x02"), (20, b"\x08")):
        validate_candidate(_mutate(source, offset, value), _mutate(target, offset, value))


def test_linux_non_desktop_combines_physical_embedded_and_displayid_declarations():
    headset = _cta(_microsoft_usage(1, 7))
    # All declarations contribute. A later desktop flag cannot undo an earlier HMD.
    desktop = _nested(_microsoft_usage(3, 0x44))
    _non_desktop_change(_declaration_source(headset, desktop), _declaration_source(_cta(), desktop))
    for remaining in (_nested(_microsoft_usage(3, 4)), _section(_parameters(), product=7)):
        validate_candidate(_declaration_source(headset, remaining), _declaration_source(_cta(), remaining))


def test_linux_non_desktop_uses_first_displayid_header_and_exact_structure_version():
    def document(use, *, version=0x20, preceding=()):
        return _declaration_source(*preceding, _section(_parameters(), version=version, product=use))

    for use in (7, 8):
        _non_desktop_change(document(2), document(use))
        _non_desktop_change(document(use), document(2))
    validate_candidate(document(7), document(8))
    validate_candidate(document(2), document(4))
    validate_candidate(document(2, version=0x21), document(7, version=0x21))
    first = (_section(_record(0x81, bytes.fromhex("e3 06 01 01")), version=0x12),)
    validate_candidate(document(2, preceding=first), document(7, preceding=first))


def test_linux_non_desktop_requires_an_iterable_displayid_record():
    # __displayid_iter_next remembers the first header even when its first block is in a continuation.
    validate_candidate(_declaration_source(_section(product=2)), _declaration_source(_section(product=7)))
    # DRM treats a complete three-byte fill header as an iterable record.
    _non_desktop_change(_declaration_source(_section(bytes(121), product=2)),
                        _declaration_source(_section(bytes(121), product=7)))
    continuation = _section(_parameters(), product=0)
    _non_desktop_change(
        _declaration_source(_section(product=2, following=1), continuation),
        _declaration_source(_section(product=7, following=1), continuation),
    )


@pytest.mark.parametrize("collection", [_cta, _nested])
def test_hdr_reserved_bits_are_tracked_individually_and_preserved(collection):
    source = _declaration_source(collection("e3 06 84 81"))
    for bad in ("e3 06 44 81", "e3 06 84 41"):
        _reject_new(source, _declaration_source(collection(bad)), "Reserved HDR")
    validate_export(source, _declaration_source(collection("e3 06 04 01")))
    if collection == _cta:
        before = _declaration_source(collection("e7 06 84 81 80 00 33 ef"))
        after = set_hdr_static(parse_edid(before), eotf_pq=False)
        assert after.raw == _declaration_source(collection("e7 06 80 81 80 00 33 ef"))
        validate_export(before, after.raw)


def test_static_metadata_display_distinguishes_tone_curves_and_sparse_codes():
    doc = parse_edid(_declaration_source(_cta("e6 06 0f 01 80 00 33 e3 05 e0 81")))
    hdr = format_hdr(doc)
    assert hdr["HDR Static EOTF"] == "Traditional SDR, Traditional HDR, PQ, HLG"
    assert hdr["Max Frame Avg Luminance Code"] == "0"
    assert hdr["Max Frame Avg Luminance (cd/m²)"] == "unspecified"
    assert float(hdr["Min Luminance (cd/m²)"]) == 0.32
    color = format_colorimetry(doc)["Colorimetry"]
    assert all(term in color for term in ("BT.2020 cYCC", "P3D65", "P3DCI", "MD0"))


@pytest.mark.parametrize("params_first", [False, True])
def test_displayid_native_gamma_can_be_in_another_section(params_first):
    def document(gamma, code):
        a, b = _parameters(gamma), _interface(code)
        if not params_first:
            a, b = b, a
        return _declaration_source(_section(a, following=1), _section(b, product=0))

    source = document(255, 0x68)
    _reject_new(source, document(255, 0x67), "EOTF 7 requires a native gamma")
    validate_export(source, document(120, 0x67))
    for bad in (0x80, 0x6B):
        _reject_new(source, document(255, bad), "Reserved DisplayID color space")


def test_displayid_native_luminance_must_be_complete_and_can_be_cleared():
    doc = parse_edid(_declaration_source(_section(_parameters())))
    with pytest.raises(ValueError):
        set_displayid_parameters(doc, min_luminance=0)
    partial = set_displayid_parameters(doc, max_luminance=300)
    _reject_new(doc.raw, partial.raw, "three positive native luminance")
    full = set_displayid_parameters(partial, feature_bits=8, peak_luminance=500, min_luminance=0.125)
    assert full.raw == _declaration_source(_section(_parameters(levels=bytes.fromhex("b05c d05f 0030"), features=8)))
    validate_export(doc.raw, full.raw)
    cleared = set_displayid_parameters(full, clear_luminance=True)
    assert cleared.raw == doc.raw
    validate_export(full.raw, cleared.raw)
    for kwargs in ({"feature_bits": 8}, {"max_luminance": 300}):
        with pytest.raises(ValueError, match="clear_luminance"):
            set_displayid_parameters(full, clear_luminance=True, **kwargs)
    for flag in (8, 16, 32):
        _reject_new(doc.raw, _declaration_source(_section(_parameters(features=flag))), "luminance mode|bit 5")


def test_displayid_reserved_color_flags_cannot_replace_inherited_bits():
    source = _declaration_source(_section(_interface(0x68, 0x0100)))
    for mask in (0x0200, 0x0080):
        _reject_new(source, _declaration_source(_section(_interface(0x68, mask))), "Reserved DisplayID")


@pytest.mark.parametrize(("code", "depth"), list(enumerate((0, 6, 8, 10, 12, 16))))
def test_displayid_panel_depth_code_preserves_technology_and_differs_from_interface_mask(code, depth):
    doc = parse_edid(_declaration_source(_section(_parameters(panel=0x20))))
    updated = set_displayid_parameters(doc, native_color_depth=depth)
    assert updated.raw == _declaration_source(_section(_parameters(panel=0x20 | code)))
    assert updated.displayid.display_params.native_color_depth == (depth or None)
    assert updated.displayid.display_params.technology == 2


def test_displayid_input_limit_leaves_native_depth_and_advertised_source_unchanged():
    doc = parse_edid(_declaration_source(_section(_parameters(panel=4))))
    inputs = set_displayid_interface(doc, create=True, rgb=[6, 8, 10, 12, 14, 16])
    assert inputs.displayid.data_blocks[1].payload[0] == 0x3F
    limited = limit_color_depth(inputs, 10)
    assert limited.displayid.display_params.native_color_depth == 12
    assert limited.displayid.interface_features.rgb == (6, 8, 10)
    assert limited.displayid.data_blocks[0] == inputs.displayid.data_blocks[0]
    validate_candidate(inputs.raw, limited.raw)
    with pytest.raises(ValueError, match="native depth"):
        validate_candidate(inputs.raw, set_displayid_parameters(inputs, native_color_depth=16).raw)
    for code in (6, 7, 8, 0x30, 0x80):
        _reject_new(doc.raw, _declaration_source(_section(_parameters(panel=code))), "DisplayID")


def test_displayid_interface_and_nested_cta_use_different_p3_signals():
    embedded = _record(0x81, bytes.fromhex("e3050080 e6060401800033"))
    doc = parse_edid(_declaration_source(_section(_interface(0x69, 0x50), embedded)))
    labels = format_displayid(doc)
    assert labels["DID Color and EOTF 1"] == "DCI-P3, BT.2020 / PQ, BT.2020 / HLG"
    assert "P3D65 and P3DCI" in labels["DID CTA Record 1 Colorimetry"]
    assert labels["DID CTA Record 2 HDR Static EOTF"] == "PQ"
    assert labels["DID CTA Record 2 Min Luminance (cd/m²)"] == "0.32"


@pytest.mark.parametrize(("tag", "revision", "pos", "mask"), [
    (0x26, 0, 0, 0xC0), (0x26, 0, 1, 0xC0), (0x26, 0, 2, 0xE0), (0x26, 0, 3, 0xE0),
    (0x26, 0, 5, 0x1F), (0x25, 0, 8, 0x7F), (0x25, 1, 8, 0x7C),
])
def test_displayid_reserved_payload_bits(tag, revision, pos, mask):
    data = bytearray.fromhex("3f 3f 1f 1f 00 e0 00 00 00" if tag == 0x26 else "000000 ffff0f 00 ff 80")
    if revision:
        data[8] |= 3

    def doc(extra):
        payload = data.copy()
        payload[pos] |= extra
        return _declaration_source(_section(_record(tag, bytes(payload), revision)))

    clean = doc(0)
    assert not any("Reserved DisplayID" in msg for msg in declaration_issues(parse_edid(clean)))
    bits = [bit for bit in range(8) if mask & (1 << bit)]
    for bit in bits:
        bad = doc(1 << bit)
        _reject_new(clean, bad, f"Reserved DisplayID .*byte {pos} bit {bit}")
        validate_candidate(bad, clean)
    _reject_new(doc(1 << bits[0]), doc(1 << bits[-1]), "Reserved DisplayID")


@pytest.mark.parametrize(("flags", "rates"), [
    (0x80, (32,)), (0x40, (44.1,)), (0x20, (48,)), (0x60, (44.1, 48)),
])
def test_displayid_table_4_29_audio_rates_and_subset(flags, rates):
    # DisplayID 2.1a Appendix A, Table A-1, offset 47h.
    original = _declaration_source(_section(_record(0x26, bytes.fromhex("06 00 00 00 00 60 01 00 00"))))
    edited = set_displayid_interface(parse_edid(original), audio_flags=flags)
    assert edited.displayid.interface_features.audio_rates_khz == rates
    assert edited.displayid.data_blocks[0].payload[5] == flags
    if flags == 0x80:
        with pytest.raises(ValueError, match="interface capabilities"):
            validate_candidate(original, edited.raw)
    else:
        validate_candidate(original, edited.raw)


@pytest.mark.parametrize("restriction", ["42 10 61 e2 0f 02", "e2 0e 60", "42 10 61 e2 0e 60 e2 0f 02"])
@pytest.mark.parametrize("carrier", ["physical", "embedded", "continuation"])
def test_displayid_420_minimum_and_cta_restricted_timings(restriction, carrier):
    def source(rate, *, cta=restriction, depth=1):
        interface = _record(0x26, bytes([2, 0, 0, depth, rate, 0, 1, 0, 0]))
        if carrier == "physical":
            return _declaration_source(_cta(cta), _section(interface))
        nested = _record(0x81, bytes.fromhex(cta))
        if carrier == "continuation":
            return _declaration_source(_section(interface), _section(nested, product=0))
        return _declaration_source(_section(nested, interface))

    clean = source(0)
    assert not any("4:2:0 minimum" in message for message in declaration_issues(parse_edid(clean)))
    _reject_new(clean, source(4), "4:2:0 minimum")
    _reject_new(source(4), source(5), "4:2:0 minimum")
    validate_export(source(4), clean)
    # Removing the last restriction otherwise turns the same depth into a global offer.
    no_map = "41 10"
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(clean, source(0, cta=no_map))
    validate_candidate(clean, source(0, cta=no_map, depth=0))


@pytest.mark.parametrize("cta", ["41 61 e2 0f 00", "41 61 e2 0f 02", "41 00 e2 0f 01"])
def test_unresolved_or_empty_420_bitmaps_do_not_create_effective_modes(cta):
    interface = _record(0x26, bytes.fromhex("02 00 00 01 04 00 01 00 00"))
    source = _declaration_source(_cta(cta), _section(interface))
    assert not any("4:2:0 minimum" in msg for msg in declaration_issues(parse_edid(source)))
