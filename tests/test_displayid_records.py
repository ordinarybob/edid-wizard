"""Wire-level DisplayID operations exercised on complete EDIDs and physical sections."""

import json
from dataclasses import replace

import pytest

from edid_wizard.layout import Record, displayid_records
from edid_wizard.modifier import program_timing, remove_detailed_timing, set_video_mode
from edid_wizard.modifier.displayid import (
    add_displayid_timing,
    move_displayid_timing,
    remove_displayid_timing,
    set_displayid_brightness,
    set_displayid_codes,
    set_displayid_parameters,
    set_displayid_product_identity,
    set_displayid_product_type,
    set_displayid_tiled_topology,
    set_displayid_timing,
)
from edid_wizard.parser import parse_edid
from edid_wizard.parser.displayid import decode_displayid_records, validate_displayid_record
from edid_wizard.signals import displayid_aspect_code, displayid_signals, displayid_slots
from edid_wizard.timing import calculate_cvt_rb2


def _record(tag, payload, flags=0):
    return bytes([tag, flags, len(payload)]) + payload


def _section(*records, version=0x20, product=2, following=0):
    body = b"".join(records)
    assert len(body) <= 121
    section = bytes([version, len(body), product, following]) + body
    # A valid DisplayID section sums to zero, leaving only the extension tag.
    return (b"\x70" + section + bytes([-sum(section) & 255])).ljust(127, b"\0") + b"\x90"


def _document(*sections):
    base = bytearray(128)
    base[:10] = bytes.fromhex("00 ffffffffffff 00 220d")
    base[18:20] = bytes([1, 4])
    base[38:54] = bytes([1] * 16)
    base[126] = len(sections)
    base[127] = -sum(base) & 255
    return parse_edid(bytes(base) + b"".join(sections))


def _did(*records, version=0x20):
    return _document(_section(*records, version=version))


# A full-frame 1920 by 1080 timing at exactly 60 Hz, positive sync on both axes.
_TIMING = bytes.fromhex("134402 84 7f07 1701 5780 2b00 3704 2c00 0380 0400")
_UNRELATED = _record(0x6D, b"preserve", 0xF3)


def _timing(clock):
    return (clock - 1).to_bytes(3, "little") + _TIMING[3:]


def _add(document, clock=148500, **kwargs):
    return add_displayid_timing(
        document, pixel_clock_khz=clock, h_active=1920, h_blank=280, h_front_porch=88, h_sync_width=44,
        v_active=1080, v_blank=45, v_front_porch=4, v_sync_width=5, aspect_code=4, **kwargs,
    )


@pytest.mark.parametrize(("version", "maximum"), [(0x13, 6), (0x20, 8)])
def test_primary_product_type_only(version, maximum):
    first = _section(_UNRELATED, version=version, product=0, following=1)
    second = _section(_UNRELATED, version=version, product=0)
    original = _document(first, second)
    result = set_displayid_product_type(original, maximum)
    assert result.raw[:128] == original.raw[:128]
    assert result.raw[128:256] == _section(_UNRELATED, version=version, product=maximum, following=1)
    assert result.raw[256:] == second
    with pytest.raises(ValueError, match="first DisplayID"):
        set_displayid_product_type(original.with_extension(2), 1)
    for bad in (False, 0, maximum + 1, 255):
        with pytest.raises(ValueError, match="product_type"):
            set_displayid_product_type(original, bad)


def test_physical_target_and_stale_selection():
    first = _section(_UNRELATED, following=1)
    last = _section(_record(0x22, _TIMING), product=0)
    original = _document(first, last).with_extension(2)
    result = set_displayid_timing(original, 0, pixel_clock_khz=145123)
    assert result.raw[:256] == original.raw[:256]
    assert result.raw[256:] == _section(_record(0x22, _timing(145123)), product=0)
    assert result.displayid_index == 2
    with pytest.raises(ValueError, match="selection"):
        set_displayid_timing(replace(original, displayid_index=1), 0, pixel_clock_khz=123456)
    broken_first = first[:-1] + b"\x91"
    with_damage = _document(broken_first, last)
    assert with_damage.extension(1).error
    assert with_damage.displayid_index == 2
    updated = set_displayid_timing(with_damage, 0, preferred=False)
    assert updated.raw[128:256] == broken_first
    with pytest.raises(ValueError, match="first DisplayID"):
        set_displayid_product_type(with_damage, 2)


@pytest.mark.parametrize("copy", [False, True])
def test_cross_section_timing_keeps_selected_collection(copy):
    first = _section(_record(0x22, _TIMING), _record(0x81, b"\x41\x10"), following=1)
    original = _document(first, _section(_UNRELATED, product=0)).with_cta_collection(1, 1)
    result = move_displayid_timing(original, 0, 0, copy=copy, destination_extension_index=2)
    assert (result.displayid_index, result.cta_collection_index) == (1, 1 if copy else 0)
    edited = set_video_mode(result, 0, vic=31)
    assert edited.displayid.data_blocks[edited.cta_collection_index].payload == b"\x41\x1f"
    assert edited.extension(2).raw == result.extension(2).raw != original.extension(2).raw


@pytest.mark.parametrize("operation", ["add", "replace", "remove"])
def test_explicit_timing_target_is_local_to_one_operation(operation):
    first = _section(_record(0x22, _TIMING), following=1)
    last = _section(_record(0x22, _timing(148501)), product=0)
    original = _document(first, last).with_extension(2)
    if operation == "remove":
        result = remove_detailed_timing(original, 0, target="displayid", extension_index=1)
    else:
        result = program_timing(
            original, 1280, 720, 60, target="displayid", extension_index=1,
            replace_index=0 if operation == "replace" else None,
        )
    assert result.displayid_index == 2
    assert result.extension(2).raw == last
    edited = set_displayid_timing(result, 0, pixel_clock_khz=145123)
    assert edited.extension(1).raw == result.extension(1).raw != first
    assert edited.extension(2).raw == _section(_record(0x22, _timing(145123)), product=0)


@pytest.mark.parametrize(("version", "kind", "tag", "step"), [(0x13, 1, 3, 10), (0x20, 7, 0x22, 1)])
def test_construction_with_timing_engine_and_index(version, kind, tag, step):
    original = _did(_UNRELATED, version=version)
    params = calculate_cvt_rb2(1920, 1080, 60)
    result = add_displayid_timing(original, **params.as_displayid(kind), timing_type=kind)
    item, = result.displayid.timings
    assert item.pixel_clock_khz == 133320 and item.refresh_rate == 60
    assert item.h_sync_positive and not item.v_sync_positive
    record = result.displayid.data_blocks[1]
    assert record.tag == tag
    assert record.payload[:3] == (133320 // step - 1).to_bytes(3, "little")
    result = _add(result, index=0, preferred=True)
    assert [t.pixel_clock_khz for t in result.displayid.timings] == [148500, 133320]
    assert result.displayid.timings[0].preferred
    assert move_displayid_timing(result, 0, 0) is result
    moved = move_displayid_timing(result, 0, 1)
    assert [t.pixel_clock_khz for t in moved.displayid.timings] == [133320, 148500]
    restored = move_displayid_timing(moved, 1, 0)
    assert restored.raw == result.raw
    last = remove_displayid_timing(remove_displayid_timing(restored, 0), 0)
    assert not last.displayid.timings
    assert [r.wire for r in displayid_records(last.displayid.raw)] == [_UNRELATED]
    assert sum(last.displayid.raw) % 256 == 0
    assert sum(last.displayid.raw[1:6 + last.displayid.length]) % 256 == 0
    with pytest.raises(ValueError, match="timing_type"):
        _add(original, timing_type=7 if kind == 1 else 1)


@pytest.mark.parametrize(("version", "tag", "scale", "flags"), [(0x13, 3, 10, 0), (0x20, 0x22, 1, 2)])
def test_physical_timing_lists_keep_intervening_cta_references(version, tag, scale, flags):
    first, second, added = (_timing(value // scale) for value in (148500, 149000, 150000))
    middle = _record(0x81, b"\x41\x10\xe2\x0f\x01")
    a, b = _record(tag, first, flags), _record(tag, second, flags)
    original = _did(a, middle, b, version=version).with_cta_collection(1, 1)
    options = {"preferred": True} if version == 0x13 else {"ycbcr420": True}
    appended = _add(original, 150000, record_index=0, **options)
    assert appended.raw[128:] == _section(_record(tag, first + added, flags), middle, b, version=version)
    assert appended.cta_collection_index == 1
    assert _add(original, 150000, record_index=2, **options).raw == _add(original, 150000, **options).raw
    assert _add(original, 150000, record_index=2, index=0, **options).raw[128:] == _section(
        a, middle, _record(tag, added + second, flags), version=version,
    )
    fresh = _add(original, 150000, create=True, **options)
    assert fresh.raw[128:] == _section(a, middle, b, _record(tag, added, flags), version=version)
    assert [t.record_index for t in fresh.displayid.timings] == [0, 2, 3]
    moved = move_displayid_timing(appended, 1, 0, record_index=0)
    assert moved.raw[128:] == _section(_record(tag, added + first, flags), middle, b, version=version)
    assert remove_displayid_timing(moved, 0, record_index=0).raw == original.raw
    removed = remove_displayid_timing(original, 0, record_index=0)
    assert removed.raw[128:] == _section(middle, b, version=version)
    assert removed.cta_collection_index == 0
    assert original.raw[128:] == _section(a, middle, b, version=version)


def test_cru_type_i_revision_is_only_for_explicit_new_lists():
    from edid_wizard.editor import preview_timing

    prior = _record(3, _timing(14850))
    doc = _did(prior, version=0x12)
    plain = _add(doc, 150000, preferred=True, create=True)
    cru = _add(doc, 150000, preferred=True, create=True, cru_type_i=True)
    assert plain.raw[128:] == _section(prior, _record(3, _timing(15000)), version=0x12)
    assert cru.raw[128:] == _section(prior, _record(3, _timing(15000), 1), version=0x12)
    appended = _add(cru, 150000, preferred=True, record_index=1)
    assert appended.raw[128:] == _section(prior, _record(3, _timing(15000) * 2, 1), version=0x12)
    assert remove_displayid_timing(appended, 1, record_index=1).raw == cru.raw
    params = dict(target="displayid", width=1920, height=1080, refresh_hz=60, create=True, cru_type_i=True)
    step = {"type": "program_timing", "params": params}
    assert preview_timing(doc.raw, step)["revision"] == 1
    assert program_timing(doc, **params).displayid.timings[-1].revision == 1
    for other in (_did(_record(0x22, _TIMING)), doc):
        if other is doc:
            params.update(create=False, replace_index=0)
        with pytest.raises(ValueError, match="new Type I"):
            preview_timing(other.raw, step)
        with pytest.raises(ValueError, match="new Type I"):
            program_timing(other, **params)
    with pytest.raises(ValueError, match="new Type I"):
        _add(doc, cru_type_i=True, record_index=0)
    with pytest.raises(ValueError, match="boolean"):
        _add(doc, create=True, cru_type_i=1)


def test_cru_type_i_copy_and_reset_keep_revision_boundaries():
    from edid_wizard.modifier.lists import edit_list

    base = _did(_record(3, _timing(14850)), version=0x12)
    cru = _add(base, 150000, preferred=True, create=True, cru_type_i=True)
    copied = move_displayid_timing(cru, 0, 1, record_index=1, copy=True)
    assert copied.raw == _add(cru, 150000, preferred=True, record_index=1).raw
    with pytest.raises(ValueError, match="different revision"):
        move_displayid_timing(cru, 0, 1, record_index=1, destination_record_index=0, copy=True)
    edited = set_displayid_timing(cru, 0, record_index=1, pixel_clock_khz=150010)
    assert edit_list(edited, "detailed", "reset", index=1, block=1, source=cru.raw).raw == cru.raw
    plain = _add(base, 150000, preferred=True, create=True)
    with pytest.raises(ValueError, match="formats differ"):
        edit_list(edited, "detailed", "reset", index=1, block=1, source=plain.raw)
    assert edit_list(edited, "detailed", "reset", block=1, source=plain.raw).raw == plain.raw


def test_selected_timing_list_programming_preserves_local_sync_and_flags():
    later = bytearray(_timing(149000))
    later[9] &= 0x7F
    first = _record(0x22, _TIMING)
    doc = _did(first, _UNRELATED, _record(0x22, bytes(later), flags=10))
    params = dict(target="displayid", width=1920, height=1080, refresh_hz=60, record_index=2)
    updated = program_timing(doc, **params, method="exact", replace_index=0)
    before, edited = updated.displayid.timings
    assert before == doc.displayid.timings[0]
    assert not edited.h_sync_positive and edited.ycbcr420 and edited.dsc_passthrough
    assert set_displayid_timing(doc, 0, record_index=2, h_sync_positive=True).raw[128:] == _section(
        first, _UNRELATED, _record(0x22, _timing(149000), flags=10),
    )
    appended = program_timing(doc, **params, ycbcr420=True)
    assert [t.record_index for t in appended.displayid.timings] == [0, 2, 2]
    assert appended.displayid.timings[-1].dsc_passthrough
    assert appended.displayid.timings[-1].ycbcr420
    with pytest.raises(ValueError, match="preferred"):
        program_timing(doc, **params, preferred=True)
    with pytest.raises(ValueError, match="DisplayID target"):
        program_timing(doc, 1920, 1080, 60, record_index=0)
    with pytest.raises(ValueError, match="new list"):
        program_timing(doc, **params, create=True, replace_index=0)


def test_selected_timing_lists_reject_stale_or_incompatible_targets():
    first = _record(0x22, _TIMING)
    long_row = _record(0x22, _timing(149000) + b"\xa5", flags=0x1A)
    doc = _did(first, _UNRELATED, long_row)
    for invalid in (True, 1, 3, -1):
        with pytest.raises(ValueError, match="record"):
            _add(doc, record_index=invalid)
    with pytest.raises(ValueError, match="record_index"):
        _add(doc, record_index=0, create=True)
    with pytest.raises(ValueError, match="index"):
        _add(doc, index=1, create=True)
    with pytest.raises(ValueError, match="index"):
        _add(doc, record_index=0, index=2)
    with pytest.raises(ValueError, match="boolean"):
        _add(doc, create=1)
    with pytest.raises(ValueError, match="4:2:0"):
        _add(doc, record_index=0, ycbcr420=True)
    with pytest.raises(ValueError, match="descriptor extensions"):
        _add(doc, record_index=2)
    with pytest.raises(ValueError, match="different revision"):
        move_displayid_timing(doc, 1, 1, copy=True, destination_record_index=0)
    copied = move_displayid_timing(doc, 1, 1, copy=True, destination_record_index=2)
    assert copied.displayid.data_blocks[2].payload == long_row[3:] * 2
    assert doc.raw[128:] == _section(first, _UNRELATED, long_row)


def test_timing_list_creation_accounts_for_header_and_preserves_sibling():
    first = _section(_record(0x22, _TIMING * 4), _record(0x6D, bytes(15)), following=1)
    doc = _document(first, _section(_record(0x22, _TIMING), product=0))
    with pytest.raises(ValueError, match="space"):
        _add(doc, 149000, create=True)
    updated = _add(doc, 149000, record_index=0)
    assert updated.displayid.length == 121 and updated.raw[256:] == doc.raw[256:]
    with pytest.raises(ValueError, match="selection"):
        _add(replace(doc, displayid_index=2), record_index=0)


def test_reordering_carries_revision_and_units_across_records():
    older = _record(3, _timing(14850), 1)
    later = _record(0x22, _timing(297001), 10)
    doc = _did(older, _UNRELATED, later)
    a, b = doc.displayid.timings
    assert a.preferred and not a.ycbcr420 and a.pixel_clock_khz == 148500
    assert b.ycbcr420 and b.dsc_passthrough and not b.preferred
    reordered = move_displayid_timing(doc, 1, 0)
    assert [r.wire for r in displayid_records(reordered.displayid.raw)] == [later, _UNRELATED, older]
    assert [t.pixel_clock_khz for t in reordered.displayid.timings] == [297001, 148500]
    assert move_displayid_timing(reordered, 0, 1).raw == doc.raw


def test_inserting_incompatible_bit_seven_splits_at_the_physical_slot():
    doc = _did(_record(0x22, _TIMING + _timing(148501), 1))
    result = _add(doc, 148502, ycbcr420=True, index=1)
    assert [r.revision for r in result.displayid.data_blocks] == [1, 2, 1]
    assert [t.preferred for t in result.displayid.timings] == [True, False, True]
    assert [t.ycbcr420 for t in result.displayid.timings] == [False, True, False]
    assert [t.pixel_clock_khz for t in result.displayid.timings] == [148500, 148502, 148501]
    with pytest.raises(ValueError, match="4:2:0"):
        set_displayid_timing(result, 0, ycbcr420=True)
    with pytest.raises(ValueError, match="preferred"):
        set_displayid_timing(result, 1, preferred=True)
    changed = set_displayid_timing(result, 1, ycbcr420=False, stereo=2, aspect_code=6, interlaced=True)
    assert changed.displayid.data_blocks[1].payload[3] == 0x56
    assert changed.displayid.timings[1].interlaced
    assert changed.displayid.timings[1].refresh_rate == 2 * changed.displayid.timings[1].frame_rate


def test_descriptor_stride_preserves_extension_bytes_without_misalignment():
    payload = _TIMING + b"\xa5" + _timing(148501) + b"\xb6"
    doc = _did(_record(0x22, payload, 0x1A))
    a, b = doc.displayid.timings
    assert (a.offset, b.offset) == (8, 29)
    assert (a.extra, b.extra) == (b"\xa5", b"\xb6")
    assert a.dsc_passthrough and b.ycbcr420 and b.pixel_clock_khz == 148501
    warning, = doc.displayid.parse_warnings
    assert "descriptor extension reserved" in warning
    assert [(slot, s.pixel_clock_khz) for slot, s, _ in displayid_signals(0x22, 0x1A, payload)] == [
        (0, 148500), (1, 148501),
    ]
    changed = set_displayid_timing(doc, 1, pixel_clock_khz=100000)
    first, second = changed.displayid.timings
    assert first == a
    assert second.extra == b"\xb6" and second.pixel_clock_khz == 100000
    assert second.dsc_passthrough and second.ycbcr420
    assert changed.displayid.data_blocks[0].payload[24:] == payload[24:]
    assert set_displayid_product_type(doc, 4).displayid.data_blocks[0].payload == payload


def test_bad_timing_does_not_hide_later_records_or_shift_edits():
    doc = _did(_record(0x22, bytes(20) + _TIMING))
    item, = doc.displayid.timings
    assert item.slot == 1 and item.offset == 28
    assert doc.displayid.parse_warnings
    with pytest.raises(ValueError, match="geometry"):
        set_displayid_timing(doc, 0, h_active=2560)


@pytest.mark.parametrize("change", [
    {"h_blank": 131}, {"v_blank": 8}, {"h_front_porch": 32769}, {"v_front_porch": 32769},
    {"h_sync_width": 65537}, {"v_sync_width": 65537}, {"h_active": 65537},
    {"h_blank": 280, "h_blanking": 280}, {"v_blank": 45, "v_blanking": 45},
    {"pixel_clock_khz": True}, {"h_sync_positive": 1}, {"preferred": 0}, {"stereo": 3}, {"aspect_code": 9},
])
def test_merged_geometry_and_field_types(change):
    doc = _did(_record(0x22, _TIMING))
    with pytest.raises(ValueError):
        set_displayid_timing(doc, 0, **change)
    assert doc.displayid.data_blocks[0].payload == _TIMING


def test_porch_high_bit_is_polarity():
    doc = _did(_record(0x22, _TIMING))
    result = set_displayid_timing(doc, 0, h_front_porch=32768, h_blank=65536, h_sync_positive=False,
                                  v_front_porch=32768, v_blank=65536)
    raw = result.displayid.data_blocks[0].payload
    assert raw[8:10] == b"\xff\x7f" and raw[16:18] == b"\xff\xff"
    assert result.displayid.timings[0].v_front_porch == 32768
    with pytest.raises(ValueError, match="multiple of 10"):
        _add(_did(version=0x13), 148501)


def test_capacity_and_truncated_neighbor_rejection():
    with pytest.raises(ValueError, match="space"):
        _add(_did(_record(0x6E, bytes(96))))
    damaged = _did(_record(0x22, _TIMING), _record(0x21, bytes(28)))
    assert damaged.displayid.parse_warnings
    # Unrelated malformed record does not block removing the valid timing (D2.28),
    # while targeting the malformed record itself still raises.
    assert not remove_displayid_timing(damaged, 0).displayid.timings
    with pytest.raises(ValueError, match="29 bytes"):
        set_displayid_parameters(damaged, gamma=2.0)
    future = _record(0x21, bytes(30), 2)
    doc = _did(_record(0x22, _TIMING), future)
    assert doc.displayid.display_params is None and doc.displayid.parse_warnings
    result = remove_displayid_timing(doc, 0)
    assert displayid_records(result.displayid.raw)[0].wire == future
    with pytest.raises(ValueError, match="Unsupported"):
        set_displayid_parameters(result, gamma=2.0)


@pytest.mark.parametrize(("width", "height", "expected"), [
    (100, 100, 0), (1280, 1024, 1), (640, 480, 2), (1280, 768, 3), (2560, 1440, 4),
    (1920, 1200, 5), (5120, 2160, 6), (4096, 2160, 7), (1366, 768, 8),
])
def test_exact_aspect_code(width, height, expected):
    assert displayid_aspect_code(width, height) == expected


@pytest.mark.parametrize(("version", "tag", "maker", "vendor"), [
    (0x13, 0, "ACM", b"ACM"), (0x20, 0x20, "AB-CD-EF", b"\xab\xcd\xef"),
])
def test_create_identity_and_resize_multibyte_name(version, tag, maker, vendor):
    doc = _did(_UNRELATED, version=version)
    name = "écran" if version == 0x13 else "Screen"
    result = set_displayid_product_identity(
        doc, manufacturer=maker, product_code=0xABCD, serial_number=0x10203040,
        model_year=2026, week=255, model_string=name, create=True,
    )
    wire = vendor + bytes.fromhex("cdab 40302010 ff 1a 06") + name.encode()
    assert [r.wire for r in displayid_records(result.displayid.raw)] == [_record(tag, wire), _UNRELATED]
    ident = result.displayid.product_identity
    assert ident.manufacturer == maker and ident.is_model_year and ident.model_year == 2026
    assert set_displayid_product_identity(result, model_string=name).raw == result.raw
    renamed = set_displayid_product_identity(result, model_string="", week=35)
    assert renamed.displayid.data_blocks[0].payload == wire[:9] + b"\x23\x1a\x00"
    assert displayid_records(renamed.displayid.raw)[1].wire == _UNRELATED
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_product_identity(_did(_record(tag, wire), _record(tag, wire), version=version), week=25)


def test_displayid_13_preserves_inherited_utf8_but_requires_ascii_for_new_names():
    from edid_wizard.editor import edit_document
    from edid_wizard.validation import validate_candidate, validate_export
    from tests.test_base_extensions import _declaration_source

    def profile(name, week=20):
        identity = b"ACM" + bytes.fromhex("3412 01000000") + bytes((week, 24, len(name))) + name
        return _declaration_source(_section(_record(0, identity + b"\xa5"), version=0x12))

    def change(raw, **params):
        return edit_document(raw, [{"type": "set_displayid_product_identity", "extension": 1, "params": params}]).raw

    original = profile(b"\xc3\x89cran")
    doc = parse_edid(original)
    name = doc.displayid.product_identity.model_string
    assert name == "Écran" and any("ASCII" in message for message in doc.displayid.parse_warnings)
    assert set_displayid_product_identity(doc, model_string=name).raw == original
    assert change(original, week=21, model_string=name) == change(original, week=21) == profile(b"\xc3\x89cran", 21)
    assert change(original, model_string="Screen") == profile(b"Screen")
    for check in (validate_export, validate_candidate):
        check(original, profile(b"\xc3\x89cran", 21))
        check(original, profile(b"Screen"))
        with pytest.raises(ValueError, match="ASCII"):
            check(original, profile(b"\xc3\xa9cran"))
        with pytest.raises(ValueError, match="ASCII"):
            check(profile(b"Screen"), original)
    with pytest.raises(ValueError, match="ASCII"):
        change(original, model_string="écran")
    with pytest.raises(ValueError, match="ASCII"):
        set_displayid_product_identity(
            _did(version=0x12), manufacturer="ACM", product_code=1, model_year=2024, model_string=name, create=True,
        )


@pytest.mark.parametrize("change", [
    {"week": 55}, {"week": -1}, {"week": True}, {"serial_number": 2**32}, {"model_year": 2256},
    {"product_code": 65536}, {"manufacturer": "ACM"}, {"model_string": "\x00"}, {"model_string": "é"},
    {"week": 53}, {"week": 54}, {"model_year": 2014}, {"model_string": "x" * 107},
])
def test_v2_identity_rejects_ambiguous_fields(change):
    doc = _did(_record(0x20, bytes(12)))
    with pytest.raises(ValueError):
        set_displayid_product_identity(doc, **change)


def test_parameter_fields_and_depth_nibbles():
    result = set_displayid_parameters(
        _did(version=0x13), create=True, h_image_size_um=612300, v_image_size_um=344400,
        h_pixel_count=3840, v_pixel_count=2160, color_depth=12, native_color_depth=10,
        gamma=2.2, aspect_ratio=1.78, feature_bits=0x80,
    )
    assert result.displayid.data_blocks[0].payload == bytes.fromhex("eb17 740d 000f 7008 80 78 4e b9")
    cleared = set_displayid_parameters(result, clear_gamma=True, native_color_depth=16)
    assert cleared.displayid.display_params.gamma is None
    assert cleared.displayid.data_blocks[0].payload[-3:] == bytes.fromhex("ff 4e bf")
    with pytest.raises(ValueError, match="gamma"):
        set_displayid_parameters(result, gamma=2.2, clear_gamma=True)


_PRIMARIES = [0.625, 0.3125, 0.25, 0.625, 0.125, 0.0625, 0.3125, 0.328125]


def test_v2_parameters_preserve_units_chromaticity_and_half_precision():
    result = set_displayid_parameters(
        _did(), create=True, h_pixel_count=2560, v_pixel_count=1440,
        chromaticity=_PRIMARIES, max_luminance=300, min_luminance=0.125,
        native_color_depth=10, technology=2, dark_theme=True, gamma=2.4,
    )
    record, = result.displayid.data_blocks
    assert record.revision == 1
    assert record.payload[9:21] == bytes.fromhex("000a50 0004a0 000210 000554")
    assert record.payload[21:] == bytes.fromhex("b05c 0080 0030 a3 8c")
    params = result.displayid.display_params
    assert params.chromaticity == tuple(_PRIMARIES)
    assert params.min_luminance == 0.125 and params.max_luminance == 300 and params.peak_luminance is None
    assert params.native_color_depth == 10 and params.technology == 2 and params.dark_theme
    unit_mm = _did(_record(0x21, record.payload, 0x81))
    changed = set_displayid_parameters(unit_mm, h_image_size_um=630000)
    assert changed.displayid.data_blocks[0].payload[:2] == b"\x76\x02"
    assert changed.displayid.display_params.h_image_size_um == 630000
    with pytest.raises(ValueError, match="1000"):
        set_displayid_parameters(unit_mm, v_image_size_um=360100)


@pytest.mark.parametrize("change", [
    {"native_color_depth": 14}, {"chromaticity": [1.0] * 8}, {"chromaticity": [0.1] * 8},
    {"chromaticity": [0.0] * 6}, {"gamma": float("nan")}, {"gamma": 2.345},
    {"gamma": 3.55}, {"min_luminance": 0.1}, {"min_luminance": -0.0},
    {"technology": 3}, {"color_depth": 10}, {"h_pixel_count": 1024},
    {"aspect_ratio": 1.7}, {"h_image_size_um": 12345}, {"h_image_size_um": 6553600},
])
def test_reject_nonrepresentable_parameters(change):
    doc = _did(_record(0x21, bytes(29)))
    with pytest.raises(ValueError):
        set_displayid_parameters(doc, **change)


@pytest.mark.parametrize(("version", "maker", "vendor"), [
    (0x12, "ACM", b"ACM"), (0x13, "ACM", b"ACM"), (0x20, "01-23-45", bytes.fromhex("012345")),
])
def test_tile_topology_six_bit_grid_and_identity(version, maker, vendor):
    doc = set_displayid_tiled_topology(
        _did(version=version), create=True, columns=50, rows=35, column=32, row=19,
        tile_width=1920, tile_height=1080, manufacturer=maker, product_code=0xABCD,
        serial_number=0x10203040, single_enclosure=True, single_tile_behavior=3,
        partial_tile_behavior=1, pixel_multiplier=5, top_bezel=2, bottom_bezel=3, right_bezel=4, left_bezel=1,
    )
    wire = bytes.fromhex("cb 12 03 e9 7f07 3704 05 02 03 04 01") + vendor + bytes.fromhex("cdab 40302010")
    assert doc.displayid.data_blocks[0].payload == wire
    tile = doc.displayid.tiled_topology
    assert (tile.columns, tile.rows, tile.column, tile.row) == (50, 35, 32, 19)
    assert tile.tile_width == 1920 and tile.tile_height == 1080 and tile.manufacturer == maker
    assert tile.pixel_multiplier == 5 and tile.single_enclosure
    moved = set_displayid_tiled_topology(doc, column=49, row=34)
    assert moved.displayid.data_blocks[0].payload == wire[:2] + b"\x12\xee" + wire[4:]
    if version < 0x20:
        zero = set_displayid_tiled_topology(doc, serial_number=0)
        assert zero.displayid.tiled_topology.serial_number == 0
        assert zero.displayid.data_blocks[0].payload == wire[:-4] + bytes(4)
    else:
        with pytest.raises(ValueError, match="serial_number"):
            set_displayid_tiled_topology(doc, serial_number=0)
    for change in ({"columns": 32}, {"row": 35}, {"pixel_multiplier": 0}, {"rows": 65},
                   {"serial_number": -1}, {"serial_number": 1 << 32}):
        with pytest.raises(ValueError):
            set_displayid_tiled_topology(doc, **change)


@pytest.mark.parametrize("version", [0x12, 0x13])
def test_legacy_tile_diagnostics_preserve_unrelated_edits_and_allow_repair(version):
    def tile(caps, location=0, multiplier=0):
        data = bytes([caps, 0x11, location, 0]) + bytes.fromhex("7f07 3704")
        data += bytes([multiplier]) + bytes.fromhex("01020304 414243 0100 01000000")
        return _record(0x12, data)

    original = _did(_UNRELATED, tile(0x9F), version=version)
    parsed = original.displayid.tiled_topology
    assert (parsed.single_tile_behavior, parsed.partial_tile_behavior, parsed.top_bezel) == (7, 3, 1)
    for issue in ("single-tile behavior 7", "partial-tile behavior 3", "bezel sizes set without"):
        assert any(issue in warning for warning in original.parse_warnings)
    moved = set_displayid_tiled_topology(original, column=1)
    assert moved.raw[128:] == _section(_UNRELATED, tile(0x9F, 0x10), version=version)
    assert moved.displayid.parse_warnings == original.displayid.parse_warnings
    with pytest.raises(ValueError, match="pixel multiplier"):
        set_displayid_tiled_topology(moved, top_bezel=5)
    repaired = set_displayid_tiled_topology(
        moved, single_tile_behavior=3, partial_tile_behavior=1, pixel_multiplier=1,
    )
    assert repaired.raw[128:] == _section(_UNRELATED, tile(0xCB, 0x10, 1), version=version)
    assert not repaired.displayid.parse_warnings


def test_single_enclosure_requires_multiplier_even_with_zero_bezels():
    fields = dict(columns=2, rows=1, column=0, row=0, tile_width=1920, tile_height=1080,
                  product_code=1, serial_number=1, create=True, single_enclosure=True)
    doc = _did(_UNRELATED)
    with pytest.raises(ValueError, match="pixel multiplier"):
        set_displayid_tiled_topology(doc, manufacturer="01-23-45", **fields)
    valid = set_displayid_tiled_topology(doc, manufacturer="01-23-45", pixel_multiplier=1, **fields)
    expected = bytes.fromhex("c0 10 00 00 7f07 3704 01 00000000 012345 0100 01000000")
    assert valid.raw[128:] == _section(_UNRELATED, _record(0x28, expected))
    with pytest.raises(ValueError, match="pixel multiplier"):
        set_displayid_tiled_topology(valid, pixel_multiplier=0)
    separate = set_displayid_tiled_topology(valid, single_enclosure=False, pixel_multiplier=0)
    assert set_displayid_tiled_topology(separate, single_enclosure=True, pixel_multiplier=1).raw == valid.raw
    legacy = set_displayid_tiled_topology(_did(version=0x13), manufacturer="ABC", **fields)
    assert legacy.displayid.tiled_topology.single_enclosure
    assert legacy.displayid.tiled_topology.pixel_multiplier == 0
    with pytest.raises(ValueError, match="multiple enclosures"):
        set_displayid_tiled_topology(legacy, single_enclosure=False)
    multiple = set_displayid_tiled_topology(legacy, single_enclosure=False, pixel_multiplier=1)
    assert multiple.displayid.data_blocks[0].payload[0] == 0x40
    assert set_displayid_tiled_topology(multiple, single_enclosure=True, pixel_multiplier=0).raw == legacy.raw


@pytest.mark.parametrize("grid", [0x01, 0x10])
@pytest.mark.parametrize(("version", "tag", "caps", "vendor"), [
    (0x12, 0x12, 0x98, "414243"), (0x20, 0x28, 0x18, "012345"),
])
def test_two_tile_partial_behavior_is_ignored_until_the_grid_changes(grid, version, tag, caps, vendor):
    data = bytes([caps, grid]) + bytes.fromhex(f"0000 7f07 3704 00 00000000 {vendor} 0100 01000000")
    original = _did(_record(tag, data), version=version)
    assert original.displayid.tiled_topology.partial_tile_behavior == 3
    assert not any("partial-tile" in issue for issue in original.displayid.parse_warnings)
    assert set_displayid_tiled_topology(original, partial_tile_behavior=3).raw == original.raw
    for columns in (3, 18):  # 18 × 1 and 2 × 1 have the same low grid byte.
        with pytest.raises(ValueError, match="partial-tile"):
            set_displayid_tiled_topology(original, columns=columns)
    updated = set_displayid_tiled_topology(original, columns=3, partial_tile_behavior=1)
    assert updated.displayid.tiled_topology.partial_tile_behavior == 1


@pytest.mark.parametrize(("caps", "multiplier", "bezel"), [
    (4, 0, 0), (7, 0, 0), (16, 0, 0), (24, 0, 0), (32, 0, 0),
    (64, 0, 0), (128, 0, 0), (0, 1, 0), (0, 0, 1),
])
def test_invalid_tile_fields_remain_inspectable(caps, multiplier, bezel):
    data = bytes([caps]) + bytes.fromhex("20 00 00 7f07 3704") + bytes([multiplier, bezel])
    record = Record(5, 0x28, data + bytes.fromhex("000000 012345 0100 01000000"), 0)
    original = _did(record.wire)
    assert original.displayid.parse_warnings
    assert original.displayid.data_blocks[0].payload == record.payload
    assert original.raw[128:] == _section(record.wire)
    with pytest.raises(ValueError):
        validate_displayid_record(record, content=True)


@pytest.mark.parametrize("method", [
    "020000", "020001", "020100", "020101", "0902 00010203040506ff",
    "020300", "020305", "03040300", "0304ffff", "020500", "01ff",
])
def test_stereo_method_parameters_and_timing_lists(method):
    payload = bytes.fromhex(method)
    codes = bytes([31, *range(1, 32), 0x41, 16, 0x81, 1])
    for flags in (0, 0x40, 0x80, 0xC0):
        record = Record(5, 0x27, payload + (codes if flags & 0x40 else b""), flags)
        validate_displayid_record(record, content=True)
        original = _did(record.wire)
        assert not original.displayid.parse_warnings
        assert set_displayid_product_type(original, 3).raw[128:] == _section(record.wire, product=3)


@pytest.mark.parametrize("method", [
    "020002", "020180", "020306", "020307", "020308", "03040000", "03040200", "020501", "020580",
])
def test_stereo_parameter_errors_keep_the_raw_record(method):
    record = Record(5, 0x27, bytes.fromhex(method), 0)
    validate_displayid_record(record)
    with pytest.raises(ValueError, match="DisplayID"):
        validate_displayid_record(record, content=True)
    original = _did(record.wire)
    assert original.displayid.parse_warnings
    assert original.displayid.data_blocks[0].payload == record.payload


@pytest.mark.parametrize(("flags", "tail"), [
    (0, "0110"), (0x40, ""), (0x80, "4110"), (0xC0, "2110"), (0x40, "c110"), (0x40, "41108201"),
])
def test_stereo_list_selector_and_boundary(flags, tail):
    record = Record(5, 0x27, bytes.fromhex("020000" + tail), flags)
    with pytest.raises(ValueError, match="stereo timing list"):
        validate_displayid_record(record, content=True)


@pytest.mark.parametrize(("tag", "flags"), [(0x27, 0x08), (0x27, 0x20), (0x28, 0x08), (0x28, 0x80)])
def test_stereo_and_tile_reserved_header_bits_do_not_hide_known_fields(tag, flags):
    tile = bytes.fromhex("00 10 00 00 7f07 3704 00 00000000 012345 0100 01000000")
    record = Record(5, tag, tile if tag == 0x28 else bytes.fromhex("01ff"), flags)
    inspected = _did(record.wire)
    assert inspected.displayid.data_blocks[0].payload == record.payload
    assert any("reserved header" in warning for warning in inspected.displayid.parse_warnings)
    if tag == 0x28:
        assert inspected.displayid.tiled_topology.columns == 2
    with pytest.raises(ValueError, match="reserved header"):
        validate_displayid_record(record, content=True)
    future = Record(5, tag, b"opaque", flags | 1)
    validate_displayid_record(future)
    assert _did(future.wire).displayid.data_blocks[0].payload == b"opaque"


@pytest.mark.parametrize(("family", "size", "tag"), [("dmt", 10, 7), ("cta", 8, 8)])
def test_1x_bitmaps_use_physical_bits(family, size, tag):
    doc = set_displayid_codes(_did(version=0x13), [1, 8, 9, 16], family=family, bitmap=True, create=True)
    record, = doc.displayid.data_blocks
    assert record.tag == tag and record.payload == b"\x81\x81" + bytes(size - 2)
    assert doc.displayid.code_lists[0].codes == [1, 8, 9, 16]
    assert [t.slot for t in doc.displayid.enumerated_timings] == [0, 7, 8, 15]
    assert [t.offset for t in doc.displayid.enumerated_timings] == [8, 8, 9, 9]
    with pytest.raises(ValueError, match="code"):
        set_displayid_codes(doc, [size * 8 + 1], family=family, bitmap=True)


@pytest.mark.parametrize(("family", "size", "tag"), [("dmt", 10, 7), ("cta", 8, 8)])
def test_displayid_13_expands_only_changed_bitmaps_and_respects_section_space(family, size, tag):
    from edid_wizard.validation import validate_candidate, validate_export
    from tests.test_base_extensions import _declaration_source

    compact = _record(tag, b"\x09")
    full = _record(tag, b"\x08" + bytes(size - 1))

    def set_codes(doc, codes):
        return set_displayid_codes(doc, codes, family=family, bitmap=True)

    def profile(bitmap, product=2):
        return _declaration_source(_section(bitmap, version=0x12, product=product))

    source = profile(compact)
    old = parse_edid(source)
    assert any(f"bitmap requires {size} bytes" in issue for issue in old.displayid.parse_warnings)
    assert set_codes(old, [4, 1]).raw == source
    assert set_displayid_product_type(old, 3).raw == profile(compact, 3)
    assert set_codes(old, [4]).raw == profile(full)
    for check in (validate_export, validate_candidate):
        check(source, profile(full))
        with pytest.raises(ValueError, match="bitmap requires"):
            check(source, profile(_record(tag, b"\x08")))
    validate_export(source, profile(compact, 3))

    # A header and a text block share the final bytes with the repaired bitmap.
    fits = _record(0x0B, b"A" * (115 - size))
    crowded = _record(0x0B, b"A" * (116 - size))
    assert set_codes(_did(compact, fits, version=0x12), [4]).displayid.raw == _section(full, fits, version=0x12)
    original = _did(compact, crowded, version=0x12)
    with pytest.raises(ValueError, match="Not enough space in DisplayID"):
        set_codes(original, [4])
    assert set_codes(original, [1, 4]).raw == original.raw
    for version in (0x10, 0x11, 0x13):
        compatible = _did(compact, version=version)
        assert set_codes(compatible, [4]).displayid.raw == _section(_record(tag, b"\x08"), version=version)


def test_refresh_cap_pads_a_changed_displayid_13_bitmap_only():
    from edid_wizard.modifier.goals import cap_refresh
    from tests.test_base_extensions import _declaration_source

    # DMT 04h runs at 60 Hz and 06h at 75 Hz. The cap leaves only 04h.
    for version, width in ((0x12, 10), (0x13, 1)):
        mixed = _section(_record(7, b"\x28"), version=version)
        original = parse_edid(_declaration_source(mixed))
        assert cap_refresh(original, 90).displayid.raw == mixed
        capped = cap_refresh(original, 65)
        assert capped.displayid.raw == _section(_record(7, b"\x08" + bytes(width - 1)), version=version)


@pytest.mark.parametrize("invalid", [b"", b"A", b"AB", b"\x00BC", b"AB\xff"])
def test_displayid_13_vendor_prefix_is_required_for_new_checked_records(invalid):
    from edid_wizard.validation import validate_candidate, validate_export
    from tests.test_base_extensions import _declaration_source

    def profile(data, *, version=0x12, revision=0, product=2):
        return _declaration_source(_section(_record(0x7F, data, revision), version=version, product=product))

    original = profile(b"ABC")
    broken = profile(invalid)
    assert any("three-letter vendor ID" in issue for issue in parse_edid(broken).parse_warnings)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="three-letter vendor ID"):
            check(original, broken)
    validate_export(broken, original)
    validate_export(broken, profile(invalid, product=3))
    validate_export(original, profile(b"ABC\xfe"))
    for options in ({"version": 0x13}, {"revision": 1}):
        inherited = profile(invalid, **options)
        assert not any("three-letter vendor ID" in issue for issue in parse_edid(inherited).parse_warnings)
        validate_export(inherited, profile(invalid, product=3, **options))


def test_code_lists_preserve_ordinal_width_and_flags():
    first = _record(0x23, b"\x10", 0x40)
    second = _record(0x23, b"\x10\x00", 0x49)
    doc = _did(first, _UNRELATED, second)
    updated = set_displayid_codes(doc, [97, 16], family="cta", occurrence=1)
    expected = _record(0x23, bytes.fromhex("6100 1000"), 0x49)
    assert [r.wire for r in displayid_records(updated.displayid.raw)] == [first, _UNRELATED, expected]
    assert [t.h_active for t in updated.displayid.enumerated_timings] == [1920, 3840, 1920]
    assert updated.displayid.code_lists[1].wide
    cleared = set_displayid_codes(updated, [], occurrence=1, family="cta")
    assert [r.wire for r in displayid_records(cleared.displayid.raw)] == [first, _UNRELATED]
    with pytest.raises(ValueError, match="Unsupported"):
        set_displayid_codes(_did(_record(0x23, b"\x10", 0x42)), [16], family="cta")


def test_unknown_code_preserved_with_warning_and_known_following_code():
    raw = bytes.fromhex("ffff 1000")
    doc = _did(_record(0x23, raw, 0x49))
    assert doc.displayid.code_lists[0].codes == [65535, 16] and doc.displayid.parse_warnings
    valid, = doc.displayid.enumerated_timings
    assert (valid.code, valid.slot, valid.offset) == (16, 1, 10)
    with pytest.raises(ValueError, match="Unknown"):
        list(displayid_signals(0x23, 0x49, raw))


@pytest.mark.parametrize(("family", "code", "width"), [("dmt", 4, 640), ("cta", 16, 1920), ("hdmi", 1, 3840)])
@pytest.mark.parametrize(("version", "tag"), [(0x13, 6), (0x20, 0x23)])
def test_standard_list_constructors(version, tag, family, code, width):
    doc = set_displayid_codes(_did(version=version), [code], family=family, create=True)
    assert doc.displayid.data_blocks[0].tag == tag
    assert doc.displayid.code_lists[0].family == family
    assert doc.displayid.enumerated_timings[0].h_active == width
    for invalid in ([0], [True], [code, code], [65536], [0xFF]):
        with pytest.raises(ValueError):
            set_displayid_codes(doc, invalid, family=family)


def test_type_vi_mixed_descriptor_stride_and_optional_image():
    short = bytes.fromhex("134402 7f87 3784 1757012b 2c0304")
    extended = bytes.fromhex("1344c2 7f87 3784 1757012b 2c0304 80 63 10")
    doc = _did(_record(0x13, short + extended + short), version=0x13)
    a, b, c = doc.displayid.enumerated_timings
    assert [a.offset, b.offset, c.offset] == [8, 22, 39]
    assert b.pixel_clock_khz == 148500 and b.sync == (88, 44, 4, 5, 1, 1)
    assert b.preferred and b.refresh_rate == 60
    assert (b.h_image_size_mm, b.v_image_size_mm) == (300, 200)
    assert a.h_image_size_mm is c.v_image_size_mm is None
    assert not a.preferred and not c.preferred
    with pytest.raises(ValueError, match="Truncated"):
        tuple(displayid_slots(0x13, 0, short + extended[:-1]))


@pytest.mark.parametrize(("version", "tag", "data"), [
    (0x13, 0x11, "9000 7f07 3704 3b"), (0x20, 0x24, "12 7f07 3704 3b"),
    (0x20, 0x2A, "12 7f07 3704 3b"),
])
def test_formula_preserves_nominal_and_alternate_rates(version, tag, data):
    doc = _did(_record(tag, bytes.fromhex(data)), version=version)
    t, = doc.displayid.enumerated_timings
    assert t.alternate_rate and t.nominal_hz == 60 and t.refresh_rate == 60
    assert (t.h_active, t.v_active) == (1920, 1080)
    assert (t.pixel_clock_khz, t.h_total, t.v_total) == (133320, 2000, 1111)
    assert t.preferred is (tag == 0x11)


def test_type_x_extended_rates_and_blanking():
    first = _record(0x2A, bytes.fromhex("83 7f07 3704 3b 01"), 0x10)
    second = _record(0x2A, bytes.fromhex("9b 7f07 3704 3b 18 01"), 0x20)
    a, b = _did(first, second).displayid.enumerated_timings
    assert a.nominal_hz == 316 and a.h_total == 2000 and a.v_total == 1264
    assert a.pixel_clock_khz == 799128 and a.ycbcr420
    assert b.nominal_hz == 60 and b.h_total == 2072 and b.v_total == 1100
    assert b.pixel_clock_khz == 136800 and b.sync == (8, 32, 2, 8, 1, 0)
    assert b.ycbcr420 and not b.alternate_rate


def test_adaptive_sync_and_dynamic_range():
    dynamic = _record(0x25, bytes.fromhex("ff0000 ffff0f 30 42 01"), 1)
    adaptive = _record(0x2B, bytes.fromhex("05 0a 30 41 01 05"), 0)
    section = _did(dynamic, adaptive).displayid
    limits, = section.timing_ranges
    assert limits.min_clock_khz == 256 and limits.max_clock_khz == 1048576
    assert limits.min_hz == 48 and limits.max_hz == 322
    capabilities, = section.adaptive_sync
    assert capabilities.native and capabilities.adaptive_vtotal and capabilities.seamless
    assert capabilities.min_hz == 48 and capabilities.max_hz == 322
    assert capabilities.increase_ms == 2.5 and capabilities.decrease_ms == 1.25


def test_nested_cta_and_embedded_displayid_keep_physical_origins():
    # Native CTA VIC 16 followed by a Type VII timing in an extended CTA record.
    nested = b"\x41\x90\xf6\x22\x02" + _TIMING
    doc = _did(_record(0x81, nested))
    a, b = doc.displayid.nested_cta_records
    assert (a.tag, a.offset, a.payload) == (2, 8, b"\x90")
    assert (b.tag, b.offset, b.payload) == (7, 10, nested[3:])
    vid, embedded = doc.displayid.enumerated_timings
    assert (vid.offset, vid.code, vid.h_active) == (8, 16, 1920)
    assert embedded.offset == 10 and embedded.pixel_clock_khz == 148500
    detailed, other = decode_displayid_records((Record(b.offset, b.payload[0], b.payload[2:], b.payload[1]),))
    assert not other and detailed[0].ycbcr420 and detailed[0].offset == 13
    result = _add(doc)
    assert result.displayid.data_blocks[0].payload == nested
    with pytest.raises(ValueError, match="No timing"):
        set_displayid_timing(doc, 0, h_active=3840)


@pytest.mark.parametrize(("tag", "flags", "size"), [
    (0, 0, 11), (1, 0, 11), (3, 0, 19), (4, 0, 10), (5, 0, 4), (7, 0, 11), (8, 0, 9),
    (9, 0, 14), (0x0F, 0, 9), (0x11, 0, 6), (0x12, 0, 21), (0x13, 0, 13),
    (0x20, 0, 11), (0x21, 0, 28), (0x22, 0x10, 20), (0x23, 8, 1), (0x24, 0, 5),
    (0x25, 0, 8), (0x26, 0, 8), (0x28, 0, 21), (0x29, 0, 15),
    (0x2A, 0x20, 7), (0x2A, 0x30, 9), (0x2B, 0x10, 6),
])
def test_record_size_shared_by_edit_and_validation(tag, flags, size):
    record = Record(5, tag, bytes(size), flags)
    with pytest.raises(ValueError):
        validate_displayid_record(record)
    doc = _did(record.wire, version=0x13 if tag < 0x20 else 0x20)
    assert doc.displayid.parse_warnings and doc.displayid.data_blocks[0].payload == record.payload
    if tag in (3, 0x22):
        with pytest.raises(ValueError):
            _add(doc)
    else:
        # Unrelated malformed records do not block adding a valid timing (D2.28).
        assert _add(doc).displayid.timings


# DisplayID 2.1a Table 4-55 and the example on p.146, encoded independently.
_SDR_EXAMPLE = bytes.fromhex("2e 00 06 00 45 d0 5f dc 65")


def test_brightness_range_does_not_replace_native_luminance():
    native = _record(0x21, bytes(21) + bytes.fromhex("d063 dc65 662e 00 78"))
    doc = _did(native, _SDR_EXAMPLE, version=0x21)
    panel = doc.displayid.display_params
    assert (panel.max_luminance, panel.peak_luminance, panel.min_luminance) == (1000, 1500, 0.0999755859375)
    bounds, = doc.displayid.brightness_ranges
    assert bounds.record_index == 1
    assert (bounds.min_sdr_luminance, bounds.max_suggested_sdr_luminance, bounds.max_boost_sdr_luminance) == (
        5, 500, 1500,
    )
    updated = set_displayid_parameters(doc, max_luminance=800)
    assert updated.displayid.display_params.max_luminance == 800
    assert displayid_records(updated.displayid.raw)[1].wire == _SDR_EXAMPLE
    assert updated.displayid.brightness_ranges == [bounds]


@pytest.mark.parametrize("levels,expected", [
    ("0080 d05f dc65", (None, 500, 1500)),
    ("0045 0080 dc65", (5, None, 1500)),
    ("0045 d05f 0080", (5, 500, None)),
    ("0080 0080 0080", (None, None, None)),
    ("0100 d05f dc65", (2 ** -24, 500, 1500)),  # Smallest positive binary16 subnormal.
])
def test_sdr_negative_zero_is_independent_in_each_field(levels, expected):
    record = Record(5, 0x2E, bytes.fromhex(levels), 0)
    validate_displayid_record(record, content=True)
    doc = _did(record.wire, version=0x21)
    assert doc.displayid.display_params is None
    bounds, = doc.displayid.brightness_ranges
    assert (bounds.min_sdr_luminance, bounds.max_suggested_sdr_luminance, bounds.max_boost_sdr_luminance) == expected


@pytest.mark.parametrize("levels,reason", [
    ("0045 d05f dc", "6 bytes"), ("0045 d05f dc65 00", "6 bytes"),
    ("0000 d05f dc65", "brightness luminance"), ("0045 00bc dc65", "brightness luminance"),
    ("0045 d05f 007c", "brightness luminance"), ("ffff d05f dc65", "brightness luminance"),
])
def test_malformed_brightness_preserves_the_wire_and_the_next_record(levels, reason):
    bad = Record(5, 0x2E, bytes.fromhex(levels), 0)
    block = _did(bad.wire, _SDR_EXAMPLE, version=0x21).displayid
    assert block.data_blocks[0].payload == bad.payload
    assert any(reason in warning for warning in block.parse_warnings)
    bounds, = block.brightness_ranges
    assert bounds.record_index == 1 and bounds.max_boost_sdr_luminance == 1500
    with pytest.raises(ValueError, match=reason):
        validate_displayid_record(bad, content=True)


@pytest.mark.parametrize("flags", [0x08, 0x80])
def test_brightness_reserved_header_bits_are_readable_but_not_valid(flags):
    bad = Record(5, 0x2E, _SDR_EXAMPLE[3:], flags)
    block = _did(bad.wire, version=0x21).displayid
    assert any("reserved header" in warning for warning in block.parse_warnings)
    bounds, = block.brightness_ranges
    assert bounds.max_suggested_sdr_luminance == 500
    with pytest.raises(ValueError, match="reserved header"):
        validate_displayid_record(bad, content=True)


def test_future_brightness_revision_stays_opaque_even_with_a_familiar_size():
    future = _record(0x2E, _SDR_EXAMPLE[3:], 1)
    doc = _did(future, version=0x21)
    assert not doc.displayid.brightness_ranges
    assert displayid_records(set_displayid_product_type(doc, 3).displayid.raw)[0].wire == future


@pytest.mark.parametrize("version", [0x20, 0x21])
def test_brightness_create_uses_negative_zero_then_round_trips_the_table_example(version):
    source = _did(_UNRELATED, version=version)
    partial = set_displayid_brightness(source, create=True, max_suggested_sdr_luminance=500)
    unknowns = bytes.fromhex("2e 00 06 0080 d05f 0080")
    assert partial.displayid.raw == _section(_UNRELATED, unknowns, version=version)
    exact = set_displayid_brightness(partial, min_sdr_luminance=5, max_boost_sdr_luminance=1500)
    assert exact.raw == source.base.raw + _section(_UNRELATED, _SDR_EXAMPLE, version=version)
    assert set_displayid_brightness(exact, create=True, max_boost_sdr_luminance=1500) is exact
    restored = set_displayid_brightness(exact, clear_min_sdr_luminance=True, clear_max_boost_sdr_luminance=True)
    assert restored.raw == partial.raw
    assert source.displayid.raw == _section(_UNRELATED, version=version)


@pytest.mark.parametrize("field,value,offset", [
    ("min_sdr_luminance", 5, 3), ("max_suggested_sdr_luminance", 500, 5), ("max_boost_sdr_luminance", 1500, 7),
])
def test_brightness_clear_is_local_and_mutually_exclusive(field, value, offset):
    source = _did(_SDR_EXAMPLE)
    clear = f"clear_{field}"
    cleared = set_displayid_brightness(source, **{clear: True})
    expected = _SDR_EXAMPLE[:offset] + b"\x00\x80" + _SDR_EXAMPLE[offset + 2:]
    assert cleared.displayid.raw == _section(expected)
    assert getattr(cleared.displayid.brightness_ranges[0], field) is None
    assert set_displayid_brightness(cleared, **{field: value}).raw == source.raw
    with pytest.raises(ValueError, match=clear):
        set_displayid_brightness(source, **{field: value, clear: True})
    with pytest.raises(ValueError):
        set_displayid_brightness(source, **{clear: 1})


def test_brightness_targets_a_physical_record_in_one_section():
    first = _section(_SDR_EXAMPLE, following=1)
    second = _section(_SDR_EXAMPLE, _UNRELATED, _SDR_EXAMPLE, product=0)
    doc = _document(first, second).with_extension(2)
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_brightness(doc, min_sdr_luminance=6)
    for index in (-1, 1, 3, True):
        with pytest.raises(ValueError):
            set_displayid_brightness(doc, record_index=index, min_sdr_luminance=6, create=True)
    updated = set_displayid_brightness(doc, record_index=2, min_sdr_luminance=6)
    expected = bytes.fromhex("2e 00 06 0046 d05f dc65")
    assert updated.raw == doc.base.raw + first + _section(_SDR_EXAMPLE, _UNRELATED, expected, product=0)
    assert updated.displayid_index == 2
    assert doc.extension(2).raw == second


def test_brightness_rejects_unwritable_targets_without_creating_a_replacement():
    with pytest.raises(ValueError, match="No DisplayID record"):
        set_displayid_brightness(_did(), min_sdr_luminance=5)
    with pytest.raises(ValueError, match="record_index"):
        set_displayid_brightness(_did(), record_index=0, create=True, min_sdr_luminance=5)
    with pytest.raises(ValueError, match="version"):
        set_displayid_brightness(_did(version=0x13), create=True, min_sdr_luminance=5)
    with pytest.raises(ValueError, match="space"):
        set_displayid_brightness(_did(_record(0x6D, bytes(110))), create=True, min_sdr_luminance=5)
    for flags, payload in ((1, _SDR_EXAMPLE[3:]), (8, _SDR_EXAMPLE[3:]), (0, _SDR_EXAMPLE[3:-1])):
        wire = _record(0x2E, payload, flags)
        source = _did(wire)
        with pytest.raises(ValueError):
            set_displayid_brightness(source, create=True, min_sdr_luminance=5)
        assert source.displayid.raw == _section(wire)


@pytest.mark.parametrize("value", [0, -0.0, -1, 0.1, 2 ** -25, 65505, float("nan"), float("inf"), True, "5"])
def test_brightness_cannot_round_or_coerce_input(value):
    with pytest.raises(ValueError):
        set_displayid_brightness(_did(_SDR_EXAMPLE), min_sdr_luminance=value)


def test_brightness_accepts_exact_positive_binary16_boundaries():
    result = set_displayid_brightness(_did(_SDR_EXAMPLE), min_sdr_luminance=2 ** -24, max_boost_sdr_luminance=65504)
    assert result.displayid.raw == _section(bytes.fromhex("2e 00 06 0100 d05f ff7b"))


def test_brightness_cli_plan_and_inspection_agree_with_editor(tmp_path, capsys):
    from edid_wizard import cli
    from edid_wizard.editor import edit_document, editor_catalog, parse_operations
    from tests.test_delivery import _with_displayid

    operation = "set_displayid_brightness"
    spec = editor_catalog()["operations"][operation]["params"]
    assert spec["min_sdr_luminance"]["type"] == "float"
    assert spec["clear_max_boost_sdr_luminance"]["type"] == "bool"
    original = _with_displayid(_SDR_EXAMPLE)
    edited = bytes.fromhex("2e 00 06 8046 405e 0080")
    expected = _with_displayid(edited)
    source, target, plan = (tmp_path / name for name in ("source.bin", "out.bin", "plan.json"))
    source.write_bytes(original)
    steps = [
        {"type": operation, "extension": 1, "params": {"record_index": 0, "min_sdr_luminance": 6.5}},
        {"type": operation, "extension": 1, "params": {
            "max_suggested_sdr_luminance": 400, "clear_max_boost_sdr_luminance": True,
        }},
    ]
    assert edit_document(original, parse_operations(json.dumps(steps))).raw == expected
    command = ["modify", str(source), "-o", str(target), "--plan", str(plan), "--json"]
    # A conflict in step two cannot publish the valid first edit.
    steps[1]["params"]["max_boost_sdr_luminance"] = 1000
    plan.write_text(json.dumps(steps))
    assert cli.main([*command, "--yes"]) != 0 and not target.exists()
    capsys.readouterr()
    del steps[1]["params"]["max_boost_sdr_luminance"]
    plan.write_text(json.dumps(steps))
    assert cli.main([*command, "--dry-run"]) == 0 and not target.exists()
    preview = json.loads(capsys.readouterr().out)
    assert preview["can_activate"] and not preview["written"]
    assert cli.main([*command, "--yes"]) == 0
    assert json.loads(capsys.readouterr().out)["sha256"] == preview["sha256"]
    assert target.read_bytes() == expected and source.read_bytes() == original
    assert cli.main(["inspect", str(target), "--json"]) == 0
    extension, = json.loads(capsys.readouterr().out)["extensions"]
    assert extension["checksum_valid"] and extension["records"][0]["wire"] == edited.hex()
    assert extension["decoded"]["brightness_ranges"] == [{
        "record_index": 0, "min_sdr_luminance": 6.5, "max_suggested_sdr_luminance": 400,
        "max_boost_sdr_luminance": None,
    }]
