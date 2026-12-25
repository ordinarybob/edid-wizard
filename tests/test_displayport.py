"""DisplayID 2.1a Appendix B and Type VII pass-through across physical extensions."""

import pytest

from edid_wizard.diagnostics import observations
from edid_wizard.editor import review_document
from edid_wizard.format import format_displayid
from edid_wizard.layout import checksum_block, displayid_records
from edid_wizard.modifier import set_base_features
from edid_wizard.modifier.transfer import copy_resolutions, cru_file_copy
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_displayid_records import _TIMING, _document, _record, _section
from tests.test_signal_limits_checks import clock, cta, edid


def _port(*values, interface=0x85, flags=9, split=False):
    mode = _record(0x22, _TIMING, flags)
    records = [_record(0x7E, bytes.fromhex(value)) for value in values]
    if split:
        raw = _document(_section(mode), _section(*records, product=0)).raw
    else:
        raw = _document(_section(mode, *records)).raw
    base = bytearray(raw[:128])
    base[20] = interface
    return checksum_block(base) + raw[128:]


def _copy_source(*values, flags):
    # A resolution copy must have a base preferred DTD as well as the DisplayID timing.
    return edid(_port(*values, flags=flags)[128:], interface=0x85)


@pytest.mark.parametrize("incoming", [(), ("3a0292 81 00 08 00",)])
@pytest.mark.parametrize("flags", [1, 9])
def test_resolution_copy_preserves_local_displayport(incoming, flags):
    source = _copy_source("3a0292 81 00 0a 0f", flags=flags)
    donor = _copy_source(*incoming, flags=flags)
    out = copy_resolutions(parse_edid(source), donor)
    assert [p.dsc_target_bpp for p in out.extension(1).decoded.displayport] == [10.9375]
    validate_candidate(source, out.raw)
    assert cru_file_copy(source, donor)[128:] == donor[128:]


@pytest.mark.parametrize("local", [(), ("3a0292 00 24", "3a0292 00 28", "3a0292 00 28", "3a0292 81 00 00 0f")])
def test_resolution_copy_distinguishes_vesa_and_other_organizations(local):
    donor = _copy_source("3a0292 81 00 0a 00", "123456 03 4a", flags=1)
    out = copy_resolutions(parse_edid(_copy_source(*local, flags=1)), donor)
    records = [r.payload for r in out.extension(1).decoded.data_blocks if r.tag == 0x7E]
    assert records == [bytes.fromhex(v) for v in (*local, "123456 03 4a")]


@pytest.mark.parametrize("local,incoming", [(8, None), (None, 4), (8, 4)])
def test_resolution_copy_keeps_only_local_unknown_vesa_revision(local, incoming):
    # DRM consumes five-byte VESA MSO records even when our parser preserves the revision as opaque.
    def profile(overlap):
        rows = [] if overlap is None else [_record(0x7E, bytes.fromhex("3a0292 00") + bytes([0x20 | overlap]), 1)]
        return edid(_section(_record(0x22, _TIMING, 1), *rows), interface=0x85)

    original, donor = profile(local), profile(incoming)
    with pytest.raises(ValueError, match="eDP multi-SST pixel overlap"):
        validate_candidate(original, donor)
    copied = copy_resolutions(parse_edid(original), donor)
    assert not copied.extension(1).decoded.displayport
    assert [r.wire for r in displayid_records(copied.extension(1).raw) if r.tag == 0x7E] == [
        r.wire for r in displayid_records(original[128:]) if r.tag == 0x7E
    ]
    validate_candidate(original, copied.raw)


@pytest.mark.parametrize("flags", [9, 10])
@pytest.mark.parametrize("interface", [0x85, 0x80])
@pytest.mark.parametrize("split", [True, False])
def test_target_required_when_port_identity_comes_from_either_file(flags, interface, split):
    def doc(*values):
        return _port(*values, flags=flags, interface=interface, split=split)

    original = doc("3a0292 81 00 09 0b")
    validate_candidate(original, original)
    for replacement in ((), ("3a0292 81 00",), ("3a0292 81 00 00 00",), ("92023a 81 00 09 0b",)):
        revised = doc(*replacement)
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="Type VII DSC pass-through"):
                check(original, revised)
    if interface == 0x85:
        assert any("Type VII DSC pass-through" in issue for issue in observations(parse_edid(doc())))
    other = doc("3a0292 81 00 09 0b", "3a0292 81 00 08 00")
    with pytest.raises(ValueError, match="Conflicting DisplayPort"):
        validate_export(original, other)


@pytest.mark.parametrize("split", [False, True])
def test_linux_edp_overlap_compares_the_last_five_byte_block(split):
    def port(*records):
        return _port(*records, flags=1, split=split)

    first, last = "3a0292 00 24", "3a0292 00 28"
    extended = last + " 09 0b"
    for original, changed in (
        (port(last), port()),
        (port(first, last), port(last, first)),
        (port(last, extended), port(extended)),
    ):
        validate_export(original, changed)
        with pytest.raises(ValueError, match="eDP multi-SST pixel overlap"):
            validate_candidate(original, changed)
    validate_candidate(port(first, last), port(last))
    validate_candidate(port(last, extended), port(last))
    validate_candidate(port("3a0292 00 08"), port())  # MSO disabled, so the overlap is ignored.


def test_review_reports_effective_stream_count_without_inventing_links():
    def advice(before, after):
        review = review_document(_port(*before, flags=1), _port(*after, flags=1))
        return [s for s in review["new_warnings"] if "multi-SST stream count" in s]

    two, four, off = "3a0292 00 20", "3a0292 00 40", "3a0292 00 00"
    longer = four + " 09 0b"
    (lost,) = advice([two], [])
    assert "from 2 to 0" in lost and "separate eDP link configuration" in lost
    assert "from 4 to 2" in advice([two, four], [two])[0]
    assert not advice([four, two], [two])
    assert not advice([two, off], [])
    assert not advice([two, longer], [two])


def test_unreadable_displayid_does_not_imply_a_stream_count_change():
    original = _port("3a0292 00 20", flags=1)
    section = bytearray(original[128:])
    section[5 + section[2]] ^= 1  # Damage the section checksum but keep the EDID checksum valid.
    damaged = original[:128] + checksum_block(section)
    assert parse_edid(damaged).extension(1).error
    for old, new in ((original, damaged), (damaged, original)):
        review = review_document(old, new)
        assert not review["can_activate"]
        assert not any("multi-SST stream count" in note for note in review["warnings"])


def test_linux_does_not_use_mso_on_digital_edid_13():
    def legacy(*records):
        raw = _port(*records, flags=1, interface=0x80)
        return checksum_block(raw[:19] + b"\x03" + raw[20:128]) + raw[128:]

    validate_candidate(legacy("3a0292 00 28"), legacy())
    current = _port("3a0292 00 20", flags=1, interface=0x80)
    earlier = legacy("3a0292 00 20")
    assert current[128:] == earlier[128:]
    review = review_document(current, earlier)
    assert any("multi-SST stream count change from 2 to 0" in note for note in review["new_warnings"])


def test_inspect_both_displayport_structures_and_preserve_unrecognized_vendor():
    raw = _port("3a0292 00 28", "123456 03 4a", "3a0292 81 00 09 0b", flags=1)
    validate_draft(raw)
    doc = parse_edid(raw)
    embedded, external = doc.displayid.displayport
    assert (embedded.interface, embedded.default_rgb, embedded.streams, embedded.overlap_pixels) == (
        "eDP", "sRGB", 2, 8,
    )
    assert embedded.dsc_target_bpp is None
    assert (external.interface, external.default_rgb, external.streams, external.overlap_pixels) == (
        "DisplayPort", "native", 1, 0,
    )
    assert external.dsc_target_bpp == 9.6875
    assert doc.displayid.data_blocks[2].payload.hex() == "123456034a"
    assert "9.6875" in format_displayid(doc)["DID DisplayPort 2"]
    validate_candidate(raw, raw)


@pytest.mark.parametrize("control, name", [("00 28", "eDP"), ("81 00", "DisplayPort")])
@pytest.mark.parametrize("fraction", ["01", "0f"])
def test_zero_integer_dsc_fraction_is_retained_without_granting_support(control, name, fraction):
    payload = f"3a0292 {control} 00 {fraction}"
    raw = _port(payload, flags=1)
    doc = parse_edid(raw)
    port, = doc.displayid.displayport
    assert port.interface == name and port.dsc_target_bpp is None
    assert doc.displayid.data_blocks[1].payload == bytes.fromhex(payload)
    issue = "Unresolved DisplayPort DSC target"
    assert any(issue in text and bytes.fromhex(payload).hex(" ") in text for text in observations(doc))
    validate_draft(raw)
    edited = set_base_features(doc, gamma=2.2).raw
    assert edited != raw and edited[128:] == raw[128:]

    changed = _port(f"3a0292 {control} 00 02", flags=1)
    duplicate = _port(payload, payload, flags=1)
    empty = _port(flags=1)
    for verify in (validate_export, validate_candidate):
        verify(raw, edited)
        verify(raw, empty)
        for before, after in ((empty, raw), (raw, changed), (raw, duplicate)):
            with pytest.raises(ValueError, match=issue):
                verify(before, after)
        with pytest.raises(ValueError, match="Type VII DSC pass-through"):
            verify(raw, _port(payload, flags=9))


@pytest.mark.parametrize("revision", [1, 2])
@pytest.mark.parametrize("control", ["00 00", "81 00"])
def test_dsc_activation_requires_the_original_compression_target(revision, control):
    def profile(pair, *, passthrough=True):
        return _port(f"3a0292 {control} {pair}", flags=revision | (8 if passthrough else 0), split=True)

    target = profile("0a 0f")
    validate_candidate(target, set_base_features(parse_edid(target), gamma=2.2).raw)
    for prior in ("", "00 00", "00 01", "0a 0e"):
        original = profile(prior)
        validate_export(original, target)
        with pytest.raises(ValueError, match="Original display does not advertise the DisplayPort DSC target"):
            validate_candidate(original, target)
        # A valid or unresolved target cannot establish ordinary support for the same timing.
        validate_candidate(original, set_base_features(parse_edid(original), gamma=2.2).raw)
        inactive = profile(prior, passthrough=False)
        validate_export(original, inactive)
        with pytest.raises(ValueError, match="only with DSC pass-through"):
            validate_candidate(original, inactive)
        replacement = profile("0a 0f", passthrough=False)
        validate_export(inactive, replacement)
        with pytest.raises(ValueError, match="changed DisplayID record"):
            validate_candidate(inactive, replacement)


@pytest.mark.parametrize("target", ["0a 0f", "00 01"])
def test_dsc_only_timing_needs_independent_support_for_the_exact_signal(target):
    port = f"3a0292 81 00 {target}"
    mixed = _copy_source(port, flags=9)
    # The ordinary base DTD matches the Type VII timing at 148500 kHz.
    validate_candidate(mixed, _copy_source(port, flags=1))

    # A DTD one clock step away does not authorize adding the matching DTD,
    # even when the original pass-through declaration remains in place.
    different = edid(mixed[128:], timings=(clock(148490),), interface=0x85)
    validate_export(different, mixed)
    with pytest.raises(ValueError, match="only with DSC pass-through"):
        validate_candidate(different, mixed)


@pytest.mark.parametrize("revision, options", [
    pytest.param(1, 0x44, id="optional-stereo"),
    pytest.param(1, 0x24, id="stereo-only"),
    pytest.param(2, 0x84, id="optional-420"),
    pytest.param(2, 0xC4, id="optional-stereo-and-420"),
])
def test_clearing_dsc_needs_independent_support_for_timing_options(revision, options):
    detail = _TIMING[:3] + bytes([options]) + _TIMING[4:]
    vendor = _record(0x7E, bytes.fromhex("3a0292 81 00 0a 0f"))
    interfaces = []
    if options & 0x80:
        # RGB 8 bpc, 4:2:0 10 bpc, minimum 74.25 MHz.
        interfaces.append(_record(0x26, bytes.fromhex("02 00 00 02 01 00 00 00 00")))
    if options & 0x60:
        interfaces.append(_record(0x27, bytes.fromhex("02 00 00")))

    def profile(flags, *extra):
        timing = _record(0x22, detail, flags)
        return edid(_section(timing, *extra, *interfaces, vendor), interface=0x85)

    # The matching 148.5 MHz base DTD establishes full-rate mono only.
    original, cleared = profile(revision | 8), profile(revision)
    validate_candidate(original, original)
    validate_export(original, cleared)
    with pytest.raises(ValueError, match="only with DSC pass-through"):
        validate_candidate(original, cleared)

    independent = _record(0x22, detail, revision)
    validate_candidate(profile(revision | 8, independent), cleared)


def test_ordinary_stereo_does_not_authorize_stereo_with_dsc_passthrough():
    vendor = _record(0x7E, bytes.fromhex("3a0292 81 00 0a 0f"))
    method = _record(0x27, bytes.fromhex("02 00 00"))
    mono = _TIMING[:3] + b"\x04" + _TIMING[4:]
    stereo = _TIMING[:3] + b"\x44" + _TIMING[4:]
    ordinary = _record(0x22, stereo, 1)

    def profile(detail):
        return edid(_section(_record(0x22, detail, 9), ordinary, method, vendor), interface=0x85)

    original, expanded = profile(mono), profile(stereo)
    validate_candidate(original, original)
    validate_export(original, expanded)
    with pytest.raises(ValueError, match="DSC pass-through"):
        validate_candidate(original, expanded)
    validate_candidate(expanded, original)


@pytest.mark.parametrize("flags, code, allowed", [
    pytest.param(0x41, 16, True, id="cta-full"),
    pytest.param(0x61, 16, True, id="cta-full-and-420"),
    pytest.param(0x21, 0x52, False, id="dmt-nominal-only"),
])
def test_clearing_dsc_at_fractional_clock_depends_on_type_viii_family(flags, code, allowed):
    # CTA VIC 16 includes 148352 kHz and 148500 kHz. DMT 52h and the base DTD supply only 148500 kHz.
    options = 0x84 if flags & 0x20 else 0x04
    detail = (148352 - 1).to_bytes(3, "little") + bytes([options]) + _TIMING[4:]
    independent = _record(0x23, bytes([code]), flags)
    interface = _record(0x26, bytes.fromhex("02 00 00 02 01 00 00 00 00"))
    vendor = _record(0x7E, bytes.fromhex("3a0292 81 00 0a 0f"))

    def profile(revision):
        timing = _record(0x22, detail, revision)
        return edid(_section(timing, independent, interface, vendor), interface=0x85)

    original, cleared = profile(0x0A), profile(0x02)
    validate_candidate(original, original)
    validate_export(original, cleared)
    if allowed:
        validate_candidate(original, cleared)
    else:
        with pytest.raises(ValueError, match="DSC pass-through"):
            validate_candidate(original, cleared)


@pytest.mark.parametrize("alternative", ["420-only", "stereo-only"])
def test_other_limited_declarations_do_not_remove_dsc_restriction(alternative):
    vendor = _record(0x7E, bytes.fromhex("3a0292 81 00 0a 0f"))
    stereo = _TIMING[:3] + b"\x24" + _TIMING[4:]

    def profile(flags):
        timing = _record(0x22, _TIMING, flags)
        if alternative == "420-only":
            blocks = cta("e2 0e 10"), _section(timing, vendor)
        else:
            blocks = (_section(timing, _record(0x22, stereo, 1), vendor),)
        return edid(*blocks, timings=(clock(148490),), interface=0x85)

    original, cleared = profile(9), profile(1)
    validate_candidate(original, original)
    validate_export(original, cleared)
    with pytest.raises(ValueError, match="only with DSC pass-through"):
        validate_candidate(original, cleared)


@pytest.mark.parametrize("bits", [
    "02 00", "09 00", "00 09", "00 60", "00 80", "01 01", "01 20", "00 10", "01 00 08",
    "00 00 07 00", "00 00 11 00", "00 00 88 00", "00 00 08 10", "00 00 00 10",
])
def test_malformed_port_fields_preserve_raw_for_review(bits):
    raw = _port("3a0292 " + bits)
    doc = parse_edid(raw)
    assert doc.raw == raw and doc.displayid.parse_warnings
    assert not doc.displayid.displayport
    with pytest.raises(ValueError, match="VESA|External DisplayPort"):
        validate_draft(raw)
