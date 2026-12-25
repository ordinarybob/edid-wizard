"""Linux visibility and activation evidence for E-EDID A2 Table 3.23 headers."""

import pytest

from edid_wizard.diagnostics import drm_mode_projections, observations
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import validate_candidate, validate_export
from tests.test_signal_limits_checks import block, clock, edid, limits

_FA = bytes.fromhex("00 00 00 fa 00 d1 c0").ljust(17, b"\x01") + b"\n"
_F7 = bytes.fromhex("00 00 00 f7 00 0a 00 00 08").ljust(18, b"\0")  # DMT 31h
_F8 = bytes.fromhex("00 00 00 f8 00 01 0c 28 62").ljust(18, b"\0")  # DMT 3Ch


def _display(row, cta, *, ranged=False):
    # The 90 Hz DTD covers the export bounds without suppressing the FA's 60 Hz mode.
    timing = clock(222750)
    span = limits() if ranged else None
    if cta:
        extension = block(bytes.fromhex("02 03 06 00 41 04") + row)
        return edid(extension, timings=(timing,), span=span, continuous=ranged)
    return edid(timings=(timing, row), span=span, continuous=ranged)


@pytest.mark.parametrize("cta", [False, True], ids=["base", "cta"])
@pytest.mark.parametrize(("row", "family", "khz", "offset"), [
    *((_FA, "Additional standard", 148500, pos) for pos in (2, 4)),
    *((_F7, "Established III", 157000, pos) for pos in (2, 4, 5)),
    *((_F8, "CVT", 214750, pos) for pos in (2, 4, 5)),
])
def test_repaired_timing_list_needs_independent_evidence(row, family, khz, offset, cta):
    broken = row[:offset] + bytes([row[offset] + 1]) + row[offset + 1:]
    original = _display(broken, cta)
    source = parse_edid(original)
    modes = inventory(source)
    modes.require_complete()
    mode, = (entry for entry in modes.modes if entry.source == family)
    assert mode.signal.pixel_clock_khz == khz
    assert modes.misplaced[mode] == broken
    assert mode not in modes.supported()
    # Linux is_display_descriptor tests byte 2 only. Both bytes are reserved in EDID.
    assert any(m == mode for m, _ in drm_mode_projections(source, modes)) == (offset != 2)
    validate_candidate(original, original)

    repaired = _display(row, cta)
    target = parse_edid(repaired)
    assert any(m == mode for m, _ in drm_mode_projections(target, inventory(target)))
    validate_export(original, repaired)
    with pytest.raises(ValueError, match="no original display range"):
        validate_candidate(original, repaired)
    validate_candidate(_display(broken, cta, ranged=True), _display(row, cta, ranged=True))


@pytest.mark.parametrize("row", [_F7, _F8], ids=["F7", "F8"])
def test_empty_cta_timing_list_still_checks_the_version(row):
    good = _display(row, True)
    damaged = row[:5] + bytes([row[5] + 1]) + bytes(12)
    broken = _display(damaged, True)
    altered = _display(damaged[:5] + bytes([row[5] + 2]) + damaged[6:], True)
    warnings = observations(parse_edid(broken))
    assert any(f"unsupported 0x{row[3]:02X} timing list header" in note for note in warnings)
    for check in (validate_export, validate_candidate):
        check(broken, broken)
        check(broken, _display(bytes(18), True))
        for old, new in ((good, broken), (broken, altered)):
            with pytest.raises(ValueError, match="unsupported carrier layout"):
                check(old, new)


def test_invalid_list_header_cannot_hide_a_changed_timing():
    original = _display(_FA[:2] + b"\x01" + _FA[3:], False)
    changed = _display(bytes.fromhex("00 00 01 fa 00 81 00") + _FA[7:], False)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="unsupported carrier layout"):
            check(original, changed)
