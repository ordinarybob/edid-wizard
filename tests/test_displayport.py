"""DisplayID 2.1a Appendix B and Type VII pass-through across physical extensions."""

import pytest

from edid_wizard.diagnostics import observations
from edid_wizard.format import format_displayid
from edid_wizard.layout import checksum_block
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_displayid_records import _TIMING, _document, _record, _section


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


@pytest.mark.parametrize("bits", [
    "02 00", "09 00", "00 09", "00 60", "00 80", "01 01", "01 20", "00 10", "01 00 08",
    "00 00 07 00", "00 00 11 00", "00 00 88 00", "00 00 08 10", "00 00 00 01",
])
def test_malformed_port_fields_preserve_raw_for_review(bits):
    raw = _port("3a0292 " + bits)
    doc = parse_edid(raw)
    assert doc.raw == raw and doc.displayid.parse_warnings
    assert not doc.displayid.displayport
    with pytest.raises(ValueError, match="VESA|External DisplayPort"):
        validate_draft(raw)
