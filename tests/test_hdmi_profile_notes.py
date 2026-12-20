"""HDMI 2.1b A2 §10.3.11 interoperability advice for physical HDMI sinks."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard.diagnostics import compare_observations, observations
from edid_wizard.editor import review_document
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_displayid_records import _TIMING, _record, _section, _timing
from tests.test_signal_limits_checks import HDMI, block, cta, displayid, edid

_TYPE_I = _timing(14850)  # 1920×1080p60 at 148.5 MHz in 10 kHz units.
_VTB = block(b"\x10\x01")


def _notes(document):
    return [message for message in observations(document) if "HDMI 2.1b A2" in message]


@pytest.mark.parametrize(("interface", "records"), [(0x80, HDMI), (0x82, ""), (0xA3, "")])
def test_hdmi_profile_groups_other_extension_and_displayid_tags(interface, records):
    localized = mod.add_localized_table(parse_edid(edid()), language="eng", country=833, model="A")
    first = displayid("22 02 14 " + _TIMING.hex() + " 81 00 02 41 10")
    second = displayid("22 02 14 " + _TIMING.hex(), product=0)
    raw = edid(cta(records), localized.extension(1).raw, _VTB, _VTB, first, second, interface=interface)
    original = parse_edid(raw)
    extensions, tags = _notes(original)
    assert "other extension tags (10h, 50h)" in extensions
    assert "other DisplayID tags (22h, 81h)" in tags
    assert original.raw == raw


def test_hdmi_profile_skips_displayport_nested_vsdb_and_generic_cta():
    # The physical CTA can coexist with a DisplayPort identity in either header.
    for raw in (
        edid(cta(HDMI), _VTB, interface=0xB5),
        edid(cta(HDMI), _VTB, displayid("7e 00 05 3a 02 92 01 00")),
        edid(cta(), _VTB, displayid("81 00 08 " + HDMI)),
        edid(cta("41 10"), _VTB),
        edid(cta(), _VTB, revision=3, interface=0x82),
    ):
        assert not _notes(parse_edid(raw))


def test_hdmi_profile_distinguishes_cta_carriage_and_legacy_bitmap():
    # CTA Type VII and native DisplayID Type VII use the same tag in different carriers.
    video = cta(HDMI + " f6 22 02 " + _TIMING.hex())
    section = _section(_record(3, _TYPE_I), _record(7, b"\x08"), version=0x12)
    assert not _notes(parse_edid(edid(video, section)))


def test_hdmi_profile_reports_whole_type_i_sections_and_tracks_relocation():
    first = _section(_record(3, _TYPE_I, 1), _record(3, _timing(65535)), version=0x12)
    second = _section(_record(3, _TYPE_I), version=0x12, product=0)
    source = parse_edid(edid(cta(HDMI), first, second))
    message, = _notes(source)
    assert "DisplayID extensions 2, 3 fit 18-byte" in message and "preference" in message
    moved = mod.set_block_map(source, True)
    relocated, = _notes(moved)
    assert "DisplayID extensions 3, 4" in relocated
    assert relocated in compare_observations(source, moved)[1]


@pytest.mark.parametrize("other", [
    _record(3, _timing(65536)),  # One clock tick above the EDID limit.
    _record(3, _TYPE_I[:14] + bytes.fromhex("6300 3f80") + _TYPE_I[18:]),  # 64-line front porch.
    _record(3, _TYPE_I[:3] + b"\x94" + _TYPE_I[4:]),  # Interlaced.
    _record(3, _TYPE_I[:3] + b"\xa4" + _TYPE_I[4:]),  # Stereo.
    _record(3, _TYPE_I[:3] + b"\x82" + _TYPE_I[4:]),  # Explicit 4:3 on a 16:9 raster.
    _record(3, _TYPE_I, 2),  # Unreadable revision alongside an otherwise usable timing.
])
def test_hdmi_profile_never_suggests_a_partial_type_i_conversion(other):
    section = _section(_record(3, _TYPE_I), other, version=0x12)
    assert not _notes(parse_edid(edid(cta(HDMI), section)))


def test_hdmi_profile_advice_allows_existing_displayid_transport():
    # Only the Type X timing supports this 120 Hz VRR goal on the 340 MHz link.
    hdmi = cta("67 03 0c 00 10 00 00 44 6a d8 5d c4 01 00 00 00 00 28 90")
    section = displayid("26 00 09 02 00 00 01 08 00 01 00 00 2a 00 06 82 7f0c 9f05 77")
    source = mod.set_extension_override(parse_edid(edid(hdmi, section)), True)
    result = mod.set_vrr_goal(source, 48, 120)
    message, = _notes(result)
    assert "other DisplayID tags (26h, 2Ah)" in message
    assert result.extension(2).raw == section
    validate_export(source.raw, result.raw)
    validate_candidate(source.raw, result.raw)
    assert message in review_document(source.raw, result.raw)["existing_warnings"]
