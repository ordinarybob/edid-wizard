"""Timing transfers must not import the source display's usage or identifier."""

import pytest

from edid_wizard.interchange import copy_indexed_extensions, copy_resolutions
from edid_wizard.modifier import copy_extension
from edid_wizard.parser import parse_edid
from tests.test_cru_interchange_parity import _cta, _edid, _nested, _reg
from tests.test_cta_vesa import DEVICE

_LOCAL = "75 5c12ca 03 44 00112233445566778899aabbccddeeff"
_OTHER = "75 5c12ca 03 44 ffeeddccbbaa99887766554433221100"
_HEADSET = "75 5c12ca 01 07 102132435465768798a9bacbdcedfe0f"


def _copy(method: str, local: bytes, incoming: bytes) -> bytes:
    target = _edid(local)
    if method == "indexed":
        data, indices = copy_indexed_extensions(target, _reg(1, incoming))
        assert indices == (1,)
        return data
    if method == "extension":
        return copy_extension(parse_edid(target), _edid(incoming), 1, index=1).raw
    return copy_resolutions(parse_edid(target), _edid(incoming)).raw


@pytest.mark.parametrize("method", ["resolutions", "extension", "indexed"])
@pytest.mark.parametrize("carrier", [_cta, _nested], ids=["physical", "embedded"])
def test_timing_transfer_keeps_the_complete_local_microsoft_record(method, carrier):
    local = carrier("41 04 " + _LOCAL)
    expected = _edid(carrier("41 10 " + _LOCAL))
    # A different identifier matters even with the same usage and desktop flag.
    for source in (_OTHER, _HEADSET, _HEADSET.replace("01 07", "02 08")):
        assert _copy(method, local, carrier("41 10 " + source)) == expected


@pytest.mark.parametrize("method", ["resolutions", "extension", "indexed"])
@pytest.mark.parametrize("carrier", [_cta, _nested], ids=["physical", "embedded"])
def test_timing_transfer_never_creates_or_loses_microsoft_usage(method, carrier):
    donor = carrier("41 10 " + _HEADSET)
    assert _copy(method, carrier("41 04"), donor) == _edid(carrier("41 10"))
    with pytest.raises(ValueError, match="Microsoft display usage"):
        _copy(method, carrier("41 04 " + _LOCAL), carrier("41 10"))


def test_microsoft_usage_is_kept_separate_across_carriers():
    direct = _cta("41 04 " + _LOCAL)
    nested = _nested("41 10 " + _HEADSET)
    target = parse_edid(_edid(direct, nested))
    source = _edid(_cta("41 13 " + _OTHER), _nested("41 1f " + _OTHER))
    first = _cta("41 13 " + _LOCAL)
    second = _nested("41 1f " + _HEADSET)
    assert copy_resolutions(target, source).raw == _edid(first, second)
    reordered = _edid(_nested("41 1f " + _OTHER), _cta("41 13 " + _OTHER))
    assert copy_resolutions(target, reordered).raw == _edid(second, first)
    assert copy_extension(target, source, 2, index=2).raw == _edid(direct, second)
    with pytest.raises(ValueError, match="Microsoft display usage"):
        copy_resolutions(target, _edid(first))


def test_microsoft_usage_cannot_move_between_direct_and_embedded_cta():
    target = parse_edid(_edid(_cta("41 04 " + _LOCAL)))
    with pytest.raises(ValueError, match="Microsoft display usage"):
        copy_resolutions(target, _edid(_nested("41 10 " + _OTHER)))


def test_appending_a_microsoft_declaration_does_not_copy_a_foreign_identifier():
    source = _edid(_cta("41 10 " + _OTHER))
    assert copy_extension(parse_edid(_edid()), source, 1).raw == _edid(_cta("41 10"))
    # Unknown versions and lengths remain opaque.
    for opaque in (_OTHER.replace("03 44", "04 44"), "65 5c12ca 03 44"):
        data = _cta("41 10 " + opaque)
        assert _copy("resolutions", _cta("41 04"), data) == _edid(data)


@pytest.mark.parametrize(("direct", "nested", "donor"), [
    ("65 03 0c 00 10 00", "65 03 0c 00 20 00", "65 03 0c 00 30 00"),
    (DEVICE, DEVICE[:-2] + "47", DEVICE[:-2] + "27"),
    ("eb 21 00 0c 03 00 4c6f63616c 00", "eb 21 00 0c 03 00 50616e656c 00", "eb 21 00 0c 03 00 4f74686572 00"),
    ("e7 08 {vic} 81 80 02 68 01", "e7 08 {vic} 81 40 01 b4 00", "e7 08 {vic} 81 c0 03 1c 02"),
], ids=["cec", "device", "product", "image-size"])
def test_local_cta_fields_follow_their_carrier_when_donor_order_changes(direct, nested, donor):
    first = _cta("41 04 " + direct.format(vic="04"))
    second = _nested("41 10 " + nested.format(vic="10"))
    source = _edid(_nested("41 1f " + donor.format(vic="1f")), _cta("41 13 " + donor.format(vic="13")))
    # Native resolution keeps the new timing reference but uses the local physical size.
    expected = _edid(_nested("41 1f " + nested.format(vic="1f")), _cta("41 13 " + direct.format(vic="13")))
    assert copy_resolutions(parse_edid(_edid(first, second)), source).raw == expected

    with pytest.raises(ValueError, match="physical address|destination CTA"):
        copy_resolutions(parse_edid(_edid(first)), _edid(_nested("41 1f " + donor.format(vic="1f"))))
