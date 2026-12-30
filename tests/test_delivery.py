"""Final delivered bytes are checked against the trusted display, not their own claims."""
import pytest

from edid_wizard import modifier as mod
from edid_wizard._invariants import validate_complete_edid
from edid_wizard.layout import checksum_block, cta_records, encode_cta, encode_displayid, pack_cta
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import (
    displayid_rb3_rates,
    hdmi_vrr_ceiling,
    link_limits,
    validate_candidate,
    validate_export,
    validated_document,
)


def _display(clock=14850, *, limit=17):
    b = bytearray(128)
    b[:10] = bytes.fromhex("00 FF FF FF FF FF FF 00 1E 6D")
    b[18:21] = bytes([1, 4, 128])
    b[24] = 3  # Preferred timing and continuous frequency for the 1.4 default GTF descriptor.
    b[38:54] = b"\1\1" * 8
    b[54:72] = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
    b[54:56] = clock.to_bytes(2, "little")
    b[72:90] = bytes([0, 0, 0, 0xFD, 0, 24, 144, 15, 170, limit, 0, 10]) + b" " * 6
    return checksum_block(b)


def test_signal_identity_and_clock_limit():
    good = _display()
    bad = _display(29700)
    validate_candidate(good, good)
    validate_complete_edid(bad)
    with pytest.raises(ValueError, match="170 MHz"):
        validate_candidate(good, bad)
    with pytest.raises(ValueError, match="original"):
        validate_candidate(good, _display(29700, limit=30))
    with pytest.raises(ValueError, match="170 MHz"):
        validate_export(good, bad)


def test_geometry_and_polarity():
    good = _display()
    invalid = bytearray(good)
    invalid[62] = 255
    with pytest.raises(ValueError, match="geometry"):
        validate_export(good, checksum_block(invalid))
    changed = bytearray(good)
    changed[71] ^= 2
    assert inventory(parse_edid(good)).modes != inventory(parse_edid(checksum_block(changed))).modes
    validate_candidate(good, checksum_block(changed))


def test_annotated_display_and_real_units(lg_g4):
    old = link_limits(lg_g4)
    assert (old.frl, old.vrr_min, old.vrr_max) == (5, 40, 144)
    assert (old.dsc_slices, old.dsc_mhz, old.dsc_kib) == (4, 340, 6)
    # The four-byte case from the independent review. No extra binary needed in a test installation.
    b = bytearray(lg_g4.raw)
    b[319], b[340], b[341], b[383] = 0x98, 0x55, 0x30, 0x67
    modified = bytes(b)
    validate_complete_edid(modified)
    new = link_limits(parse_edid(modified))
    assert (new.dsc_slices, new.dsc_mhz, new.dsc_kib) == (8, 400, 49)
    with pytest.raises(ValueError, match="DSC"):
        validate_candidate(lg_g4.raw, modified)


def test_all_hidden_rates_are_inventoried(lg_g4):
    inv = inventory(lg_g4)
    inv.require_complete()
    assert len(inv.above(100)) == 7
    assert {m.code for m in inv.above(100) if m.code} == {118, 219, 63}
    assert len(inv.above(120)) == 3
    assert {m.code for m in inv.modes if m.source == "HDMI VIC"} == {1, 2, 3, 4}
    validate_candidate(lg_g4.raw, lg_g4.raw)


def test_changing_header_range_without_modes_is_not_a_cap(lg_g4):
    candidate = mod.set_display_range_limits(lg_g4, max_v_rate_hz=100)
    with pytest.raises(ValueError, match="timing"):
        validate_candidate(lg_g4.raw, candidate.raw)


def test_identity_edit_confined_to_offline_document(lg_g4):
    changed = mod.set_model_code(lg_g4, 123).raw
    validate_export(lg_g4.raw, changed)
    with pytest.raises(ValueError, match="target"):
        validate_candidate(lg_g4.raw, changed)


def test_nested_video_and_alternate_declarations():
    base = parse_edid(_display())
    doc = mod.add_extension(base, "displayid-2")
    nested = encode_cta(2, bytes([118])) + encode_cta(7, bytes([14, 219]))
    doc = mod.edit_record(doc, 1, "add", wire=encode_displayid(0x81, 0, nested))
    assert {m.code for m in inventory(doc).above(100)} == {118, 219}
    with pytest.raises(ValueError, match="clock"):
        validate_candidate(base.raw, doc.raw)


def _nested_forum(frl, dsc, *, scdb):
    # Include neighboring low nibbles so a byte-wide update cannot go unnoticed.
    oui = bytes.fromhex("79 00 00" if scdb else "d8 5d c4")
    forum = oui + bytes([1, 120, 128, frl << 4 | 3, 0, 0, 0, 128, dsc << 4 | 4, 5])
    hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44"))
    collection = encode_displayid(0x81, 0, hdmi + encode_cta(7 if scdb else 3, forum))
    panel = mod.add_extension(parse_edid(_display()), "displayid-2")
    return mod.edit_record(panel, 1, "add", wire=collection)


@pytest.mark.parametrize("scdb", [False, True])
def test_nested_hdmi_22_rate_changes_check_the_completed_plan(scdb):
    from edid_wizard.editor import edit_document

    original = _nested_forum(9, 8, scdb=scdb)
    limits = link_limits(original)
    assert (limits.frl, limits.dsc_frl) == (9, 8)
    plan = [
        {"type": "set_max_frl_rate", "extension": 1, "collection": 0, "params": {"new_frl_rate": 7, "record_index": 1}},
        {"type": "set_dsc_frl_rate", "extension": 1, "collection": 0, "params": {"rate": 7, "record_index": 1}},
    ]
    expected = _nested_forum(7, 7, scdb=scdb)
    # Lowering the general rate first creates an intermediate 7/8 pair.
    for order in (plan, plan[::-1]):
        edited = edit_document(original.raw, order)
        assert edited.raw == expected.raw
        validate_export(original.raw, edited.raw)
        validate_candidate(original.raw, edited.raw)
        assert edit_document(edited.raw, order).raw == edited.raw


@pytest.mark.parametrize("scdb", [False, True])
@pytest.mark.parametrize(("before", "after", "error"), [
    ((6, 3), (7, 3), "FRL rate exceeds the original"),
    ((7, 7), (8, 7), "FRL rate exceeds the original"),
    ((9, 8), (9, 9), "DSC FRL rate exceeds the original"),
    ((9, 8), (7, 8), "DSC FRL rate exceeds the HDMI Forum FRL rate"),
    ((9, 8), (10, 8), "Reserved FRL selector 10"),
    ((9, 8), (9, 10), "Reserved DSC FRL selector 10"),
])
def test_nested_forum_wire_cannot_bypass_rate_guards(scdb, before, after, error):
    source = _nested_forum(*before, scdb=scdb)
    candidate = _nested_forum(*after, scdb=scdb)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, source.raw)
        with pytest.raises(ValueError, match=error):
            validate(source.raw, candidate.raw)


def test_new_bad_displayid_and_foreign_links_are_refused(lg_g4):
    raw = bytearray(lg_g4.raw)
    raw[404] ^= 128
    raw[384:] = checksum_block(raw[384:])
    with pytest.raises(ValueError, match="checksum"):
        validated_document(bytes(raw))
    changed = mod.set_max_frl_rate(lg_g4, 6)
    with pytest.raises(ValueError, match="FRL rate"):
        validate_candidate(lg_g4.raw, changed.raw)


def test_draft_is_a_separate_offline_decision(lg_g4):
    from edid_wizard.editor import review_document
    from edid_wizard.validation import validate_draft

    faster = mod.set_max_frl_rate(lg_g4, 6).raw
    review = review_document(lg_g4.raw, faster)
    assert review["can_draft"] and not review["draft_errors"]
    assert not review["valid_export"] and not review["can_activate"]
    validate_draft(faster)
    broken = faster[:-1] + bytes([faster[-1] ^ 1])
    review = review_document(lg_g4.raw, broken)
    assert not review["can_draft"] and review["draft_errors"]
    assert not review["valid_export"] and not review["can_activate"]
    with pytest.raises(ValueError, match="checksum"):
        validate_draft(broken)


def test_draft_can_recover_a_removed_broken_section():
    from edid_wizard.editor import review_document
    from edid_wizard.validation import validate_draft

    base = _display()
    damaged = bytearray(mod.add_extension(parse_edid(base), "cta").raw)
    damaged[140] = 99
    candidate = mod.remove_extension(parse_edid(bytes(damaged)), 1).raw
    assert candidate == base
    validate_draft(candidate)
    review = review_document(bytes(damaged), candidate)
    assert review["can_draft"] and not review["can_activate"]


@pytest.mark.parametrize(("change", "message"), [
    (lambda d: mod.set_hdmi_physical_address(d, "2.0.0.0"), "physical address"),
    (lambda d: mod.set_hdr_static(d, eotf_hdr=True), "HDR transfer functions"),
    (lambda d: mod.set_colorimetry(d, dci_p3=True), "colorimetry"),
    (lambda d: mod.set_y420_capability_map(d, [0, 1, 12]), "4:2:0"),
])
def test_new_capabilities_do_not_authorize_themselves(lg_g4, change, message):
    from edid_wizard.editor import review_document

    out = change(lg_g4).raw
    review = review_document(lg_g4.raw, out)
    assert review["can_draft"]
    with pytest.raises(ValueError, match=message):
        validate_candidate(lg_g4.raw, out)
    assert not review["can_activate"] and message in review["activation_errors"][0]


def test_audio_alternatives_respect_the_original_profile(lg_g4):
    restricted = mod.set_audio_format(lg_g4, 0, channels=2, sample_rates_khz=[48], bit_depths=[16])
    validate_candidate(lg_g4.raw, restricted.raw)
    with pytest.raises(ValueError, match="Audio format 1"):
        validate_candidate(restricted.raw, lg_g4.raw)


def test_vrr_implicit_max_depends_on_modes(lg_g4):
    explicit = mod.set_vrr_range(lg_g4, 40, 120)
    by_mode = mod.set_vrr_range(lg_g4, 40, 0)
    with pytest.raises(ValueError, match="HDMI VRR"):
        validate_candidate(explicit.raw, by_mode.raw)
    validate_candidate(by_mode.raw, explicit.raw)
    with pytest.raises(ValueError, match="Forum features"):
        validate_candidate(mod.set_allm(lg_g4, False).raw, lg_g4.raw)


def _vrr_by_mode(revision, *, scdb=False, vics=()):
    base = bytearray(_display())
    base[17], base[19] = 34, revision
    base[90:108] = b"\0\0\0\xfc\0" + b"Panel\n".ljust(13, b" ")
    doc = mod.add_extension(parse_edid(checksum_block(base)), "cta")
    if vics:
        doc = mod.edit_record(doc, 1, "add", wire=encode_cta(2, bytes(vics)))
    doc = mod.edit_record(doc, 1, "add", wire=encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44")))
    prefix = "79 00 00" if scdb else "d8 5d c4"
    forum = encode_cta(7 if scdb else 3, bytes.fromhex(prefix + " 01 78 80 00 00 28 00"))
    return mod.edit_record(doc, 1, "add", wire=forum)


def _fva_sink(maximum, *, scdb=False, vics=(), tmds=375, frl=0):
    doc = _vrr_by_mode(4, scdb=scdb, vics=vics)
    doc = mod.set_max_tmds_character_rate(doc, tmds if tmds > 340 else 0)
    if tmds <= 340:
        doc = mod.set_hdmi_tmds_clock(doc, tmds)
    doc = mod.set_max_frl_rate(doc, frl)
    doc = mod.set_hdmi_forum_features(doc, fva=True, negative_mvrr=True)
    return mod.set_vrr_range(doc, 40, maximum)


def test_hdmi_vrr_requires_a_retained_base_timing():
    # VIC 47 is progressive. VIC 46 has the same field rate but is interlaced.
    # Neither that field rate nor the 120 Hz Linux inference can back VRRmax.
    source = mod.set_vrr_range(_vrr_by_mode(3, vics=(47, 46)), 40, 120)
    removed = mod.set_vrr_range(_vrr_by_mode(3, vics=(46,)), 40, 120)
    for check in (validate_export, validate_candidate):
        check(source.raw, source.raw)
        with pytest.raises(ValueError, match="HDMI VRR maximum of 120 Hz.*60 Hz"):
            check(source.raw, removed.raw)


def _discrete(source):
    return mod.set_base_features(mod.set_display_range_limits(source, timing_support=1), continuous_frequency=False)


@pytest.mark.parametrize("scdb", [False, True])
def test_mode_relative_vrr_uses_eligible_base_rates(scdb):
    # VIC 46 is 120 fields/s, but the only eligible progressive timing is 60 Hz.
    source = _vrr_by_mode(4, scdb=scdb, vics=(46,))
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        mod.set_vrr_goal(source, 48, 60)
    discrete = _discrete(source)
    assert mod.set_vrr_goal(discrete, 48, 60).raw == mod.set_vrr_range(discrete, 48, 0).raw
    with pytest.raises(ValueError, match="exceeds HDMI VRR limits"):
        mod.set_vrr_goal(source, 48, 120)

    # Directly setting a mode-relative field does not promise a fixed ceiling.
    narrowed = mod.set_vrr_range(source, 48, 0)
    expanded = _vrr_by_mode(4, scdb=scdb, vics=(46, 47))
    base = bytearray(source.raw[:128])
    base[54:56] = (7425).to_bytes(2, "little")  # 30 Hz is also ineligible.
    lost = checksum_block(base) + source.raw[128:]
    for check in (validate_export, validate_candidate):
        check(source.raw, narrowed.raw)
        check(lost, lost)  # Preserve an inherited discrepancy.
        with pytest.raises(ValueError, match="HDMI VRR exceeds"):
            check(source.raw, expanded.raw)
        with pytest.raises(ValueError, match="HDMI VRR requires a listed progressive timing"):
            check(source.raw, lost)


def test_mode_relative_vrr_ignores_fast_vactive_multipliers():
    # A fixed maximum could use the 720p60 × 5 path. A zero maximum follows BRR.
    source = _fva_sink(0, vics=(4,))
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        mod.set_vrr_goal(source, 40, 60)
    source = _discrete(source)
    assert mod.set_vrr_goal(source, 40, 60).raw == source.raw
    with pytest.raises(ValueError, match="exceeds HDMI VRR limits"):
        mod.set_vrr_goal(source, 40, 100)
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="HDMI VRR exceeds"):
            check(source.raw, mod.set_vrr_range(source, 40, 100).raw)


@pytest.mark.parametrize("scdb", [False, True])
@pytest.mark.parametrize(("tail", "expected"), [
    ("10", "00"),  # CinemaVRR with no minimum or maximum bytes.
    ("40 00 00 30", "00 00 00 00"),  # Quick Media Switching with both target rate flags.
    ("7f 28 00 30", "27 00 00 00"),  # Preserve MDelta, FVA, ALLM and FAPA.
])
def test_explicit_hdmi_off_includes_media_refresh(scdb, tail, expected):
    doc = _vrr_by_mode(4, scdb=scdb)
    prefix = doc.cta.hf_vsdb.raw_payload[:7]
    wire = encode_cta(7 if scdb else 3, prefix + bytes.fromhex(tail))
    source = mod.edit_record(doc, 1, "replace", position=1, wire=wire)
    assert mod.cap_refresh(source, 144).cta.hf_vsdb.raw_payload == source.cta.hf_vsdb.raw_payload
    if not source.cta.hf_vsdb.vrr_enabled:
        with pytest.raises(ValueError, match="No enabled HDMI"):
            mod.set_vrr_goal(source, 48, 60)
    off = mod.set_vrr_goal(source, 0, 0)
    assert off.cta.hf_vsdb.raw_payload == prefix + bytes.fromhex(expected)
    assert mod.set_vrr_range(source, 0, 0).raw == mod.set_vrr_goal(off, 0, 0).raw == off.raw
    validate_export(source.raw, off.raw)
    validate_candidate(source.raw, off.raw)


def test_exact_floor_handles_the_cinema_vrr_exception():
    source = mod.set_hdmi_forum_features(mod.set_vrr_range(_vrr_by_mode(4), 24, 0), cinema_vrr=True, m_delta=True)
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        mod.set_vrr_goal(source, 24, 60)
    source = _discrete(source)
    assert mod.set_vrr_goal(source, 24, 60).raw == source.raw
    # An individual range-field edit preserves the separate cinema flag.
    direct = mod.set_vrr_range(source, 48, 0)
    assert direct.cta.hf_vsdb.cinema_vrr
    strict = mod.set_vrr_goal(source, 48, 60)
    assert strict.raw == mod.set_hdmi_forum_features(direct, cinema_vrr=False).raw
    assert strict.cta.hf_vsdb.m_delta
    validate_candidate(source.raw, strict.raw)


@pytest.mark.parametrize("cinema_only", [False, True])
def test_mdelta_is_a_rate_change_preference_for_activation(cinema_only):
    from edid_wizard.validation import validate_candidate_report

    source = _vrr_by_mode(4)
    if cinema_only:
        source = mod.set_hdmi_forum_features(mod.set_vrr_range(source, 0, 0), cinema_vrr=True)
    limited = mod.set_hdmi_forum_features(source, m_delta=True)
    validate_candidate(source.raw, limited.raw)
    validate_export(limited.raw, source.raw)
    # D3.17: clearing advisory MDelta emits a warning instead of blocking activation.
    rep = validate_candidate_report(limited.raw, source.raw)
    assert rep.ok and any(i.code == "hdmi_vrr_mdelta_cleared" and "MDelta" in i.message for i in rep.warnings)
    validate_candidate(limited.raw, mod.set_vrr_range(source, 0, 0).raw)


def test_hdmi_vrr_preserves_an_inherited_fractional_discrepancy_until_support_is_removed(lg_g4):
    # The three detailed timings are just below the factory 144 Hz declaration.
    kept = mod.set_vrr_range(lg_g4, 48, 144)
    doc = lg_g4
    for _ in range(3):
        doc = mod.remove_displayid_timing(doc, 0)
    for check in (validate_export, validate_candidate):
        check(lg_g4.raw, kept.raw)
        check(lg_g4.raw, mod.set_vrr_range(doc, 40, 120).raw)
        for maximum in (144, 130):
            with pytest.raises(ValueError, match=f"HDMI VRR maximum of {maximum} Hz.*120 Hz"):
                check(lg_g4.raw, mod.set_vrr_range(doc, 40, maximum).raw)


@pytest.mark.parametrize(("vics", "tmds", "frl", "expected"), [
    ((), 375, 0, 115.384615),  # Table 7-17, 1080p60 × 2
    ((4,), 225, 0, 166.666667),  # 720p60 × 3
    ((4,), 375, 0, 258.620690),  # Table 7-17, 720p60 × 5
    ((62,), 375, 0, 115.384615),  # 720p30 cannot be a VRR base timing
    ((82,), 600, 2, 282.258065),  # FRL 18 Gbit/s after overhead permits ×7, not ×8
    ((4,), 600, 6, 600),  # FVA factor is limited to 16
])
def test_hdmi_fva_vrr_ceiling(vics, tmds, frl, expected):
    doc = _fva_sink(int(expected), vics=vics, tmds=tmds, frl=frl)
    signals = (m.signal for m in inventory(doc).supported())
    assert hdmi_vrr_ceiling(link_limits(doc), signals) == pytest.approx(expected, abs=0.000001)


@pytest.mark.parametrize("scdb", [False, True])
def test_hdmi_fva_vrr_rechecks_the_edited_link(scdb):
    source = _fva_sink(258, scdb=scdb, vics=(4,))
    reduced = _fva_sink(115, scdb=scdb)
    legacy = _fva_sink(115, scdb=scdb, tmds=300)
    for check in (validate_export, validate_candidate):
        check(source.raw, reduced.raw)
        check(reduced.raw, legacy.raw)
        with pytest.raises(ValueError, match="HDMI VRR maximum of 116 Hz.*115 Hz"):
            check(source.raw, mod.set_vrr_range(reduced, 40, 116).raw)
        for lost in (mod.set_hdmi_tmds_clock(legacy, 295), mod.set_hdmi_forum_features(legacy, negative_mvrr=False)):
            with pytest.raises(ValueError, match="HDMI VRR maximum of 115 Hz.*60 Hz"):
                check(legacy.raw, lost.raw)
            check(legacy.raw, mod.set_vrr_range(lost, 40, 0).raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_hdmi_fva_dependencies_and_vrr_disable(scdb):
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    source = _fva_sink(115, scdb=scdb)
    disabled = mod.set_vrr_range(source, 0, 0)
    assert disabled.cta.hf_vsdb.raw_payload == source.cta.hf_vsdb.raw_payload[:7] + bytes([4, 0, 0])
    for check, report_fn in (
        (validate_export, validate_export_report),
        (validate_candidate, validate_candidate_report),
    ):
        check(source.raw, disabled.raw)
        for doc, reason in (
            (mod.set_hdmi_forum_features(source, fva=False), "requires Fast Vactive"),
            (mod.set_hdmi_forum_features(disabled, negative_mvrr=True), "nonzero VRR minimum"),
            (mod.set_hdmi_tmds_clock(source, 300), "340 MHz legacy TMDS clock"),
            (mod.set_hdmi_tmds_clock(mod.set_max_tmds_character_rate(source, 0), 0), "nonzero TMDS clock"),
        ):
            # D3.16: editor-only FVA profile rules emit spec_profile warnings.
            rep = report_fn(source.raw, doc.raw)
            assert any(i.tier == "spec_profile" and reason in i.message for i in rep.warnings)


@pytest.mark.parametrize("revision", [3, 4])
def test_inferred_modes_cannot_authorize_a_higher_listed_vrr_ceiling(revision, monkeypatch):
    from edid_wizard import system
    from edid_wizard.editor import review_document
    from edid_wizard.persist import _state

    monkeypatch.setattr(_state, "read_installation", lambda connector: None)
    port = "card0-HDMI-A-1"
    source = _vrr_by_mode(revision)
    # Only 60 Hz is listed. DRM can infer 120 Hz on 1.3 or 87 Hz on 1.4.
    expanded = (mod.set_vrr_range(source, 40, 100) if revision == 3
                else mod.set_established_timings(source, ["640x480@75"]))
    review = review_document(source.raw, expanded.raw)
    assert review["can_draft"] and not review["valid_export"] and not review["can_activate"]
    reduced = mod.set_vrr_range(source, 48, 0)
    assert review_document(source.raw, reduced.raw)["can_activate"]
    for check, args in (
        (validate_export, ()), (validate_candidate, ()),
        (system.validate_connector_candidate, (port,)), (_state.validate_delivery, (port,)),
    ):
        with pytest.raises(ValueError, match="HDMI VRR"):
            check(*args, source.raw, expanded.raw)
        check(*args, source.raw, reduced.raw)


def test_inferred_modes_still_constrain_linux_vrr():
    by_mode = _vrr_by_mode(3)
    limited = mod.set_vrr_range(by_mode, 40, 100)
    # The listed 60 Hz is in bounds, but Linux also infers a 120 Hz mode.
    validate_export(limited.raw, by_mode.raw)
    with pytest.raises(ValueError, match="HDMI VRR"):
        validate_candidate(limited.raw, by_mode.raw)


def test_forum_record_must_remain_paired_with_hdmi(lg_g4):
    rows = [r.wire for r in cta_records(lg_g4.cta.raw)]
    rows.insert(5, rows.pop(4))
    invalid = parse_edid(lg_g4.raw[:256] + pack_cta(lg_g4.cta.raw, rows) + lg_g4.raw[384:])
    with pytest.raises(ValueError, match="immediately follow"):
        validate_export(lg_g4.raw, invalid.raw)
    # The existing fault must not make an isolated correction impossible.
    validate_candidate(invalid.raw, lg_g4.raw)


def _with_displayid(*records):
    result = mod.add_extension(parse_edid(_display()), "displayid-2")
    for row in records:
        result = mod.edit_record(result, 1, "add", wire=row)
    return result.raw


@pytest.mark.parametrize(("method", "clock"), [(2, "9f0302"), (3, "ce0302")])
def test_type_x_alternate_minimum_requires_an_original_signal_for_activation(method, clock):
    from edid_wizard.editor import review_document

    ordinary = _with_displayid()
    alternate = _with_displayid(encode_displayid(
        0x2A, 0x20, bytes([method]) + bytes.fromhex("7f07 3704 3b 00 01"),
    ))
    validate_export(ordinary, alternate)
    result = review_document(ordinary, alternate)
    assert result["valid_export"] and not result["can_activate"]
    assert "alternate Type X blanking" in result["activation_errors"][0]
    with pytest.raises(ValueError, match="alternate Type X blanking"):
        validate_candidate(ordinary, alternate)
    validate_candidate(alternate, alternate)

    # A different encoding of the exact same physical signal establishes support.
    timing = bytes.fromhex(clock + " 04 7f07 4f00 0780 1f00 3704 1300 0500 0700")
    original = _with_displayid(encode_displayid(0x22, 2, timing))
    validate_candidate(original, alternate)
    mismatch = _with_displayid(encode_displayid(0x22, 2, timing[:8] + b"\x06" + timing[9:]))
    with pytest.raises(ValueError, match="alternate Type X blanking"):
        validate_candidate(mismatch, alternate)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("options", [0, 1, 0x20, 0x80])
def test_cta_type_x_standard_timing_advice_matches_the_full_signal(nested, options):
    from edid_wizard.diagnostics import observations

    timing = bytes([options]) + bytes.fromhex("7f07 af04 3b")
    row = encode_cta(7, b"\x2a\x00" + timing)
    if nested:
        doc = parse_edid(_with_displayid(encode_displayid(0x81, 0, row)))
    else:
        doc = mod.edit_record(mod.add_extension(parse_edid(_display()), "cta"), 1, "add", wire=row)
    advice = [s for s in observations(doc) if "Standard Timing ID D1 00" in s]
    # 1920x1200 CVT at 193.250 MHz is DMT 45h. RB1 at 154 MHz, stereo
    # and a separate 4:2:0 capability cannot be substituted by the same ID.
    assert bool(advice) == (options == 0)
    if advice:
        assert "prefers that code in the base block" in advice[0]
        full = bytearray(doc.raw)
        full[38:54] = bytes.fromhex("3140 314c 314f 3159 4540 454c 454f 4559")
        full[:128] = checksum_block(full[:128])
        assert any("prefers that code in CTA Type VIII" in s for s in observations(parse_edid(bytes(full))))


def _type_x_transport(carrier, *options):
    # 1080p60 RB2. Each descriptor independently controls 4:2:0 and the fractional rate.
    timings = b"".join(bytes([flags]) + bytes.fromhex("7f07 3704 3b") for flags in options)
    if carrier == "native":
        return _with_displayid(encode_displayid(0x2A, 0, timings))
    row = encode_cta(7, b"\x2a\x00" + timings)
    if carrier == "nested":
        return _with_displayid(encode_displayid(0x81, 0, row))
    doc = mod.add_extension(parse_edid(_display()), "cta")
    return mod.edit_record(doc, 1, "add", wire=row).raw


@pytest.mark.parametrize("carrier", ["native", "cta", "nested"])
@pytest.mark.parametrize("options", [
    (0x82,),        # Only the integer signal advertises 4:2:0.
    (0x82, 0x12),   # The fractional signal exists separately without 4:2:0.
    (0x12, 0xF2),   # Only a reserved stereo descriptor claims 4:2:0 at both rates.
])
def test_type_x_420_requires_valid_evidence_at_each_clock(carrier, options):
    original = _type_x_transport(carrier, *options)
    expanded = _type_x_transport(carrier, 0x92)
    validate_candidate(original, original)
    validate_export(original, expanded)
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(original, expanded)


@pytest.mark.parametrize("source,target", [("native", "cta"), ("cta", "nested"), ("nested", "native")])
def test_type_x_fractional_420_follows_the_signal_across_carriers(source, target):
    original = _type_x_transport(source, 0x92)
    validate_candidate(original, _type_x_transport(target, 0x92))
    validate_candidate(original, _type_x_transport(target, 0x82))
    with pytest.raises(ValueError, match="4:2:0"):
        validate_candidate(_type_x_transport(source, 0x82), _type_x_transport(target, 0x92))


@pytest.mark.parametrize("tag", [0x24, 0x2A])
def test_new_fractional_rate_must_fit_original_vertical_limits(tag):
    before = _with_displayid(encode_displayid(tag, 0, bytes.fromhex("02 7f07 3704 3b")))
    after = _with_displayid(encode_displayid(tag, 0, bytes.fromhex("12 7f07 3704 3b")))
    validate_candidate(before, after)

    def limited(raw, min_v=60):
        base = bytearray(raw[:128])
        base[77] = min_v
        return checksum_block(base) + raw[128:]

    # D3.2: 59.940 Hz is within nominal tolerance of min_v=60, still rejected against min_v=61.
    for verify in (validate_export, validate_candidate):
        verify(limited(before, 60), limited(after, 60))
        with pytest.raises(ValueError, match=r"59\.940 Hz outside vertical range"):
            verify(limited(before, 61), limited(after, 61))
        verify(limited(after, 61), limited(after, 61))


@pytest.mark.parametrize("nested", [False, True])
def test_type_x_invalid_cta_size_cannot_authorize_a_native_signal(nested):
    timing = bytes.fromhex("02 7f07 3704 3b 00 01")

    def wrapped(raw):
        row = encode_cta(7, b"\x2a\x20" + raw)
        if nested:
            return _with_displayid(encode_displayid(0x81, 0, row))
        doc = mod.add_extension(parse_edid(_display()), "cta")
        return mod.edit_record(doc, 1, "add", wire=row).raw

    original = wrapped(timing)
    modes = inventory(parse_edid(original))
    assert len(modes.modes) == 2 and len(list(modes.supported())) == 1
    validate_candidate(original, original)
    changed = wrapped(timing[:5] + b"\x3a" + timing[6:])
    with pytest.raises(ValueError, match="unsupported carrier layout"):
        validate_candidate(original, changed)
    repaired = _with_displayid(encode_displayid(0x2A, 0x20, timing))
    validate_export(original, repaired)
    with pytest.raises(ValueError, match="alternate Type X blanking"):
        validate_candidate(original, repaired)


def test_type_x_alternate_minimum_checks_both_clocks_without_double_rounding():
    nominal = _with_displayid(encode_displayid(0x2A, 0x20, bytes.fromhex("02 5505 ff02 3a 00 01")))
    both = _with_displayid(encode_displayid(0x2A, 0x20, bytes.fromhex("12 5505 ff02 3a 00 01")))
    mode = inventory(parse_edid(both)).modes[-1]
    # 1446 * 783 * 59 / 1001 gives 66734. Scaling 66800 gives just 66733.
    assert [s.pixel_clock_khz for s in mode.signals()] == [66800, 66734]
    assert mode.fractional_signal.sync == mode.signal.sync
    validate_export(nominal, both)
    with pytest.raises(ValueError, match=r"58\.941 Hz.*alternate Type X blanking"):
        validate_candidate(nominal, both)
    validate_candidate(both, both)
    validate_candidate(both, nominal)


@pytest.mark.parametrize(("payload", "requested", "calculated"), [
    ("031f0357028a", 460, "459.999"),
    ("031f0357028ae001", 440, "438.931"),
])
def test_type_x_review_reports_calculated_blanking(payload, requested, calculated):
    from edid_wizard.editor import review_document

    data = bytes.fromhex(payload)
    candidate = _with_displayid(encode_displayid(0x2A, (len(data) - 6) << 4, data))
    review = review_document(_with_displayid(), candidate)
    assert review["valid_export"] and review["can_activate"] == (requested == 460)
    note, = [w for w in review["warnings"] if "requests" in w and "vertical blanking" in w]
    assert f"requests {requested} µs" in note and f"{calculated} µs" in note


@pytest.mark.parametrize("maximum", [0, 120])
def test_dynamic_video_zero_minimum_survives_caps_and_explicit_disable_removes_the_block(maximum):
    raw = _with_displayid(encode_displayid(0x25, 0, bytes.fromhex("ff0000 ffff0f 00") + bytes([maximum, 128])))
    doc = parse_edid(raw)
    capped = mod.cap_refresh(doc, 100)
    disabled = mod.set_vrr_goal(doc, 0, 0)
    span, = capped.displayid.timing_ranges
    assert (span.min_hz, span.max_hz) == (0, min(maximum, 100))
    assert not disabled.displayid.timing_ranges
    for verify in (validate_export, validate_candidate):
        verify(raw, capped.raw)
        verify(raw, disabled.raw)
    with pytest.raises(ValueError, match="positive"):
        mod.set_vrr_goal(doc, 0, 100)


def test_displayid_adaptive_sync_applies_to_every_row():
    rates = b"".join(bytes.fromhex("03 7f07 3704") + bytes([hz - 1]) for hz in (90, 100, 110, 120))

    def variant(maximum):
        ranges = bytes([1, 0, 40, 119, 0, 0, 0, 0, 48, maximum - 1, 0, 0])
        return _with_displayid(encode_displayid(0x2A, 0, rates), encode_displayid(0x2B, 0, ranges))

    narrow, original, expanded = [variant(hz) for hz in (90, 100, 110)]
    validate_candidate(original, narrow)
    with pytest.raises(ValueError, match="adaptive sync"):
        validate_candidate(original, expanded)


def test_adaptive_sync_requires_a_matching_advertised_rb3_when_edited_or_orphaned():
    timing = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77"))
    band = encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00"))
    original = _with_displayid(timing, band)
    unsupported = _with_displayid(timing, encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 63 00 00")))
    orphaned = _with_displayid(band)
    for check in (validate_export, validate_candidate):
        check(original, original)
        check(orphaned, orphaned)
        check(orphaned, _with_displayid())
        with pytest.raises(ValueError, match="120 Hz.*CVT-RB3"):
            check(original, orphaned)
        with pytest.raises(ValueError, match="100 Hz.*CVT-RB3"):
            check(original, unsupported)
        with pytest.raises(ValueError, match="Duplicate DisplayID adaptive sync"):
            check(original, _with_displayid(timing, band, band))


@pytest.mark.parametrize("tag,flags,detail", [
    (0x22, 2, "e03004 04 7f07 4f00 0780 1f00 3704 3f00 3100 0700"),
    (0x24, 0, "02 7f07 3704 77"),
    (0x2A, 0, "03 7f07 3704 77"),
])
def test_reserved_displayid_stereo_cannot_establish_timing_support(tag, flags, detail):
    def timing(code):
        data = bytearray.fromhex(detail)
        data[3 if tag == 0x22 else 0] |= code << 5
        return encode_displayid(tag, flags, bytes(data))

    inherited = _with_displayid(timing(3))
    assert not displayid_rb3_rates(inventory(parse_edid(inherited)))
    for code in range(3):
        modes = inventory(parse_edid(_with_displayid(timing(code), timing(3))))
        assert len(modes.reserved_stereo) == 1
        assert displayid_rb3_rates(modes) == (set() if tag == 0x24 else {120})
    added = _with_displayid(timing(3), encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00")))
    for check in (validate_export, validate_candidate):
        check(inherited, inherited)
        with pytest.raises(ValueError, match="Reserved.*stereo"):
            check(_with_displayid(timing(0)), inherited)
        with pytest.raises(ValueError, match="120 Hz.*CVT-RB3"):
            check(inherited, added)
        with pytest.raises(ValueError, match="pixel clock"):
            check(inherited, _with_displayid(timing(0)))


@pytest.mark.parametrize("tag,flags,detail", [
    (0x22, 2, "e03004 04 7f07 4f00 0780 1f00 3704 3f00 3100 0700"),
    (0x24, 0, "02 7f07 3704 77"),
    (0x2A, 0, "03 7f07 3704 77"),
])
@pytest.mark.parametrize("code", [1, 2])
def test_stereo_claim_needs_the_interface_and_the_original_timing(tag, flags, detail, code):
    from edid_wizard.diagnostics import observations
    from edid_wizard.validation import validate_draft

    def timing(value):
        data = bytearray.fromhex(detail)
        data[3 if tag == 0x22 else 0] |= value << 5
        return encode_displayid(tag, flags, bytes(data))

    interface = encode_displayid(0x27, 0, bytes.fromhex("02 00 00"))
    mono = _with_displayid(timing(0), interface)
    stereo = _with_displayid(timing(code), interface)
    orphan = _with_displayid(timing(code))
    validate_draft(orphan)
    assert any("without a stereo" in issue for issue in observations(parse_edid(orphan)))
    validate_export(mono, stereo)
    for check in (validate_export, validate_candidate):
        check(stereo, stereo)
        check(orphan, orphan)
        with pytest.raises(ValueError, match="without a stereo"):
            check(stereo, orphan)
        with pytest.raises(ValueError, match="without a stereo"):
            check(_with_displayid(timing(0)), orphan)
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(mono, stereo)
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(stereo, _with_displayid(timing(3 - code), interface))


@pytest.mark.parametrize("selector", [0x40, 0xC0])
@pytest.mark.parametrize("code", ["41 10", "01 52", "81 01", "41 00", "00"])
def test_stereo_method_for_other_codes_does_not_cover_native_timing(selector, code):
    # A 120 Hz native Type X cannot use a method restricted to a 60 Hz code.
    timing = encode_displayid(0x2A, 0, bytes.fromhex("23 7f07 3704 77"))
    general = encode_displayid(0x27, 0, bytes.fromhex("02 00 00"))
    listed = encode_displayid(0x27, selector, bytes.fromhex("02 01 00 " + code))
    full = _with_displayid(timing, general, listed)
    for check in (validate_export, validate_candidate):
        check(full, full)
        with pytest.raises(ValueError, match="without a stereo"):
            check(full, _with_displayid(timing, listed))


@pytest.mark.parametrize("selector", [0x40, 0xC0])
@pytest.mark.parametrize("codes", ["41 10", "01 52", "81 01 41 10"])
def test_stereo_timing_code_requires_matching_clock_totals_and_sync(selector, codes):
    raw = bytearray.fromhex("134402 24 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    method = encode_displayid(0x27, selector, bytes.fromhex("02 00 00 " + codes))
    timing = encode_displayid(0x22, 2, bytes(raw))
    complete = _with_displayid(timing, method)
    validate_export(_with_displayid(), complete)
    validate_candidate(complete, complete)
    for i in (0, 6, 8, 9):
        altered = raw.copy()
        altered[i] ^= 0x80 if i == 9 else 1
        with pytest.raises(ValueError, match="without a stereo"):
            validate_export(complete, _with_displayid(encode_displayid(0x22, 2, bytes(altered)), method))


def test_stereo_only_cannot_supply_mono_without_an_independent_declaration():
    method = encode_displayid(0x27, 0, bytes.fromhex("02 00 00"))

    def profile(*codes):
        timings = b"".join(bytes([3 | (code << 5)]) + bytes.fromhex("7f07 3704 77") for code in codes)
        return _with_displayid(encode_displayid(0x2A, 0, timings), method)

    mono = profile(0)
    validate_export(profile(1), mono)
    validate_candidate(profile(2), mono)
    validate_candidate(profile(1, 0), mono)
    validate_candidate(profile(1, 2), mono)
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(profile(1), mono)


def test_stereo_companion_in_continuation_and_opaque_future_revision():
    timing = encode_displayid(0x2A, 0, bytes.fromhex("23 7f07 3704 77"))
    interface = encode_displayid(0x27, 0, bytes.fromhex("02 00 00"))
    complete = _with_displayid(timing, interface)
    changed = mod.add_extension(parse_edid(_with_displayid(timing)), "displayid-2")
    other = mod.edit_record(changed, 2, "add", wire=interface)
    validate_candidate(complete, other.raw)
    opaque = _with_displayid(timing, encode_displayid(0x27, 1, bytes.fromhex("02 00 00")))
    with pytest.raises(ValueError, match="without a stereo"):
        validate_export(complete, opaque)


@pytest.mark.parametrize("selector", [0, 0x40, 0x80, 0xC0])
def test_stereo_all_timings_applies_to_additional_type_viii_only_for_selector_two(selector):
    codes = bytes.fromhex("02 00 00") + (bytes.fromhex("41 10") if selector & 0x40 else b"")
    interface = encode_displayid(0x27, selector, codes)
    original = _with_displayid(interface)
    changed = _with_displayid(interface, encode_displayid(0x23, 0, b"\x04"))
    validate_export(original, changed)
    if selector == 0x80:
        with pytest.raises(ValueError, match="stereo"):
            validate_candidate(original, changed)
    else:
        validate_candidate(original, changed)


@pytest.mark.parametrize("code", [1, 2])
def test_stereo_in_nested_cta_is_independent_of_native_displayid(code):
    def nested(value):
        data = bytes((0x2A, 0, 3 | value << 5)) + bytes.fromhex("7f07 3704 77")
        return _with_displayid(encode_displayid(0x81, 0, encode_cta(7, data)))

    validate_export(nested(0), nested(code))
    validate_candidate(nested(code), nested(code))
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(nested(0), nested(code))


@pytest.mark.parametrize("flag", [0x20, 0x21, 0x40, 0x41, 0x60, 0x61])
def test_stereo_dtd_not_authorized_by_a_continuous_range(flag):
    data = bytearray(_display())
    data[35] |= 0x20  # A separate usable mode even when DRM ignores the stereo DTD.
    original = checksum_block(data)
    data[54 + 17] |= flag
    candidate = checksum_block(data)
    validate_export(original, candidate)
    with pytest.raises(ValueError, match="stereo"):
        validate_candidate(original, candidate)


def test_reserved_stereo_does_not_inflate_the_hdmi_mode_ceiling():
    source = mod.add_extension(_vrr_by_mode(4), "displayid-2")
    timing = encode_displayid(0x2A, 0, bytes.fromhex("63 7f07 3704 77"))
    source = mod.edit_record(source, 2, "add", wire=timing)
    for check in (validate_export, validate_candidate):
        check(source.raw, mod.set_vrr_range(source, 48, 0).raw)
        with pytest.raises(ValueError, match="HDMI VRR"):
            check(source.raw, mod.set_vrr_range(source, 40, 100).raw)


def test_inherited_reserved_stereo_in_nested_cta_cannot_back_new_adaptive_sync():
    nested = encode_displayid(0x81, 0, encode_cta(7, bytes.fromhex("2a 00 63 7f07 3704 77")))
    inherited = _with_displayid(nested)
    added = _with_displayid(nested, encode_displayid(0x2B, 0, bytes.fromhex("10 00 30 77 00 00")))
    assert not displayid_rb3_rates(inventory(parse_edid(inherited)))
    for check in (validate_export, validate_candidate):
        check(inherited, inherited)
        with pytest.raises(ValueError, match="120 Hz.*CVT-RB3"):
            check(inherited, added)


@pytest.mark.parametrize("detail,rate", [
    ("e03004 04 7f07 4f00 0780 1f00 3704 3f00 3100 0700", 120),
    ("196504 04 7f07 9700 0780 1f00 3704 4d00 1e00 0700", 120),  # extended blanking and early sync
    ("b38503 04 7f07 8f00 0780 1f00 3704 2500 0a00 0700", 100),  # alternate blanking
])
def test_exact_rb3_equivalent_requires_clock_polarity_and_porch(detail, rate):
    def recognized(data):
        raw = _with_displayid(encode_displayid(0x22, 2, data))
        return displayid_rb3_rates(inventory(parse_edid(raw)))

    wire = bytes.fromhex(detail)
    assert recognized(wire) == {rate}
    for pos, mask in ((0, 1), (9, 128), (16, 1)):
        changed = bytearray(wire)
        changed[pos] ^= mask
        assert recognized(bytes(changed)) == set()


@pytest.mark.parametrize("byte,mask", [(0, 64), (0, 128), (4, 4), (4, 128)])
def test_displayid_reserved_adaptive_bits_are_preserved_only_while_unchanged(byte, mask):
    timing = encode_displayid(0x2A, 0, bytes.fromhex("03 7f07 3704 77"))
    data = bytearray.fromhex("10 00 00 77 00 00")

    def make():
        return _with_displayid(timing, encode_displayid(0x2B, 0, bytes(data)))

    original = make()
    assert parse_edid(original).displayid.adaptive_sync[0].min_hz == 0
    data[byte] |= mask
    dirty = make()
    data[2] = 48
    edited = make()
    for check in (validate_export, validate_candidate):
        check(dirty, dirty)
        check(dirty, original)
        with pytest.raises(ValueError, match="Reserved DisplayID adaptive sync"):
            check(original, dirty)
        with pytest.raises(ValueError, match="Reserved DisplayID adaptive sync"):
            check(dirty, edited)


def test_displayid_interface_depth_is_not_global():
    rgb = _with_displayid(encode_displayid(0x26, 0, bytes([6, 2]) + bytes(7)))
    extra = _with_displayid(encode_displayid(0x26, 0, bytes([6, 6]) + bytes(7)))
    validate_candidate(extra, rgb)
    with pytest.raises(ValueError, match="DisplayID interface"):
        validate_candidate(rgb, extra)


def test_nested_only_hdr_expansion_is_detected():
    def variant(eotf):
        cta = encode_cta(7, bytes([6, eotf, 1]))
        return _with_displayid(encode_displayid(0x81, 0, cta))

    with pytest.raises(ValueError, match="HDR transfer"):
        validate_candidate(variant(1), variant(5))
    validate_candidate(variant(5), variant(1))
