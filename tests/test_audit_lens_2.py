"""Independent edit checks on complete documents and cross-record boundaries."""

import re
from argparse import Namespace
from pathlib import Path

import pytest

from edid_wizard import modifier as mod
from edid_wizard.editor import edit_document, editor_catalog, review_document
from edid_wizard.layout import checksum_block
from edid_wizard.parser import parse_edid
from edid_wizard.timing import calculate_timing
from edid_wizard.validation import validate_candidate, validate_export, validated_document
from tests.test_cta_records import _cta
from tests.test_delivery import _display
from tests.test_displayid_records import _record, _section, _timing

_DUMMY = bytes.fromhex("00 00 00 10") + bytes(14)
_NAME = bytes.fromhex("00 00 00 fc 00") + b"Monitor title"
_DTD = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 40 84 63 02 03 12")


def _document(*extensions: bytes, revision: int = 4, count: int | None = None):
    base = bytearray(_display(limit=60))
    base[19] = revision
    base[54:72] = _DTD
    base[90:126] = _DUMMY * 2
    base[126] = len(extensions) if count is None else count
    return parse_edid(checksum_block(base) + b"".join(extensions))


def test_vesa_intervals_and_descriptor_limits():
    for method, clock, porches in (("cvt-rb", 138500, (3, 5, 23)), ("cvt-rb2", 133320, (17, 8, 6))):
        t = calculate_timing(1920, 1080, 60, method=method)
        assert t.pixel_clock_khz == clock
        assert (t.v_front_porch, t.v_sync_width, t.v_back_porch) == porches
        assert t.h_total * t.v_blanking * 1000 >= clock * 460
    high = calculate_timing(2560, 1440, 144, method="cvt-rb2")
    assert high.as_displayid(7)["v_front_porch"] == 89
    with pytest.raises(ValueError, match="v_front_porch"):
        high.as_dtd()
    gtf = calculate_timing(1024, 768, 60, method="gtf")
    assert (gtf.h_total, gtf.v_total) == (1344, 795)


@pytest.mark.parametrize("method", ["cvt", "gtf", "cvt-rb", "cvt-rb2"])
def test_presets_keep_cta_text_and_known_dimensions(method):
    doc = _document(_cta(tail=_DTD + _NAME))
    out = mod.add_resolution_preset(doc, 1920, 1080, 60, method=method, target="cta")
    assert out.cta.raw[4:22] == _DTD
    assert out.cta.raw[34:37] == bytes.fromhex("40 84 63")  # 1600 by 900 mm
    assert out.cta.raw[40:58] == _NAME
    assert mod.remove_detailed_timing(out, 1, target="cta").raw == doc.raw


@pytest.mark.parametrize("kind", ["cta", "vtb"])
def test_only_unambiguous_matching_dimensions_are_inherited(kind):
    base = bytearray(_document().base.raw)
    base[66:69] = bytes(3)
    base[126] = 1
    block = _cta(tail=_DTD) if kind == "cta" else checksum_block((b"\x10\x01\x01\0\0" + _DTD).ljust(128, b"\0"))
    doc = parse_edid(checksum_block(base) + block)
    changed = mod.add_resolution_preset(doc, 1920, 1080, 60, target=kind)
    new = changed.extension(1).decoded.detailed_timings[1]
    assert (new.h_image_size_mm, new.v_image_size_mm) == (1600, 900)
    base[66:69] = bytes.fromhex("10 09 00")  # DTV aspect indication, conflicting size
    ambiguous = parse_edid(checksum_block(base) + block)
    assert mod.add_resolution_preset(ambiguous, 1920, 1080, 60).raw[84:87] == bytes(3)


def test_skipped_cta_cannot_receive_a_timing_edit():
    bad = checksum_block(b"\x02\x03\x02" + bytes(125))
    doc = _document(bad, _cta(tail=_DTD))
    assert doc.cta_index == 2 and doc.extension(1).error
    changed = mod.set_detailed_timing(doc, 0, target="cta", pixel_clock_khz=148510)
    assert changed.raw[:256] == doc.raw[:256]
    assert changed.raw[260:278] == b"\x03" + _DTD[1:]
    # A global reference update needs to inspect every collection.
    with pytest.raises(ValueError, match="dtd_offset"):
        mod.remove_detailed_timing(doc, 0, target="cta")
    with pytest.raises(ValueError, match="dtd_offset"):
        mod.add_resolution_preset(doc, 1280, 720, 60, target="cta")


def test_preferred_timing_moves_into_first_slot_and_dummy_is_reusable():
    doc = mod.add_resolution_preset(_document(), 1280, 720, 60, method="automatic-pc")
    removed = mod.remove_detailed_timing(doc, 0)
    assert removed.raw[54:72] == doc.raw[72:90]
    assert removed.raw[72:90] == _DUMMY
    assert removed.raw[90:126] == doc.raw[90:126]
    with pytest.raises(ValueError, match="preferred"):
        mod.remove_detailed_timing(removed, 0)
    assert mod.add_resolution_preset(removed, 1920, 1080, 60).raw[72:74] == bytes.fromhex("14 34")


def test_native_count_and_preferences_follow_base_and_cta_deletions():
    doc = _document(_cta("e2 0d 82", flags=2, tail=_DTD))
    removed = mod.remove_detailed_timing(doc, 0, target="cta")
    assert removed.cta.native_dtds == 1 and not removed.cta.video_preferences
    three = mod.add_resolution_preset(doc, 1280, 720, 60)
    assert three.cta.raw[3:7] == bytes.fromhex("03 e2 0d 83")
    restored = mod.remove_detailed_timing(three, 1)
    assert restored.cta.raw == doc.cta.raw
    # The range descriptor stays where insertion moved it, after the freed slot.
    assert restored.raw[54:126] == _DTD + _DUMMY + doc.raw[72:90] + _DUMMY


@pytest.mark.parametrize("target,offset", [("base", 54), ("cta", 132)])
def test_partial_timing_edits_preserve_or_clear_both_dimensions(target, offset):
    doc = _document(_cta(tail=_DTD))

    def edit(**changes):
        params = {"index": 0, "target": target, **changes}
        return edit_document(doc.raw, [{"type": "set_detailed_timing", "params": params}])

    changed = edit(pixel_clock_khz=148510)
    assert changed.raw[offset:offset + 18] == b"\x03" + _DTD[1:]
    cleared = edit(h_image_size_mm=0, v_image_size_mm=0)
    assert cleared.raw[offset:offset + 18] == _DTD[:12] + bytes(3) + _DTD[15:]
    with pytest.raises(ValueError, match="both image dimensions"):
        edit(v_image_size_mm=0)
    for bad in ({"h_blanking": 131}, {"v_blanking": 8}):
        with pytest.raises(ValueError, match="exceeds"):
            edit(**bad)


def test_native_bit_never_aliases_a_high_video_code():
    doc = _document(_cta("42 db 5b"))
    assert mod.add_video_mode(doc, 64, native=True).cta.raw[4:8] == bytes.fromhex("43 db 5b c0")
    with pytest.raises(ValueError, match="native"):
        mod.add_video_mode(doc, 65, native=True)
    assert mod.remove_video_mode(doc, 91).cta.raw[4:6] == b"\x41\xdb"
    assert mod.remove_video_mode(doc, 219).cta.raw[4:6] == b"\x41\x5b"


def test_full_audio_record_splits_and_preserves_hdr():
    data = "3e " + "09 07 01 " * 10 + "e3 06 05 01"
    doc = _document(_cta(data, flags=64))
    added = mod.add_audio_format(doc, 2, 6, [48], max_bitrate_kbps=640)
    assert added.cta.raw[4:43] == bytes.fromhex(data + " 23 15 04 50")
    assert mod.remove_audio_format(added, 10).raw == doc.raw
    malformed = _document(_cta("22 09 07 e3 06 05 01", flags=64))
    with pytest.raises(ValueError, match="complete three-byte"):
        mod.add_audio_format(malformed, 2, 6, [48], max_bitrate_kbps=640)


def test_audio_growth_cannot_truncate_a_text_descriptor():
    data = "4d " + bytes(range(1, 14)).hex()
    doc = _document(_cta(data, tail=_DTD * 5 + _NAME))
    assert doc.cta.raw[108:126] == _NAME
    with pytest.raises(ValueError, match="space"):
        mod.add_audio_format(doc, 1, 2, [48], bit_depths=[16])


def test_first_audio_retains_first_position_override_and_both_headers():
    doc = _document(_cta("e2 78 02"), _cta(), count=1)
    changed = mod.add_audio_format(doc, 1, 2, [32, 44.1, 48], bit_depths=[16])
    assert changed.raw[126] == 1 and changed.effective_extension_count == 2
    assert changed.raw[128:139] == bytes.fromhex("02 03 0b 40 e2 78 02 23 09 07 01")
    assert changed.raw[259] == 64
    with pytest.raises(ValueError, match="Speaker Allocation"):
        mod.add_audio_format(doc, 1, 8, [48], bit_depths=[16])


def test_embedded_audio_updates_physical_headers_in_either_insertion_order():
    audio = _record(0x81, bytes.fromhex("23 09 07 01"))
    before = mod.edit_record(_document(_cta(), _section(), _cta()), 2, "add", wire=audio)
    after = mod.insert_cta_block(_document(_section(audio)))
    for doc in (before, after):
        validated_document(doc.raw)
        assert all(e.raw[3] == 64 for e in doc.extensions if e.tag == 2)
        assert doc.displayid.data_blocks[0].payload == audio[3:]
        with pytest.raises(ValueError, match="Remove audio"):
            mod.set_cta_header(doc, basic_audio=False)


def test_pixel_clock_bytes_are_never_an_extension_override():
    # At offset 4 these bytes are a 309460 kHz pixel clock, not the HF-EEODB header.
    block = _cta(tail=b"\xe2\x78" + _DTD[2:])
    single = _document(block)
    assert single.cta.detailed_timings[0].pixel_clock_khz == 309460
    two = mod.add_extension(single, "vtb")
    assert two.raw[126] == 2 and two.extension(1).raw == block
    moved = mod.move_extension(two, 1, 2)
    assert moved.extension(2).raw == block
    assert mod.move_extension(moved, 2, 1).raw == two.raw
    assert mod.remove_extension(two, 2).raw == single.raw
    assert mod.remove_extension(moved, 1).raw == single.raw
    assert mod.add_extension(single, copy_from=1).raw[128:] == block * 2
    with_override = mod.set_extension_override(two, True)
    assert with_override.raw[132:137] == bytes.fromhex("e2 78 02 e2 78")
    assert mod.set_extension_override(with_override, False).raw == two.raw
    edited = mod.edit_record(single, 1, "add", wire=b"\x41\x10")
    assert mod.edit_record(edited, 1, "remove", position=0).raw == single.raw


def test_cta_insertion_updates_required_or_existing_map():
    vtb = checksum_block(b"\x10\x01" + bytes(126))
    conventional = mod.insert_cta_block(_document(vtb, revision=3))
    assert conventional.raw[126] == 3 and conventional.raw[128:131] == bytes.fromhex("f0 10 02")
    mapped = mod.set_block_map(_document(vtb, _section()), True)
    appended = mod.insert_cta_block(mapped)
    assert appended.raw[126] == 4 and appended.raw[128:132] == bytes.fromhex("f0 10 02 70")
    assert appended.extension(4).raw == mapped.extension(3).raw and appended.cta_index == 3
    with pytest.raises(ValueError, match="count mismatch"):
        mod.insert_cta_block(_document(vtb, count=0))


@pytest.mark.parametrize("data", ["83 01 00", "68 d8 5d c4 01 78 80 60"])
def test_short_records_cannot_consume_the_next_clock(data):
    doc = _document(_cta(data, tail=_DTD))
    assert doc.extension(1).error and doc.cta is None
    with pytest.raises(ValueError):
        mod.set_speaker_allocation(doc, fc=True)
    with pytest.raises(ValueError):
        mod.set_allm(doc, False)
    with pytest.raises(ValueError, match="boundary"):
        validated_document(doc.raw)


def test_dsc_selector_labels_and_codes_match_linux(lg_g4):
    slices = [(0, 0), (1, 340), (2, 340), (4, 340), (8, 340), (8, 400), (12, 400), (16, 400)]
    assert editor_catalog()["dsc_slices"] == [list(pair) for pair in slices]
    partial = Path(__file__).parents[1] / "edid_wizard/web/templates/partials/mod_sections/hf_vsdb.html"
    menu = partial.read_text(encoding="utf-8").split('<select id="mod-dsc-max-slices"', 1)[1].split("</select>", 1)[0]
    labels = re.findall(r'<option value="(\d+)">([^<]+)</option>', menu)
    assert len(labels) == len(slices)
    for code, (count, clock) in enumerate(slices):
        description = f"{count} slice{'s' if count != 1 else ''} at {clock} MHz" if count else "Unspecified"
        assert labels[code] == (str(code), description)
        out = mod.set_dsc_max_slices(lg_g4, code)
        assert out.raw[340] == 0x50 | code
        assert (out.cta.hf_vsdb.dsc_max_slices, out.cta.hf_vsdb.dsc_clock_per_slice_mhz) == (count, clock)
    assert mod.set_dsc_max_slices(lg_g4, 3).raw == lg_g4.raw
    assert mod.set_dsc_max_chunk_bytes(lg_g4, 6).raw == lg_g4.raw


def test_link_expansion_still_fails_after_unrelated_edits(lg_g4):
    for setter, value in ((mod.set_hdmi_tmds_clock, 600), (mod.set_max_tmds_character_rate, 1275)):
        with pytest.raises(ValueError, match="TMDS"):
            setter(lg_g4, value)
    for step, message in ((mod.set_max_frl_rate(lg_g4, 6), "FRL"), (mod.set_vrr_range(lg_g4, 40, 300), "VRR")):
        candidate = mod.set_allm(step, False)
        for check in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match=message):
                check(lg_g4.raw, candidate.raw)


def test_short_forum_flags_do_not_need_vrr_bytes():
    doc = _document(_cta("68 d8 5d c4 01 78 80 60 43 41 10"))
    for setter, flag in ((mod.set_allm, 0x41), (mod.set_fapa, 0x42)):
        changed = setter(doc, False)
        assert changed.cta.raw[12:15] == bytes([flag, 0x41, 0x10])
        assert setter(changed, True).raw == doc.raw


def test_240_hz_draft_cannot_pass_a_144_hz_display_review():
    doc = _document(_cta())
    for hz in (60, 240):
        out = mod.program_timing(doc, 1920, 1080, hz, method="exact", target="cta")
        assert out.cta.detailed_timings[0].refresh_rate == hz
        review = review_document(doc.raw, out.raw)
        assert review["valid_export"] == review["can_activate"] == (hz == 60)
        if hz == 240:
            assert "vertical range" in review["errors"][0]


@pytest.mark.parametrize("version,identity,tag,clock", [(0x13, 0, 3, 14850), (0x20, 0x20, 0x22, 148500)])
def test_displayid_short_identity_and_porch_boundaries(version, identity, tag, clock):
    first = _record(identity, b"DEL\x34")
    timing = _record(tag, _timing(clock))
    broken = _document(_section(first, timing, version=version))
    with pytest.raises(ValueError):
        mod.set_displayid_product_identity(broken, serial_number=0x11223344)
    assert broken.raw[140:163] == timing
    valid = _document(_section(timing, version=version))
    for axis in ("h", "v"):
        params = {f"{axis}_blank": 65536, f"{axis}_front_porch": 32768, f"{axis}_sync_positive": False}
        result = mod.set_displayid_timing(valid, 0, **params)
        offset = 144 if axis == "h" else 152
        assert result.raw[offset:offset + 2] == b"\xff\x7f"
        params[f"{axis}_front_porch"] += 1
        with pytest.raises(ValueError):
            mod.set_displayid_timing(valid, 0, **params)
        with pytest.raises(ValueError):
            mod.set_displayid_timing(valid, 0, **{f"{axis}_blank": 2})


def test_extended_type_vii_keeps_its_stride_or_rejects_truncation():
    payload = _timing(148500) + b"\xee" + _timing(297000) + b"\xbb"
    doc = _document(_section(_record(0x22, payload, 0x12)))
    changed = mod.set_displayid_timing(doc, 1, pixel_clock_khz=297001)
    assert changed.raw[136:178] == payload[:21] + _timing(297001) + b"\xbb"
    malformed = _document(_section(_record(0x22, payload[:-1], 0x12)))
    with pytest.raises(ValueError):
        mod.set_displayid_timing(malformed, 1, pixel_clock_khz=297001)


@pytest.mark.parametrize("version,valid,clock", [(0x13, 0, 60470), (0x20, 1, 60465)])
def test_programming_respects_the_displayid_timing_version(version, valid, clock):
    records = [_record(3, _timing(14850)), _record(0x22, _timing(148500))]
    doc = _document(_section(*records, version=version))
    with pytest.raises(ValueError, match="another DisplayID version"):
        mod.program_timing(doc, 1280, 720, 60, target="displayid", replace_index=1 - valid)
    result = mod.program_timing(doc, 1280, 720, 60, target="displayid", replace_index=valid)
    assert result.displayid.timings[valid].pixel_clock_khz == clock
    assert result.displayid.timings[1 - valid] == doc.displayid.timings[1 - valid]


def test_overlong_displayid_refuses_edits_instead_of_indexing_past_checksum():
    bad = checksum_block(b"\x70\x20\x7b" + bytes(125))
    doc = _document(bad)
    assert doc.extension(1).error and doc.displayid is None
    with pytest.raises(ValueError, match="No DisplayID"):
        mod.set_displayid_product_identity(doc, serial_number=1)


def test_unsupported_revision_combinations_refused():
    with pytest.raises(ValueError, match="EDID 1.4"):
        mod.set_base_features(_document(revision=3), digital_bit_depth=3)
    with pytest.raises(ValueError, match="digital_bit_depth"):
        mod.set_base_features(_document(), digital_bit_depth=7)
    with pytest.raises(ValueError, match="aspect_ratio"):
        mod.set_standard_timings(_document(revision=2), [(1280, "16:10", 60)])


def test_custom_primaries_and_gamma_clear_the_srgb_claim(lg_g4):
    standard = mod.set_base_features(lg_g4, srgb_default=True)
    assert standard.raw[24] & 4
    assert mod.set_chromaticity(standard, red_x=standard.base.chromaticity.red_x).raw == standard.raw
    custom = mod.set_chromaticity(standard, red_x=0.62)
    assert custom.raw[24] == standard.raw[24] ^ 4
    assert custom.raw[25] & 63 == standard.raw[25] & 63
    assert custom.raw[26] == standard.raw[26] and custom.raw[28:35] == standard.raw[28:35]
    assert mod.set_base_features(standard, gamma=2.4).raw[24] == custom.raw[24]
    with pytest.raises(ValueError, match="sRGB"):
        mod.set_base_features(custom, srgb_default=True)


@pytest.mark.parametrize("ratio,wire", [(16 / 9, b"\x4f\0"), (9 / 16, b"\0\x4f")])
def test_aspect_ratio_cannot_be_reused_as_centimetres(ratio, wire):
    aspect = mod.set_base_features(_document(), aspect_ratio=ratio)
    assert aspect.raw[21:23] == wire
    assert aspect.base.features.screen_width_cm == aspect.base.features.screen_height_cm == 0
    for single in ({"screen_width_cm": 60}, {"screen_height_cm": 34}):
        with pytest.raises(ValueError, match="both physical dimensions"):
            mod.set_base_features(aspect, **single)
    sized = mod.set_base_features(aspect, screen_width_cm=60, screen_height_cm=34)
    assert sized.raw[21:23] == bytes([60, 34]) and sized.base.features.aspect_ratio is None
    assert mod.set_base_features(sized, screen_width_cm=61).raw[21:23] == bytes([61, 34])
    with pytest.raises(ValueError, match="both physical dimensions"):
        mod.set_base_features(sized, screen_height_cm=0)
    assert mod.set_base_features(sized, aspect_ratio=ratio).raw == aspect.raw
    unknown = mod.set_base_features(aspect, screen_width_cm=0, screen_height_cm=0)
    assert unknown.raw[21:23] == bytes(2) and unknown.base.features.aspect_ratio is None


def test_model_year_cannot_be_reused_as_manufacture_year():
    model = mod.set_base_features(_document(), model_year=2026)
    with pytest.raises(ValueError, match="manufacture year"):
        mod.set_base_features(model, manufacture_week=12)
    assert mod.set_base_features(model, manufacture_year=2025).raw[16:18] == bytes([0, 35])
    assert mod.set_base_features(model, manufacture_week=12, manufacture_year=2025).raw[16:18] == bytes([12, 35])


def test_inspect_reports_aspect_and_date_alternatives(tmp_path, capsys):
    from edid_wizard.cli import cmd_inspect

    path = tmp_path / "screen.bin"
    model = mod.set_base_features(_document(), aspect_ratio=16 / 9, model_year=2026)
    path.write_bytes(model.raw)
    assert cmd_inspect(Namespace(file=str(path))) == 0
    text = capsys.readouterr().out
    assert "Screen aspect:   1.78:1" in text and "Model year:      2026" in text
    assert "0x0 cm" not in text and "Manufacture date:" not in text
    unknown = mod.set_base_features(model, screen_width_cm=0, screen_height_cm=0, manufacture_year=2025)
    path.write_bytes(unknown.raw)
    assert cmd_inspect(Namespace(file=str(path))) == 0
    text = capsys.readouterr().out
    assert "Screen size:     unspecified" in text and "week unspecified, year 2025" in text
