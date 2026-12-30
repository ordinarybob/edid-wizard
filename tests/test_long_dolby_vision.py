"""Activation must preserve which long Dolby Vision v0 declaration readers can use."""

import pytest

from edid_wizard.validation import validate_candidate, validate_export
from tests.test_parser_cta import _DOLBY_V0
from tests.test_video_references import _cta, _doc, _nested

# CTA length 0x19 includes extended tag 01h, the OUI and 21 private bytes.
_LONG = "f9 01 " + _DOLBY_V0.hex() + " 11 22 33 44"
_WIDE = "f9 01 " + (_DOLBY_V0[:3] + b"\x06" + _DOLBY_V0[4:]).hex() + " 11 22 33 44"
_SHORT = "f5 01 " + _DOLBY_V0.hex()
_V1 = "eb 01 46d000 22 0a 10 00 00 00 00"
_V2 = "eb 01 46d000 40 08 10 00 00 00 00"


@pytest.mark.parametrize("carrier", ["cta", "embedded", "mixed"])
@pytest.mark.parametrize("other", [_WIDE, _SHORT, _V1, _V2])
def test_long_v0_preserves_first_and_last_across_versions(lg_g4, carrier, other):
    def document(*records):
        if carrier == "mixed":
            return _doc(lg_g4, _cta("41 10 " + " ".join(records[:1])),
                        _nested("41 04 " + " ".join(records[1:]))).raw
        carrier_block = _cta if carrier == "cta" else _nested
        return _doc(lg_g4, carrier_block("41 10 " + " ".join(records))).raw

    original = document(_LONG, other)
    validate_candidate(original, original)
    validate_candidate(original, document())
    for changed in (document(other), document(_LONG), document(other, _LONG)):
        validate_export(original, changed)
        with pytest.raises(ValueError, match="Dolby Vision"):
            validate_candidate(original, changed)


def test_long_v0_allows_identical_copy_removal_and_in_place_reductions(lg_g4):
    def document(*records):
        return _doc(lg_g4, _cta(" ".join(records))).raw

    original = document(_LONG, _LONG, _V1)
    validate_candidate(original, original)
    validate_candidate(original, document(_LONG, _V1))
    validate_candidate(original, document(_LONG, _V1.replace("22", "20")))
    # The same endpoints do not authorize a different interior order.
    sandwich = document(_LONG, _V1, _V2, _LONG)
    reordered = document(_LONG, _V2, _V1, _LONG)
    validate_export(sandwich, reordered)
    with pytest.raises(ValueError, match="Dolby Vision"):
        validate_candidate(sandwich, reordered)


def test_long_v0_diagnostic_explains_length_0x19_versus_0x15():
    from edid_wizard.parser.cta import _parse_dolby_vision_vsvdb

    parsed = _parse_dolby_vision_vsvdb(bytes.fromhex(_LONG)[2:])
    assert parsed.version == 0
    assert parsed.profile is None
    assert parsed.issues
    assert "CTA length 0x19" in parsed.issues[0]
    assert "CTA length 0x15" in parsed.issues[0]
