"""Same-codec edits retain inherited CTA audio bits in physical and embedded records."""

import pytest

from edid_wizard.modifier.cta import set_audio_format, set_hdmi_audio
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_cta_auxiliary import _edid


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("before,fields,after", [
    ("09 04 81", {"sample_rates_khz": [44.1]}, "09 02 81"),  # LPCM
    ("89 84 f9", {"bit_depths": [24]}, "89 84 fc"),
    ("91 84 50", {"max_bitrate_kbps": 384}, "91 84 30"),  # AC-3
    ("d1 84 03", {"format_flags": 128}, "d1 84 80"),  # Enhanced AC-3
    ("f1 84 e5", {"profile": 1}, "f1 84 e1"),  # WMA Pro
    ("f9 84 26", {"codec_flags": {"frame_length_960": False}}, "f9 84 24"),  # HE AAC
    ("fb 84 59", {"level": 1}, "f9 84 59"),  # MPEG-H 3D
    ("fc 84 60", {"sample_rates_khz": [44.1]}, "fc 82 60"),  # AC-4
    ("7b 04 70", {"format_flags": 2}, "7b 04 72"),  # Auro-Cx
])
def test_same_codec_preserves_unchanged_bits_and_neighboring_records(lg_g4, nested, before, fields, after):
    def panel(sad):
        return _edid(lg_g4, f"23 09 07 01 64 56 34 12 ab 23 {sad} 41 10", nested=nested)

    source = panel(before)
    assert set_audio_format(source, 0, record_index=2).raw == source.raw
    edited = set_audio_format(source, 0, record_index=2, **fields)
    assert edited.raw == panel(after).raw


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("before,fields,after", [
    ("89 84 f9", {"format_code": 14, "profile": 1}, "71 04 01"),
    ("ff 84 60", {"format_code_extension": 14}, "78 04 70"),
    ("f8 84 69", {"channels": 2}, "79 04 69"),  # LPCM 3D channel bits must clear.
])
def test_codec_switches_and_lpcm_3d_use_the_new_encoding(lg_g4, nested, before, fields, after):
    source = _edid(lg_g4, "83 01 00 00 23 " + before, nested=nested)
    edited = set_audio_format(source, 0, **fields)
    assert edited.raw == _edid(lg_g4, "83 01 00 00 23 " + after, nested=nested).raw


@pytest.mark.parametrize("nested", [False, True])
def test_edited_descriptor_with_reserved_bits_stays_draft_only(lg_g4, nested):
    source = _edid(lg_g4, "23 09 06 81", nested=nested)
    edited = set_audio_format(source, 0, sample_rates_khz=[48])
    assert edited.raw == _edid(lg_g4, "23 09 04 81", nested=nested).raw
    validate_draft(edited.raw)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, source.raw)
        with pytest.raises(ValueError, match="Reserved CTA audio"):
            validate(source.raw, edited.raw)


@pytest.mark.parametrize("nested", [False, True])
def test_typed_audio_edit_cannot_add_reserved_flags(lg_g4, nested):
    source = _edid(lg_g4, "23 f9 84 26", nested=nested)
    with pytest.raises(ValueError, match="Reserved flag"):
        set_audio_format(source, 0, format_flags=7)


@pytest.mark.parametrize("nested", [False, True])
def test_he_aac_keeps_an_inherited_reserved_flag_only_on_an_exact_replay(lg_g4, nested):
    source = _edid(lg_g4, "23 79 04 23", nested=nested)
    assert set_audio_format(source, 0).raw == source.raw
    assert set_audio_format(source, 0, sample_rates_khz=[48], format_flags=3).raw == source.raw
    assert set_audio_format(source, 0, codec_flags={"frame_length_960": True}).raw == source.raw
    with pytest.raises(ValueError, match="Reserved flag"):
        set_audio_format(source, 0, codec_flags={"frame_length_960": False})
    with pytest.raises(ValueError, match="Reserved flag"):
        set_audio_format(source, 0, sample_rates_khz=[44.1])
    repaired = set_audio_format(source, 0, format_flags=2)
    assert repaired.raw == _edid(lg_g4, "23 79 04 22", nested=nested).raw
    for validate in (validate_export, validate_candidate):
        validate(source.raw, source.raw)
        with pytest.raises(ValueError, match="Reserved flag"):
            validate(repaired.raw, source.raw)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("offset,mask", [
    (4, 0xF0), (5, 0xE0), (6, 0x80),  # One Bit Audio uses all eight bits of its fourth byte.
    (8, 0xF0), (9, 0xE0), (10, 0x80), (11, 0xF8), (15, 0x0F),
])
def test_hdmi_audio_form_preserves_hidden_bits_until_raw_repair(lg_g4, nested, offset, mask):
    wire = bytearray.fromhex("ef 12 07 02 09 09 04 f5 01 0b 14 05 0f 00 00 10")
    fields = dict(descriptors=[(9, 10, [48], 0xF5), (1, 12, [48, 96], 5)], speaker_mask=15, layout=1)
    clean = _edid(lg_g4, wire.hex(), nested=nested)
    wire[offset] |= mask
    source = _edid(lg_g4, wire.hex(), nested=nested)
    assert set_hdmi_audio(source, 4, non_mixed=True).raw == source.raw
    assert set_hdmi_audio(source, 4, non_mixed=True, **fields).raw == source.raw
    for params in ({}, fields, {"descriptors": []}):
        with pytest.raises(ValueError, match="Reserved HDMI audio descriptor or layout bits.*Edit raw bytes"):
            set_hdmi_audio(source, 3, non_mixed=True, **params)
    wire[offset] &= ~mask
    wire[2] = 6
    assert set_hdmi_audio(clean, 3, non_mixed=True, **fields).raw == _edid(lg_g4, wire.hex(), nested=nested).raw


def test_audio_parser_diagnostics_name_codecs_slots_and_bounds():
    from edid_wizard.parser._cta_audio import audio_extension_issue, hdmi_audio_issue, parse_hdmi_audio

    ac4_issue = audio_extension_issue(12, 0, 0x01, 0)
    assert ac4_issue is not None
    assert "AC-4" in ac4_issue and "32 kHz" in ac4_issue

    mpegh_level = audio_extension_issue(11, 6, 0x04, 0)
    assert mpegh_level is not None
    assert "MPEG-H 3D" in mpegh_level and "0–5" in mpegh_level

    aac_flag = audio_extension_issue(4, 0, 0x04, 0x01)
    assert aac_flag is not None
    assert "MPEG-4 HE AAC" in aac_flag and "bit(s) 0" in aac_flag

    bad_hdmi = bytes.fromhex("00 01 02 0b 04 01 0f 00 00 10")
    hdmi_msg = hdmi_audio_issue(bad_hdmi, parse_hdmi_audio(bad_hdmi))
    assert hdmi_msg is not None
    assert "descriptor #1" in hdmi_msg and "got 2" in hdmi_msg
