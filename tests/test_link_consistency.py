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
    assert cli.main(["modify", str(src), "--gamma", "2.3", "-o", str(dest), "--confirm", "--json"]) == 65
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


def test_d3_6_link_limits_resilient_to_dual_amd_vsdb_selector8_and_conflicts():
    from edid_wizard.layout import encode_cta
    from edid_wizard.validation import link_limits

    # Dual AMD FreeSync VSDB v1 + v3 must not crash link_limits (keyed by version).
    amd_v1 = bytes.fromhex("1a 00 00 01 01 30 90 00")
    amd_v3 = bytes.fromhex("1a 00 00 03 41 28 90 42 c0 00 00 00 00 68 f1")
    hdmi = bytes.fromhex("03 0c 00 10 00 00 44")
    doc = _synthetic(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, amd_v1).hex() + " "
                          + encode_cta(3, amd_v3).hex()))
    lim = link_limits(doc)
    assert (lim.amd_min, lim.amd_max) == (40, 360) and not lim.conflicts

    # DSC slice selector 8 does not crash link_limits; recorded in selector_issues.
    hf_sel8 = bytes.fromhex("d8 5d c4 01 78 80 60 00 00 00 80 68 05")
    sel8_doc = _synthetic(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_sel8).hex()))
    sel8_lim = link_limits(sel8_doc)
    assert any("selector 8" in msg for msg in sel8_lim.selector_issues)
    assert sel8_lim.dsc_slices == 0

    # Conflicting differing HF-VSDB blocks are recorded instead of throwing.
    hf_a = bytes.fromhex("d8 5d c4 01 78 80 60")
    hf_b = bytes.fromhex("d8 5d c4 01 78 80 40")
    conf_doc = _synthetic(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_a).hex() + " "
                               + encode_cta(3, hf_b).hex()))
    conf_lim = link_limits(conf_doc)
    assert any("Conflicting HDMI Forum capability blocks" in msg for msg in conf_lim.conflicts)
    assert "FORUM" not in conf_lim.conflicts[0]
    # Unrelated gamma edit still passes export/activation when conflict is untouched.
    gamma_cand = _alter(conf_doc.raw, 23, b"\x7a")
    validate_export(conf_doc.raw, gamma_cand)
    validate_candidate(conf_doc.raw, gamma_cand)


def test_d3_11_12_byte_hf_vsdb_keeps_dsc_kib_none_and_allows_safe_reduction():
    from edid_wizard.layout import encode_cta
    from edid_wizard.validation import link_limits

    hdmi = bytes.fromhex("03 0c 00 10 00 00 44")
    # 12-byte HF-VSDB (byte 12 absent): dsc_kib must be None, not 0.
    hf_12 = bytes.fromhex("d8 5d c4 01 78 80 60 00 00 00 88 54")
    doc_12 = _synthetic(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_12).hex()))
    assert link_limits(doc_12).dsc_kib is None

    # Safe DSC FRL reduction (3 -> 2 on FRL3 with VIC 118, which fails uncompressed FRL3) passes
    # when retained DSC mode still fits; reducing below minimum (2 -> 1) still fails.
    hf_frl3 = bytes.fromhex("d8 5d c4 01 78 80 30 00 00 00 88 35 07")
    hf_frl2 = bytes.fromhex("d8 5d c4 01 78 80 30 00 00 00 88 25 07")
    hf_frl1 = bytes.fromhex("d8 5d c4 01 78 80 30 00 00 00 88 15 07")
    vic118 = encode_cta(2, b"\x76")
    orig = _synthetic(_cta(vic118.hex() + " " + encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl3).hex()))
    cand = _synthetic(_cta(vic118.hex() + " " + encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl2).hex()))
    too_low = _synthetic(_cta(vic118.hex() + " " + encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl1).hex()))
    validate_export(orig.raw, cand.raw)
    validate_candidate(orig.raw, cand.raw)
    with pytest.raises(ValueError, match="DSC FRL"):
        validate_candidate(cand.raw, too_low.raw)


def test_d3_1_d3_9_d3_15_frl_audio_blanking_and_dsc_diagnostics():
    from edid_wizard.layout import encode_cta
    from edid_wizard.validation import validate_export_report

    # 3840x2160@144 CVT-RB2 (h_blank = 80, ~1306 MHz) on FRL6:
    # audio-less passes; audio-capable fails with explicit blanking shortfall message.
    hdmi = bytes.fromhex("03 0c 00 10 00 00 44")
    hf_frl6 = bytes.fromhex("d8 5d c4 01 78 80 60 00 00 00 88 66 07")
    rb2_4k144 = bytes.fromhex("9e ee 13 04 ff 0e 4f 00 07 80 1f 00 6f 08 42 00 02 00 04 00")
    no_audio_orig = _synthetic(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl6).hex()))
    no_audio_cand = _synthetic(_cta(
        encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl6).hex() + " "
        + encode_cta(7, b"\x22\x02" + rb2_4k144).hex()
    ))
    no_audio_rep = validate_export_report(no_audio_orig.raw, no_audio_cand.raw)
    assert not any(i.code == "hdmi_uncompressed_link_exceeded" for i in no_audio_rep.blocking)

    # With Basic Audio declared (CTA flags byte 3 = 0x40), h_blank=80 < 96 fails with blanking reason.
    audio_cta = bytearray(_cta(encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl6).hex()))
    audio_cta[3] = 0x40
    audio_orig = _synthetic(checksum_block(audio_cta))
    audio_cand_cta = bytearray(_cta(
        encode_cta(3, hdmi).hex() + " " + encode_cta(3, hf_frl6).hex() + " "
        + encode_cta(7, b"\x22\x02" + rb2_4k144).hex()
    ))
    audio_cand_cta[3] = 0x40
    audio_cand = _synthetic(checksum_block(audio_cand_cta))
    audio_rep = validate_export_report(audio_orig.raw, audio_cand.raw)
    assert any(
        "uncompressed HDMI link budget" in i.message and "blanking" in i.message and "96" in i.message
        for i in audio_rep.issues
    )


def test_d3_7_multi_issue_collection_and_d3_17_mdelta_and_bpc0():
    from edid_wizard.layout import encode_cta
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    # D3.17: clearing MDelta while VRR is enabled warns instead of blocking.
    offset = DISPLAY.index(bytes.fromhex("d8 5d c4"))
    with_mdelta = _alter(DISPLAY, offset + 7, bytes([DISPLAY[offset + 7] | 0x20]))
    without_mdelta = _alter(with_mdelta, offset + 7, bytes([with_mdelta[offset + 7] & ~0x20]))
    rep = validate_candidate_report(with_mdelta, without_mdelta)
    assert rep.ok and any(i.code == "hdmi_vrr_mdelta_cleared" for i in rep.warnings)

    # D3.17: setting base byte 20 depth to 10-bit when original byte 20 depth is undefined (0)
    # and CTA HDMI VSDB advertises DC_30bit passes with an advisory warning.
    hdmi_dc30 = bytes.fromhex("03 0c 00 10 00 10 44")
    orig_u = _alter(_synthetic(_cta(encode_cta(3, hdmi_dc30).hex())).raw, 20, b"\x82")
    cand_10 = _alter(orig_u, 20, b"\xb2")
    bpc_rep = validate_candidate_report(orig_u, cand_10)
    assert bpc_rep.ok and any(i.code == "digital_bpc_from_extension" for i in bpc_rep.warnings)

    # D3.7: validate_export_report collects multiple distinct issues in one pass.
    bad_vrr = _alter(DISPLAY, offset + 8, b"\x30\x30")
    bad_both = _alter(bad_vrr, offset + 4, b"\x14")
    multi_rep = validate_export_report(DISPLAY, bad_both)
    assert len(multi_rep.blocking) >= 2
