"""DisplayID 2.1a Appendix B and Type VII pass-through across physical extensions."""

import pytest

from edid_wizard.diagnostics import observations
from edid_wizard.format import format_displayid
from edid_wizard.layout import checksum_block, displayid_records
from edid_wizard.modifier import set_base_features
from edid_wizard.modifier.transfer import copy_resolutions, cru_file_copy
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_displayid_records import _TIMING, _document, _record, _section
from tests.test_signal_limits_checks import edid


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


def test_linux_does_not_use_mso_on_digital_edid_13():
    def legacy(*records):
        raw = _port(*records, flags=1, interface=0x80)
        return checksum_block(raw[:19] + b"\x03" + raw[20:128]) + raw[128:]

    validate_candidate(legacy("3a0292 00 28"), legacy())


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
        # Clearing pass-through leaves the original VESA record intact. Replacing that
        # record still requires offline editing even when no timing uses compression.
        inactive = profile(prior, passthrough=False)
        validate_candidate(original, inactive)
        replacement = profile("0a 0f", passthrough=False)
        validate_export(inactive, replacement)
        with pytest.raises(ValueError, match="changed DisplayID record"):
            validate_candidate(inactive, replacement)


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
