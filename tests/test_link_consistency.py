"""An offline inspection, an export and a trial must agree about conflicting limits."""

from dataclasses import replace

import pytest

from edid_wizard import cli
from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_signal
from edid_wizard.editor import review_document
from edid_wizard.layout import checksum_block
from edid_wizard.modifier.blocks import set_extension_override
from edid_wizard.signals import inventory
from edid_wizard.validation import drm_inferred_modes, validate_candidate, validate_draft, validate_export
from tests.persist_lab import DISPLAY
from tests.test_cta_records import _cta, _synthetic
from tests.test_displayid_records import _record, _section, _timing
from tests.test_range_limits import _DUMMY, _change, _document


def _alter(source, position, data):
    buffer = bytearray(source)
    buffer[position:position + len(data)] = data
    start = position // 128 * 128
    buffer[start:start + 128] = checksum_block(buffer[start:start + 128])
    return bytes(buffer)


@pytest.mark.parametrize(("field", "payload", "reason"), [
    (8, b"\x30\x30", "VRR range invalid"),
    (8, b"\x30\x2f", "VRR range invalid"),
    (4, b"\x14", "TMDS rate inconsistency"),
])
def test_unchanged_conflict_cannot_be_published(tmp_path, capsys, field, payload, reason):
    original = _alter(DISPLAY, DISPLAY.index(bytes.fromhex("d8 5d c4")) + field, payload)
    candidate = _alter(original, 23, b"\x82")
    validate_draft(candidate)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            validate(original, candidate)
    review = review_document(original, candidate)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    assert reason in review["errors"][0]
    src, dest = tmp_path / "input.bin", tmp_path / "output.bin"
    src.write_bytes(original)
    assert cli.main(["validate", str(src), "--json"]) == 1
    assert reason in capsys.readouterr().out
    assert cli.main(["modify", str(src), "--gamma", "2.3", "-o", str(dest), "--confirm", "--json"]) == 1
    assert not dest.exists()


def test_disable_inconsistent_vrr_to_repair_source():
    offset = DISPLAY.index(bytes.fromhex("d8 5d c4")) + 8
    source = _alter(DISPLAY, offset, b"\x30\x30")
    repaired = _alter(source, offset, bytes(2))
    validate_export(source, repaired)
    validate_candidate(source, repaired)
    assert review_document(source, repaired)["can_activate"]


def _type_vii_carriers(clock):
    # Both carriers advertise the same full-color Type VII timing. The HDMI
    # VSDB sets a 165 MHz TMDS limit. The base retains a visible 640x480 mode.
    hdmi = "67 03 0c 00 10 00 00 21"
    timing = bytearray(_timing(clock))
    timing[3] &= 0x7F  # No optional 4:2:0 support.
    embedded = _cta(hdmi + " f6 22 02 " + timing.hex())
    native = _section(_record(0x22, bytes(timing), 2))
    # Keep both multi-block documents enumerated so only visibility and bandwidth differ.
    moved = set_extension_override(_synthetic(_cta(hdmi), native), True)
    both = set_extension_override(_synthetic(embedded, native), True)
    return _synthetic(embedded), moved, both


def test_newly_visible_type_vii_checks_hdmi_budget_only_for_activation():
    original, moved, both = _type_vii_carriers(165_001)
    hidden, = (m for m in inventory(original).modes if m.block)
    visible, = (m for m in inventory(moved).modes if m.block)
    assert drm_mode_signal(original, hidden) is None
    assert drm_mode_signal(moved, visible) == hidden.signal
    for candidate in (moved, both):
        validate_export(original.raw, candidate.raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate_candidate(original.raw, candidate.raw)


def test_inherited_type_vii_and_exact_hdmi_limit_remain_usable():
    original, moved, both = _type_vii_carriers(165_001)
    # A gamma edit leaves the hidden timing untouched. Removing the CTA copy
    # when both were present leaves an already visible signal unchanged.
    validate_candidate(original.raw, _alter(original.raw, 23, b"\x82"))
    validate_candidate(both.raw, moved.raw)
    original, moved, _ = _type_vii_carriers(165_000)
    validate_candidate(original.raw, moved.raw)


@pytest.mark.parametrize("standard", [False, True], ids=["inferred", "standard"])
def test_removing_dtd_exposes_over_budget_linux_timing(standard):
    # HDMI tops out at 145 MHz. CTA carries the 148.5 MHz -H/-V timing that
    # DRM skips. A +H/+V DTD blocks the same-size, same-rate Linux DMT 52h.
    hdmi = "67 03 0c 00 10 00 00 1d"
    cta = _cta(hdmi + " f6 22 02 134402 04 7f07 1701 5700 2b00 3704 2c00 0300 0400")
    doc = _document(clock=18562, extensions=[cta])
    original = _change(doc, 72, _document().raw[54:72] + doc.raw[72:90])
    if standard:
        original = _change(original, 38, b"\xd1\xc0")
    changed = _change(original, 72, _DUMMY)
    before, after = inventory(original), inventory(changed)
    hidden, = (mode for mode in before.modes if mode.source == "CTA DisplayID")
    assert drm_mode_signal(original, hidden) is None
    expected = replace(hidden.signal, nominal_hz=60)
    if standard:
        assert expected not in {signal for _, signal in drm_mode_aliases(original, before)}
        assert expected in {signal for _, signal in drm_mode_aliases(changed, after)}
    else:
        assert expected not in drm_inferred_modes(original, before)
        assert expected in drm_inferred_modes(changed, after)

    # Once DRM already supplies that signal, removing its ignored CTA copy is safe.
    validate_candidate(changed.raw, changed.base.raw + _cta(hdmi))
    validate_export(original.raw, changed.raw)
    with pytest.raises(ValueError, match="New Linux timing .*HDMI link budget"):
        validate_candidate(original.raw, changed.raw)
