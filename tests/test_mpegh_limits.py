"""MPEG-H capabilities stay within one original CTA short audio descriptor."""

import pytest

from edid_wizard.modifier.cta import set_audio_format
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_cta_auxiliary import _edid
from tests.test_delivery import _display


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(("clear", "remaining"), [("baseline", "59"), ("low_complexity", "5a")])
def test_mpegh_profiles_can_be_narrowed_independently(nested, clear, remaining):
    base = parse_edid(_display())
    original = _edid(base, "23 7d 04 5b", nested=nested)
    edited = set_audio_format(original, 0, codec_flags={clear: False})
    assert edited.raw == _edid(base, f"23 7d 04 {remaining}", nested=nested).raw
    validate_candidate(original.raw, edited.raw)
    with pytest.raises(ValueError, match="Audio format 15"):
        validate_candidate(edited.raw, original.raw)


@pytest.mark.parametrize(("before", "after"), [
    ("23 7d 06 5b", "23 79 04 59"),  # Reduce the maximum level, rates and profiles together.
    ("23 78 04 5b", "23 78 04 5a"),  # Unspecified stays unspecified.
    ("26 79 02 59 7d 04 5b", "23 7c 04 5a"),  # The second SAD alone covers this choice.
])
def test_mpegh_narrowing_uses_one_matching_configuration(before, after):
    base = parse_edid(_display())
    validate_candidate(_edid(base, before).raw, _edid(base, after).raw)


@pytest.mark.parametrize(("before", "after"), [
    ("23 7d 04 5b", "23 78 04 5b"),  # Unspecified is not a lower maximum.
    ("23 78 04 5b", "23 79 04 59"),  # An unspecified level cannot establish level 1.
    ("23 7e 04 5b", "23 7d 04 59"),  # A reserved level cannot establish level 5.
    ("23 79 04 5b", "23 7a 04 59"),  # A profile reduction cannot raise the maximum.
    ("23 7d 04 59", "23 7d 04 5a"),  # Switching profiles.
    ("26 7d 04 59 7d 04 5a", "23 7d 04 5b"),  # Merging profiles.
    ("26 7d 02 5b 79 04 59", "23 7d 04 59"),  # Borrowing the level from a different rate.
    ("23 78 04 63", "23 78 04 61"),  # AC-4 uses opaque flags.
    ("23 78 04 73", "23 78 04 72"),  # Auro-Cx uses opaque flags.
])
def test_mpegh_comparison_rejects_unproven_capabilities(before, after):
    base = parse_edid(_display())
    source, edited = _edid(base, before), _edid(base, after)
    validate_export(source.raw, edited.raw)
    with pytest.raises(ValueError, match="Audio format 15"):
        validate_candidate(source.raw, edited.raw)
