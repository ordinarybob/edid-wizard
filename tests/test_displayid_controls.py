"""Independent DisplayID interface, range and Adaptive-Sync wire vectors."""

import json

import pytest

from edid_wizard import cli
from edid_wizard.format import displayid_adaptive_rates, format_displayid
from edid_wizard.modifier.displayid import (
    move_displayid_descriptor,
    remove_displayid_descriptor,
    set_displayid_adaptive_sync,
    set_displayid_interface,
    set_displayid_range,
)
from edid_wizard.signals import inventory
from edid_wizard.validation import displayid_adaptive_ranges, validate_candidate, validate_draft, validate_export
from tests.test_base_extensions import _declaration_source
from tests.test_displayid_records import _UNRELATED, _did, _document, _record, _section

_IF1 = bytes.fromhex("14 14 07 0a 03 01 22 87 13 05")
_IF2 = bytes.fromhex("07 06 03 06 04 e0 54 00 02 68 69")
_RANGE1 = bytes.fromhex("000000 013a00 1e50 4000 3078 0a00 60")
_RANGE2 = bytes.fromhex("ff0000 ffff0f 30 42 81")
_AS = bytes.fromhex("27 28 30 41 01 05")


def test_v1_interface_fields_retain_unrelated_bits_and_version_nibbles():
    doc = _did(_UNRELATED, version=0x13)
    controls = dict(
        rgb=[6, 8, 10], ycbcr444=[8, 12], ycbcr422=[8, 10], interface_code=1, links=4, interface_version="1.4",
        protection=1, protection_version="2.2", spread=2, spread_percent=0.7, lvds_flags=0x13, signal_flags=5,
    )
    changed = set_displayid_interface(doc, create=True, **controls)
    assert changed.displayid.raw == _section(_UNRELATED, _record(0x0F, _IF1), version=0x13)
    item, = changed.displayid.interfaces
    assert item is changed.displayid.interface_features
    assert item.record_index == 1 and item.interface_type == "LVDS"
    for name, value in controls.items():
        assert getattr(item, name) == (tuple(value) if isinstance(value, list) else value)
    assert set_displayid_interface(changed, **controls) is changed
    raw = bytes.fromhex("14 14 c7 ca e3 f1 22 b7 f3 fd")
    result = set_displayid_interface(_did(_record(15, raw), version=0x13), **controls)
    assert result.displayid.data_blocks[0].payload == raw
    result = set_displayid_interface(result, interface_code=11, links=2, signal_flags=2, protection=2)
    assert result.displayid.data_blocks[0].payload == bytes.fromhex("b2 14 c7 ca e3 f2 22 b7 f2 fd")
    assert result.displayid.interfaces[0].lvds_flags is None


def test_v1_switch_moves_only_shared_signal_flags_in_both_directions():
    lvds = _did(_record(15, _IF1), version=0x13)
    private = set_displayid_interface(lvds, interface_code=11)
    item, = private.displayid.interfaces
    assert (item.links, item.lvds_flags, item.signal_flags) == (4, None, 5)
    assert private.displayid.data_blocks[0].payload[8] & 7 == 5
    private = set_displayid_interface(private, signal_flags=6)
    back = set_displayid_interface(private, interface_code=1)
    assert back.displayid.data_blocks[0].payload == _IF1[:8] + b"\x00\x06"
    assert set_displayid_interface(back, interface_code=1) is back
    explicit = set_displayid_interface(private, interface_code=1, lvds_flags=19, signal_flags=0)
    assert explicit.displayid.data_blocks[0].payload == _IF1[:9] + b"\x00"


def test_v1_switch_never_promotes_inactive_bits_or_reinterprets_an_analog_subtype():
    tmds = _did(_record(15, bytes.fromhex("22 14 07 0a 03 01 22 87 ff ff")), version=0x13)
    assert set_displayid_interface(tmds, interface_code=2) is tmds
    lvds, = set_displayid_interface(tmds, interface_code=1).displayid.interfaces
    assert (lvds.signal_flags, lvds.lvds_flags) == (0, 0)
    assert set_displayid_interface(tmds, interface_code=11).displayid.interfaces[0].signal_flags == 0
    with pytest.raises(ValueError, match="links"):
        set_displayid_interface(tmds, interface_code=0)
    analog = set_displayid_interface(tmds, interface_code=0, links=1)
    assert analog.displayid.interfaces[0].interface_type == "VESA NAVI-V"
    with pytest.raises(ValueError, match="links"):
        set_displayid_interface(analog, interface_code=2)
    assert set_displayid_interface(analog, interface_code=2, links=2).raw == tmds.raw


@pytest.mark.parametrize(("request_fields", "missing", "value"), [
    ({"protection": 1}, "protection_version", "2.2"),
    ({"spread": 2}, "spread_percent", 0.7),
])
def test_v1_enabling_requires_explicit_details_on_creation_and_after_disabling(request_fields, missing, value):
    base = _did(_UNRELATED, version=0x13)
    create = dict(create=True, interface_code=1, links=4, interface_version="1.4")
    with pytest.raises(ValueError, match=missing):
        set_displayid_interface(base, **create, **request_fields)
    original = _did(_record(15, _IF1), version=0x13)
    disabled = dict.fromkeys(request_fields, 0)
    off = set_displayid_interface(original, **disabled)
    assert set_displayid_interface(off, **disabled) is off
    # Valid nonzero stored protection_version/spread_percent bytes are reused on enable (D2.26).
    reused = set_displayid_interface(off, **request_fields)
    assert reused.raw == original.raw
    with pytest.raises(ValueError, match=missing):
        set_displayid_interface(off, **{missing: value})
    restored = set_displayid_interface(off, **request_fields, **{missing: value})
    assert restored.raw == original.raw
    zeroed = bytearray(_IF1)
    zeroed[5] = 0
    zeroed[6] = 0
    zeroed[7] = 0
    with pytest.raises(ValueError, match=missing):
        set_displayid_interface(_did(_record(15, bytes(zeroed)), version=0x13), **request_fields)


def test_v1_api_never_activates_hidden_version_or_percentage():
    from edid_wizard.web.app import create_app
    from tests.web_helpers import authenticated_client

    client = authenticated_client(create_app())
    raw = _did(_record(15, bytes.fromhex("14 14 07 0a 03 f0 ff 3f 13 05")), version=0x13).raw

    def modify(**fields):
        op = dict(type="set_displayid_interface", extension=1, params=fields)
        return client.post("/api/modify", json=dict(edid_hex=raw.hex(), modifications=[op]))

    for fields, missing in [({"protection": 1}, "protection_version"), ({"spread": 2}, "spread_percent")]:
        error = modify(**fields)
        assert error.status_code == 400 and missing in error.get_json()["error"]
        assert "edid_hex" not in error.get_json()
    result = modify(protection=1, protection_version="2.2", spread=2, spread_percent=0)
    assert result.status_code == 200
    expected = _did(_record(15, bytes.fromhex("14 14 07 0a 03 f1 22 b0 13 05")), version=0x13)
    assert bytes.fromhex(result.get_json()["edid_hex"]) == expected.raw
    changed = set_displayid_interface(expected, protection=3, spread=1)
    assert changed.displayid.data_blocks[0].payload[5:8] == bytes.fromhex("f3 22 70")


def test_v2_interface_features_preserve_reserved_bits_and_target_physical_row():
    controls = dict(rgb=[6, 8, 10], ycbcr444=[8, 10], ycbcr422=[8, 10], ycbcr420=[10, 12],
                    minimum_420_khz=297000, audio_flags=0xE0, color_eotf_flags=84, color_combinations=[0x68, 0x69])
    changed = set_displayid_interface(_did(_UNRELATED), create=True, **controls)
    assert changed.displayid.raw == _section(_UNRELATED, _record(0x26, _IF2))
    interface = changed.displayid.interface_features
    assert interface.audio_rates_khz == (32, 44.1, 48)
    assert interface.audio_flags == 224 and interface.color_eotf_flags == 84
    assert interface.color_combinations == (0x68, 0x69)
    flags = bytes.fromhex("c7 c6 e3 e6 04 ff d4 a5 02 68 69")
    base = _section(_record(0x26, _IF2), following=1)
    other = _section(_record(0x26, _IF2), _UNRELATED, _record(0x26, flags), product=0)
    doc = _document(base, other).with_extension(2)
    assert [item.record_index for item in doc.displayid.interfaces] == [0, 2]
    assert doc.displayid.interface_features.record_index == 0
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_interface(doc, rgb=[10])
    with pytest.raises(ValueError, match="not tag"):
        set_displayid_interface(doc, record_index=1, rgb=[10])
    assert set_displayid_interface(doc, record_index=2, **controls) is doc
    result = set_displayid_interface(doc, record_index=2, rgb=[10], audio_flags=0x40,
                                     color_eotf_flags=1, color_combinations=[0x32])
    expect = bytes.fromhex("c4 c6 e3 e6 04 5f 81 a5 01 32")
    assert result.raw[:256] == doc.raw[:256]
    assert result.raw[256:] == _section(_record(0x26, _IF2), _UNRELATED, _record(0x26, expect), product=0)


@pytest.mark.parametrize("kwargs", [
    {"rgb": [8, 8]}, {"rgb": [True]}, {"rgb": [9]}, {"ycbcr420": [6]}, {"ycbcr422": [6]},
    {"color_combinations": list(range(8))}, {"color_combinations": [0x6B]}, {"color_combinations": [0x80]},
    {"color_combinations": [0x21, 0x21]}, {"interface_code": 3}, {"minimum_420_khz": 80000},
    {"ycbcr420": []}, {"audio_flags": 1}, {"audio_flags": False}, {"color_eotf_flags": 128},
    {"record_index": -1}, {"record_index": False}, {"create": 1},
])
def test_v2_interface_rejects_unrepresentable_or_wrong_version_fields(kwargs):
    with pytest.raises(ValueError):
        set_displayid_interface(_did(_record(0x26, _IF2)), **kwargs)


@pytest.mark.parametrize("kwargs", [
    {"spread_percent": 0.55}, {"spread": 3}, {"protection": 4}, {"interface_code": 12},
    {"interface_code": 0, "links": 3}, {"interface_version": "1.16"}, {"interface_version": 2.1},
    {"protection_version": "3"}, {"links": 16}, {"signal_flags": 8}, {"lvds_flags": 32},
    {"interface_code": 11, "lvds_flags": 0}, {"interface_code": 2, "signal_flags": 0},
    {"audio_flags": 0xE0}, {"ycbcr420": [8]}, {"minimum_420_khz": 74250},
])
def test_v1_interface_rejects_unrepresentable_or_wrong_version_fields(kwargs):
    with pytest.raises(ValueError):
        set_displayid_interface(_did(_record(15, _IF1), version=0x13), **kwargs)


@pytest.mark.parametrize(("tag", "payload", "flags"), [
    (0x26, _IF2[:-1], 0), (0x26, _IF2, 1), (0x0F, _IF1 + b"\0", 0), (0x0F, _IF1, 0x80),
])
def test_malformed_or_future_interfaces_are_never_reinterpreted(tag, payload, flags):
    doc = _did(_record(tag, payload, flags), version=0x20 if tag == 0x26 else 0x13)
    assert doc.displayid.interface_features is None and doc.displayid.parse_warnings
    with pytest.raises(ValueError):
        set_displayid_interface(doc, record_index=0, rgb=[10])


def test_misplaced_legacy_interface_does_not_shadow_modern_color_features():
    legacy = _record(0x0F, _IF1)
    modern = _record(0x26, _IF2)
    doc = _did(legacy, modern)
    assert any("another DisplayID version" in warning for warning in doc.displayid.parse_warnings)
    interface, = doc.displayid.interfaces
    assert interface is doc.displayid.interface_features
    assert (interface.record_index, interface.color_eotf_flags) == (1, 0x54)
    changed = set_displayid_interface(doc, color_eotf_flags=0x14)
    expected = _record(0x26, _IF2[:6] + b"\x14" + _IF2[7:])
    assert changed.displayid.raw == _section(legacy, expected)


def test_legacy_range_units_dimensions_and_capability_bits():
    params = dict(
        min_clock_khz=10, max_clock_khz=148500, min_hz=48, max_hz=120,
        min_h_khz=30, max_h_khz=80, min_h_blank=64, min_v_blank=10, cvt=True, cvt_rb=True,
    )
    original = _did(version=0x13)
    changed = set_displayid_range(original, create=True, **params)
    assert changed.displayid.raw == _section(_record(9, _RANGE1), version=0x13)
    assert set_displayid_range(changed, **params) is changed
    span, = changed.displayid.timing_ranges
    for name, value in params.items():
        assert getattr(span, name) == value
    assert not span.interlaced and not span.discrete and span.seamless is None
    raw = _RANGE1[:-1] + b"\x6f"
    changed = set_displayid_range(_did(_record(9, raw), version=0x13), cvt=False, discrete=True, interlaced=True)
    assert changed.displayid.data_blocks[0].payload == _RANGE1[:-1] + b"\xbf"
    for invalid in ({"max_clock_khz": 148501}, {"max_h_khz": 14}, {"min_hz": 122},
                    {"min_hz": 0}, {"max_hz": 0},
                    {"max_hz": 256}, {"seamless": True}, {"min_h_blank": 65536}, {"cvt": 0}):
        with pytest.raises(ValueError):
            set_displayid_range(changed, **invalid)


def test_dynamic_range_uses_absolute_max_hz_and_upgrades_revision_only_when_needed():
    kwargs = dict(min_clock_khz=256, max_clock_khz=1048576, min_hz=48, max_hz=120, seamless=True)
    result = set_displayid_range(_did(), create=True, **kwargs)
    assert result.displayid.raw == _section(_record(0x25, _RANGE2[:7] + b"\x78\x80"))
    result = set_displayid_range(result, max_hz=322)
    assert result.displayid.raw == _section(_record(0x25, _RANGE2, 1))
    source = _did(_record(0x25, _RANGE2, 1), _record(0x25, _RANGE2[:-1] + b"\xfd", 1))
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_range(source, min_hz=55)
    revised = set_displayid_range(source, record_index=1, min_hz=55, max_hz=1023, seamless=False)
    a, b = revised.displayid.timing_ranges
    assert (a.min_hz, a.max_hz, a.seamless) == (48, 322, True)
    assert (b.record_index, b.min_hz, b.max_hz, b.seamless, b.flags) == (1, 55, 1023, False, 0x7F)
    lowered = set_displayid_range(result, max_hz=128)
    assert lowered.displayid.data_blocks[0].revision == 1
    assert lowered.displayid.data_blocks[0].payload[-2:] == b"\x80\x80"
    for invalid in ({"max_clock_khz": 255}, {"max_clock_khz": 1 << 25}, {"max_hz": 1024}, {"max_hz": 47},
                    {"min_hz": -1}, {"interlaced": True}, {"min_h_khz": 1}, {"seamless": 1}):
        with pytest.raises(ValueError):
            set_displayid_range(result, **invalid)


def test_dynamic_range_zero_codes_are_absolute_in_both_revisions():
    zero = set_displayid_range(_did(), create=True, min_clock_khz=256, max_clock_khz=1048576,
                               min_hz=0, max_hz=0, seamless=True)
    payload = _RANGE2[:6] + b"\x00\x00\x80"
    assert zero.displayid.raw == _section(_record(0x25, payload))
    raised = set_displayid_range(zero, max_hz=1023)
    assert raised.displayid.data_blocks[0].payload[-3:] == b"\x00\xff\x83"
    lowered = set_displayid_range(raised, max_hz=0)
    assert lowered.displayid.raw == _section(_record(0x25, payload, 1))
    for result in (zero, lowered):
        assert not result.displayid.parse_warnings
        span, = result.displayid.timing_ranges
        assert (span.min_hz, span.max_hz) == (0, 0)
        for invalid in ({"min_hz": 1}, {"max_hz": -1}):
            with pytest.raises(ValueError):
                set_displayid_range(result, **invalid)


def _uhd_adaptive(minimum, maximum):
    # Two 3840 × 2160 Type X timings, deliberately in descending nominal rate order.
    timings = _record(0x2A, bytes.fromhex("03 ff0e 6f08 77 03 ff0e 6f08 3b"))
    band = _record(0x2B, bytes([1, 0, minimum, maximum - 1, 0, 0]))
    return _did(timings, band, version=0x21)


def test_adaptive_sync_table_4_52_uses_each_line_time_and_the_descriptor_maximum():
    # DisplayID 2.1a pp. 113–114. The examples require 2782 and 5726 whole lines respectively.
    doc = _uhd_adaptive(48, 120)
    modes = inventory(doc)
    limits = displayid_adaptive_ranges(modes, [(48, 120), (48, 60), (0, 120)])
    upper = pytest.approx(120.0780126, abs=1e-10)
    minimum_60 = pytest.approx(47.924816205280, abs=1e-12)
    minimum_120 = pytest.approx(47.931171554890, abs=1e-12)
    assert limits[48, 120] == [
        (3840, 2160, 60, 522798, 3920, minimum_60, upper),
        (3840, 2160, 120, 1076182, 3920, minimum_120, upper),
    ]
    assert limits[48, 60] == [(3840, 2160, 60, 522798, 3920, minimum_60, pytest.approx(60.0390063, abs=1e-10))]
    assert limits[0, 120] == [
        (3840, 2160, 60, 522798, 3920, None, upper),
        (3840, 2160, 120, 1076182, 3920, None, upper),
    ]


def test_adaptive_sync_limits_keep_distinct_rb3_timings_and_require_a_matching_maximum():
    # Both 120 Hz blanking variants count. The repeated timing and RB2-only 100 Hz do not.
    timings = bytes.fromhex(
        "13 7f07 3704 77 03 7f07 3704 77 13 7f07 3704 77 "
        "02 7f07 3704 63 03 ff0e 6f08 77 03 ff0e 6f08 3b 03 7f07 3704 8f"
    )
    modes = inventory(_did(_record(0x2A, timings), version=0x21))
    limits = displayid_adaptive_ranges(modes, [(61, 120), (48, 100)])
    assert [row[:5] for row in limits[61, 120]] == [
        (1920, 1080, 120, 274657, 2000),
        (1920, 1080, 120, 285643, 2080),
        (3840, 2160, 120, 1076182, 3920),
    ]
    assert limits[48, 100] == []


@pytest.mark.parametrize(("minimum", "maximum"), [(48, 120), (0, 120), (48, 100)])
def test_adaptive_sync_calculated_readout_keeps_encoded_limits(tmp_path, capsys, minimum, maximum):
    raw = _uhd_adaptive(minimum, maximum).raw
    path = tmp_path / "adaptive.bin"
    path.write_bytes(raw)
    assert cli.main(["inspect", str(path)]) == 0
    plain = capsys.readouterr().out
    assert cli.main(["inspect", str(path), "--json"]) == 0
    output = json.loads(capsys.readouterr().out)
    report = output["fields"]
    item, = output["extensions"][0]["decoded"]["adaptive_sync"]
    assert (item["min_hz"], item["max_hz"]) == (minimum, maximum)
    assert "DID Adaptive Sync 1" in report and "Adaptive Sync 1:" in plain
    label = "DID Adaptive Sync 1 calculated rates"
    if maximum == 100:
        assert label not in report and "calculated_rates" not in item
        assert "Adaptive Sync 1 calculated rates:" not in plain
    else:
        text = report[label]
        assert text == item["calculated_rates"]
        assert f"Adaptive Sync 1 calculated rates: {text}" in plain
        assert "RB3 3840×2160 @ 120 Hz" in text and "1076182 kHz" in text
        assert "RB3 3840×2160 @ 60 Hz" in text and "522798 kHz" in text
        assert "3920 px/line" in text and "base cap 60 Hz" in text
        assert "descriptor upper 120.078 Hz" in text
        if minimum:
            assert "min 47.925 Hz" in text and "min 47.931 Hz" in text
        else:
            assert "min not calculated" in text
    assert path.read_bytes() == raw


def test_adaptive_sync_readout_prioritizes_the_maximum_and_counts_only_distinct_timings():
    band = _record(0x2B, bytes.fromhex("01 00 30 77 00 00"))
    rates = (110, 60, 100, 90, 85, 120, 72, 75, 60)
    label = "DID Adaptive Sync 1 calculated rates"
    summaries = []
    for order in (rates, reversed(rates)):
        payload = b"".join(bytes.fromhex("03 7f07 3704") + bytes([hz - 1]) for hz in order)
        doc = _did(_record(0x2A, payload), band, version=0x21)
        summaries.append(format_displayid(doc)[label])
    assert summaries[0] == summaries[1]
    upper, *shown, omitted = summaries[0].split(" · ")
    assert upper == "descriptor upper 120.078 Hz"
    assert [int(item.split(" @ ")[1].split(" Hz")[0]) for item in shown] == [120, 60, 72, 75, 85, 90]
    assert omitted == "2 more RB3 timings"


def test_unknown_adaptive_sync_revision_cannot_supply_a_calculated_range():
    timing = _record(0x2A, bytes.fromhex("03 7f07 3704 77"))
    band = _record(0x2B, bytes.fromhex("01 00 30 77 00 00"), 1)
    doc = _did(timing, band, version=0x21)
    assert not doc.displayid.adaptive_sync
    assert displayid_adaptive_rates(doc) == {}
    fields = format_displayid(doc)
    assert "DID Record 1" in fields
    assert not any("Adaptive Sync" in name for name in fields)


def test_adaptive_sync_rates_are_offset_by_one_with_quarter_millisecond_durations():
    params = dict(min_hz=48, max_hz=322, native=True, seamless=True, adaptive_vtotal=True, increase_ms=10.0,
                  decrease_ms=1.25, increase_no_jitter=True, decrease_no_jitter=True)
    result = set_displayid_adaptive_sync(_did(version=0x21), 0, create=True, **params)
    assert result.displayid.raw == _section(_record(0x2B, _AS), version=0x21)
    mode, = result.displayid.adaptive_sync
    for name, value in params.items():
        assert getattr(mode, name) == value
    assert set_displayid_adaptive_sync(result, 0, **params) is result
    second = set_displayid_adaptive_sync(result, 0, create=True, min_hz=40, max_hz=1024, decrease_ms=63.75)
    assert second.displayid.data_blocks[0].payload == bytes.fromhex("10 00 28 ff 03 ff") + _AS
    moved = move_displayid_descriptor(second, 0, 0, 1)
    assert moved.displayid.data_blocks[0].payload == _AS + bytes.fromhex("10 00 28 ff 03 ff")
    assert remove_displayid_descriptor(moved, 0, 1).raw == result.raw
    assert remove_displayid_descriptor(result, 0, 0).displayid.raw == _section(version=0x21)


def test_future_adaptive_sync_stride_preserves_suffixes_without_fabricating_new_ones():
    def document(tails):
        payload = b"".join(bytes.fromhex("10 00 30 77 00 00") + bytes([tail]) for tail in tails)
        return _declaration_source(_section(_record(0x2B, payload, 0x10), version=0x21))

    source = document([0xAA, 0xBB])
    doc = _document(source[128:])
    for index in (0, 1, 2):
        with pytest.raises(ValueError, match="Cannot create an extended Adaptive-Sync descriptor"):
            set_displayid_adaptive_sync(doc, index, create=True, min_hz=48, max_hz=120)
    for validate in (validate_export, validate_candidate):
        validate(source, document([0xBB, 0xAA]))
        validate(source, document([0xBB]))
        for tails in ([0xAA, 0xBB, 0], [0xAA, 0xAA], [0xAA, 0xCC]):
            changed = document(tails)
            validate_draft(changed)
            with pytest.raises(ValueError, match="Adaptive-Sync trailing bytes"):
                validate(source, changed)


@pytest.mark.parametrize("validate", [validate_export, validate_candidate])
def test_future_adaptive_sync_revision_can_only_be_preserved_or_removed(validate):
    def document(tail, flags=0x11):
        record = _record(0x2B, _AS + bytes([tail]), flags)
        return _declaration_source(_section(record, version=0x21))

    source = document(0xAA)
    validate(source, source)
    for edited in (document(0xCC), document(0xAA, 0x12)):
        validate_draft(edited)
        with pytest.raises(ValueError, match="Adaptive-Sync"):
            validate(source, edited)


def test_extended_adaptive_sync_clears_only_edited_reserved_bits_and_preserves_suffixes():
    extra_a = bytes.fromhex("e7 28 30 41 fd 05 5a ff")
    extra_b = bytes.fromhex("11 00 3c 77 40 00 fa 70")
    doc = _did(_record(0x2B, _AS), _UNRELATED, _record(0x2B, extra_a + extra_b, 0x20), version=0x21)
    a, b, c = doc.displayid.adaptive_sync
    assert (a.record_index, b.record_index, c.record_index) == (0, 2, 2)
    assert sum("reserved bits set" in w for w in doc.displayid.parse_warnings) == 2
    assert set_displayid_adaptive_sync(doc, 0, record_index=2, min_hz=48) is doc
    assert (b.slot, c.slot, c.offset - b.offset, c.extra) == (0, 1, 8, b"\xfa\x70")
    with pytest.raises(ValueError, match="Ambiguous"):
        set_displayid_adaptive_sync(doc, 0, min_hz=44)
    result = set_displayid_adaptive_sync(doc, 1, record_index=2, max_hz=1000, seamless=True, adaptive_vtotal=True)
    assert result.displayid.data_blocks[2].payload == extra_a + bytes.fromhex("05 00 3c e7 03 00 fa 70")
    assert sum("reserved bits set" in w for w in result.displayid.parse_warnings) == 1
    changed = set_displayid_adaptive_sync(doc, 0, record_index=2, min_hz=0)
    assert changed.displayid.data_blocks[2].payload == bytes.fromhex("27 28 00 41 01 05 5a ff") + extra_b
    assert changed.displayid.adaptive_sync[1].min_hz == 0
    assert move_displayid_descriptor(doc, 2, 1, 0).displayid.data_blocks[2].payload == extra_b + extra_a
    assert remove_displayid_descriptor(doc, 2, 0).displayid.data_blocks[2].payload == extra_b


@pytest.mark.parametrize("kwargs", [
    {"min_hz": -1}, {"min_hz": 256}, {"max_hz": 0}, {"max_hz": 1025}, {"max_hz": 40}, {"seamless": 1},
    {"decrease_ms": 0.1}, {"increase_ms": 64}, {"decrease_ms": float("nan")}, {"native": 3},
])
def test_adaptive_sync_rejects_invalid_ranges_flags_and_units(kwargs):
    with pytest.raises(ValueError):
        set_displayid_adaptive_sync(_did(_record(0x2B, _AS)), 0, **kwargs)


def test_zero_minimum_is_a_base_code_and_maximum_remains_offset():
    doc = set_displayid_adaptive_sync(_did(), 0, create=True, min_hz=0, max_hz=1)
    assert doc.displayid.data_blocks[0].payload == bytes.fromhex("10 00 00 00 00 00")
    mode, = doc.displayid.adaptive_sync
    assert (mode.min_hz, mode.max_hz) == (0, 1)
    upper = set_displayid_adaptive_sync(doc, 0, min_hz=255, max_hz=1024)
    assert upper.displayid.data_blocks[0].payload == bytes.fromhex("10 00 ff ff 03 00")


def test_malformed_modes_do_not_retarget_other_descriptors():
    doc = _did(_record(0x2B, b"\x08" + _AS[1:] + _AS))
    assert doc.displayid.parse_warnings
    assert [mode.slot for mode in doc.displayid.adaptive_sync] == [1]
    with pytest.raises(ValueError, match="Reserved"):
        set_displayid_adaptive_sync(doc, 0, min_hz=42)
    with pytest.raises(ValueError):
        set_displayid_adaptive_sync(_did(_record(0x2B, _AS[:-1])), 0, max_hz=60)
