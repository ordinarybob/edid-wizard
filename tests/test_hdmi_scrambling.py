"""A Forum rate alone cannot authorize a new scrambled HDMI signal."""

import pytest

from edid_wizard import _frl
from edid_wizard import modifier as mod
from edid_wizard.editor import review_document
from edid_wizard.format import format_hf_vsdb
from edid_wizard.interchange import copy_indexed_extensions
from edid_wizard.layout import checksum_block, cta_records, encode_cta, pack_cta
from edid_wizard.parser import EdidData, parse_edid
from edid_wizard.signals import Signal
from edid_wizard.validation import (
    LinkLimits,
    _can_retain_dsc,
    _fits_link,
    validate_candidate,
    validate_draft,
    validate_export,
)
from tests.test_cru_interchange_parity import _reg
from tests.test_delivery import _display
from tests.test_hdmi_records import cta
from tests.test_signal_limits_checks import displayid, edid, limits


def _sink(
    *, scdb: bool = False, flags: int = 128, rate: int = 600, frl: int = 0, vic: int = 16,
    dsc: int | None = None, half: bool = False,
) -> EdidData:
    base = bytearray(_display(limit=65))
    base[126] = 1
    prefix = bytes.fromhex("79 00 00" if scdb else "d8 5d c4")
    forum = prefix + bytes([1, rate // 5, flags, frl << 4])
    if dsc is not None:
        # Keep nonzero neighbors in both selector bytes. Advertise DSC 1.2
        # with native 4:2:0, eight slices at 400 MHz and a 16 KiB chunk limit.
        forum = forum[:-1] + bytes([frl << 4 | 3, 0, 0, 0, 0xC0, dsc << 4 | 5, 15])
    return parse_edid(checksum_block(base) + cta(
        encode_cta(7, bytes([14, vic])) if half else encode_cta(2, bytes([vic])),
        encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44")),
        encode_cta(7 if scdb else 3, forum),
    ))


def _forum_v2(source):
    """Change just the version byte and the CTA checksum, independently of the field editors."""
    video, hdmi, forum = cta_records(source.cta.raw)
    payload = forum.payload[:3] + b"\x02" + forum.payload[4:]
    return parse_edid(source.raw[:128] + cta(video.wire, hdmi.wire, encode_cta(forum.tag, payload)))


@pytest.mark.parametrize("scdb", [False, True])
def test_unknown_forum_version_stays_offline_even_when_preserved_or_repaired(scdb):
    supported = _sink(scdb=scdb, frl=6)
    source = _forum_v2(supported)
    prefix = "79 00 00" if scdb else "d8 5d c4"
    assert source.cta.hf_vsdb.raw_payload == bytes.fromhex(prefix + " 02 78 80 60")
    assert any("Unsupported HDMI Forum version 2" in warning for warning in source.parse_warnings)
    edited = mod.set_base_features(source, gamma=2.3)
    assert edited.raw[:128] != source.raw[:128] and edited.raw[128:] == source.raw[128:]
    # An unknown source cannot establish the limits for a replacement version 1 block.
    for before, after in ((source, source), (source, edited), (supported, source), (source, supported)):
        validate_draft(after.raw)
        for validate in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match="Unsupported HDMI Forum version 2"):
                validate(before.raw, after.raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_unknown_forum_version_refuses_frl_edits_and_keeps_narrowed_copies_offline(scdb):
    # VIC 16 fits either rate. Only the unknown layout prevents this apparent reduction.
    original = _sink(scdb=scdb, frl=6)
    reduced = _sink(scdb=scdb, frl=3)
    assert mod.set_max_frl_rate(original, 3).raw == reduced.raw
    source, donor = _forum_v2(original), _forum_v2(reduced)
    with pytest.raises(ValueError, match="Unsupported HDMI Forum version 2"):
        mod.set_max_frl_rate(source, 3)

    edited, copied = copy_indexed_extensions(source.raw, _reg(1, donor.raw[128:]), "inf")
    assert copied == (1,) and edited == donor.raw
    review = review_document(source.raw, edited)
    assert review["changed"] and review["can_draft"]
    assert not review["valid_export"] and not review["can_activate"]
    for validate in (validate_export, validate_candidate):
        validate(original.raw, reduced.raw)
        with pytest.raises(ValueError, match="Unsupported HDMI Forum version 2"):
            validate(source.raw, edited)


@pytest.mark.parametrize("scdb", [False, True])
def test_unknown_forum_version_refuses_indirect_refresh_and_depth_edits(scdb):
    original = _sink(scdb=scdb, frl=6)
    variable = mod.set_vrr_range(original, 40, 0)
    disabled = mod.set_vrr_goal(variable, 0, 0)
    assert disabled.raw != variable.raw and disabled.raw == mod.set_vrr_range(variable, 0, 0).raw
    with pytest.raises(ValueError, match="Unsupported HDMI Forum version 2"):
        mod.set_vrr_goal(_forum_v2(variable), 0, 0)

    deep = mod.set_hdmi_forum_features(original, dc_420_30bit=True)
    # D1.29: limit_color_depth(8) also sets undefined EDID 1.4 base depth (0) to 8 bpc (0xA0).
    limited = mod.limit_color_depth(deep, 8)
    assert deep.raw != original.raw and limited.raw[128:] == original.raw[128:]
    assert limited.raw[20] == 0xA0 and limited.base.features.video_input.bit_depth == 8
    with pytest.raises(ValueError, match="Unsupported HDMI Forum version 2"):
        mod.limit_color_depth(_forum_v2(deep), 8)


def _dsc_profile(scdb, tail, frl=6):
    # Independent HF-VSDB and HF-SCDB vectors. VIC 16 fits even without FRL or DSC.
    sink = _sink(scdb=scdb, frl=frl)
    video, hdmi, forum = cta_records(sink.cta.raw)
    payload = forum.payload + bytes.fromhex("40 00 00 " + tail)
    return sink.raw[:128] + cta(video.wire, hdmi.wire, encode_cta(forum.tag, payload))


@pytest.mark.parametrize("scdb", [False, True])
@pytest.mark.parametrize(("frl", "tail", "issue"), [
    (0, "80 05 00", "nonzero HDMI Forum FRL"),
    (6, "80 05 00", "nonzero DSC FRL"),
    (6, "80 60 00", "nonzero slice selector"),
    (6, "80", "nonzero DSC FRL"),
    (6, "40 00 00", "DSC format flags"),
    (6, "08 00 00", "DSC format flags"),
    (6, "07 00 00", "DSC format flags"),
    (6, "00 60 00", "DSC FRL rate 6"),
    (6, "00 05 00", "slice selector is 5"),
    (6, "00 00 05", "DSC chunk code 5"),
])
def test_copied_dsc_companions_require_a_coherent_final_record(scdb, frl, tail, issue):
    original = _dsc_profile(scdb, "ff 65 05")
    donor = _dsc_profile(scdb, tail, frl)
    edited, copied = copy_indexed_extensions(original, _reg(1, donor[128:]), "inf")
    assert copied == (1,) and edited == donor
    validate_draft(edited)
    malformed = parse_edid(edited)
    inherited = mod.set_base_features(malformed, gamma=2.3)
    repaired = mod.set_dsc_1p2(malformed, False)
    assert not repaired.cta.hf_vsdb.issues
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=issue):
            validate(original, edited)
        validate(edited, inherited.raw)
        validate(edited, repaired.raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_disabling_dsc_clears_companions_and_preserves_qms(scdb):
    original = _dsc_profile(scdb, "ff 65 c5")
    source = parse_edid(original)
    disabled = mod.set_hdmi_forum_features(source, dsc_1p2=False)
    assert disabled.raw == _dsc_profile(scdb, "30 00 c0")
    assert mod.set_dsc_1p2(source, False).raw == disabled.raw
    assert mod.set_dsc_1p2(disabled, False).raw == disabled.raw
    assert not disabled.cta.hf_vsdb.issues
    assert mod.set_hdmi_forum_features(source, dsc_1p2=False, qms_tfr_max=False).raw == _dsc_profile(scdb, "10 00 c0")
    with pytest.raises(ValueError, match="disabling DSC"):
        mod.set_hdmi_forum_features(source, dsc_1p2=False, dsc_all_bpp=True)
    short = _sink(scdb=scdb)
    assert mod.set_dsc_1p2(short, False).raw == short.raw
    for validate in (validate_export, validate_candidate):
        validate(original, disabled.raw)
        validate(_dsc_profile(scdb, "7f 65 c5"), disabled.raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_active_dsc_zero_chunk_is_one_kib_and_missing_is_unclaimed(scdb):
    short = parse_edid(_dsc_profile(scdb, "80 65"))
    active = mod.set_dsc_max_chunk_bytes(short, 1)
    assert active.raw == _dsc_profile(scdb, "80 65 00")
    assert mod.set_dsc_max_chunk_bytes(active, 0).raw == active.raw
    assert active.cta.hf_vsdb.dsc_max_chunk_bytes == 1024 and not active.cta.hf_vsdb.issues
    assert short.cta.hf_vsdb.dsc_max_chunk_kib is None
    for validate in (validate_export, validate_candidate):
        validate(_dsc_profile(scdb, "80 65 05"), active.raw)
        with pytest.raises(ValueError, match="DSC chunk limit"):
            validate(short.raw, active.raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_removing_scdc_requires_removing_high_tmds_claim_even_with_only_low_modes(scdb):
    source = _sink(scdb=scdb)
    missing = mod.set_hdmi_forum_features(source, scdc_present=False)
    assert any("SCDC" in issue and "340 MHz" in issue for issue in missing.cta.hf_vsdb.issues)
    validate_draft(missing.raw)
    repaired = mod.set_max_tmds_character_rate(missing, 0)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="SCDC"):
            validate(source.raw, missing.raw)
        validate(source.raw, repaired.raw)
        with pytest.raises(ValueError, match="SCDC"):
            validate(missing.raw, source.raw)


@pytest.mark.parametrize("flags", [0x40, 0x08])
def test_removing_scdc_cannot_leave_read_request_or_low_rate_scrambling(flags):
    source = _sink(rate=0, flags=128 | flags)
    missing = mod.set_hdmi_forum_features(source, scdc_present=False)
    validate_draft(missing.raw)
    with pytest.raises(ValueError, match="SCDC"):
        validate_export(source.raw, missing.raw)


@pytest.mark.parametrize(("flags", "rate", "frl"), [(0, 600, 0), (0, 600, 6), (128, 400, 3)])
def test_preserved_invalid_forum_does_not_authorize_another_high_rate_mode(flags, rate, frl):
    source = _sink(flags=flags, rate=rate, frl=frl)
    changed = _sink(flags=flags, rate=rate, frl=frl, vic=97)  # 594 MHz
    validate_draft(changed.raw)
    for validate in (validate_export, validate_candidate):
        validate(changed.raw, mod.set_base_features(changed, gamma=2.3).raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(source.raw, changed.raw)


def test_high_rate_tmds_requires_no_optional_low_rate_scrambling_flag():
    validate_candidate(_sink().raw, _sink(vic=97).raw)


@pytest.mark.parametrize("scdb", [False, True])
@pytest.mark.parametrize(("vic", "half"), [(63, False), (97, True)])
def test_forum_rate_cannot_bridge_the_legacy_tmds_gap(scdb, vic, half):
    def limited(code, *, subsampled=False, frl=0):
        sink = _sink(scdb=scdb, vic=code, half=subsampled, frl=frl)
        return mod.set_hdmi_tmds_clock(sink, 225)

    # Both these timings need a 297 MHz TMDS character rate at 8 bpc.
    gap = limited(vic, subsampled=half)
    original = _sink(scdb=scdb, vic=vic, half=half)
    for validate in (validate_export, validate_candidate):
        validate(gap.raw, gap.raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(limited(16).raw, gap.raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(original.raw, gap.raw)
        frl = _sink(scdb=scdb, vic=vic, half=half, frl=2)
        validate(frl.raw, limited(vic, subsampled=half, frl=2).raw)
        validate(limited(96).raw, limited(97).raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_new_misplaced_hdmi_blocks_are_draft_only(scdb):
    sink = _sink(scdb=scdb)
    supported = mod.add_extension(sink, "cta")
    moved = mod.move_extension(supported, 1, 2)
    validate_draft(moved.raw)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="first CTA"):
            validate(supported.raw, moved.raw)
    # A block map can precede the first CTA, but SCDB needs physical block 1.
    mapped = mod.set_block_map(supported, True)
    if scdb:
        with pytest.raises(ValueError, match="SCDB"):
            validate_export(supported.raw, mapped.raw)
    else:
        validate_export(supported.raw, mapped.raw)


def test_unsupported_forum_claims_may_survive_only_unchanged():
    source = _sink(flags=0, frl=6)
    legacy_edit = mod.set_hdmi_tmds_clock(source, 300)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, legacy_edit.raw)
        with pytest.raises(ValueError, match="SCDC"):
            validate(source.raw, mod.set_max_frl_rate(source, 3).raw)
        with pytest.raises(ValueError, match="SCDC"):
            validate(source.raw, mod.set_max_tmds_character_rate(source, 500).raw)


def test_existing_frl_rate_issue_cannot_hide_a_different_fault():
    source = _sink(rate=0, frl=3)
    removed = mod.set_hdmi_forum_features(source, scdc_present=False)
    changed = mod.set_max_frl_rate(source, 2)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="SCDC"):
            validate(source.raw, removed.raw)
        with pytest.raises(ValueError, match="600 MHz"):
            validate(source.raw, changed.raw)


def test_losing_scdc_also_invalidates_retained_mode_above_uncompressed_budget():
    source = _sink(vic=118)  # 1188 MHz, already above the 600 MHz link
    reduced = _sink(vic=118, flags=0, rate=0)
    validate_draft(reduced.raw)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(source.raw, reduced.raw)


@pytest.mark.parametrize("half", [False, True])
@pytest.mark.parametrize("link", [
    LinkLimits(hdmi=True, tmds_mhz=340),
    LinkLimits(hdmi=True, tmds_mhz=600),
    LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=600, frl=6),
])
def test_scrambling_threshold_is_measured_in_characters_not_pixels(half, link):
    threshold = 680_000 if half else 340_000
    assert _fits_link(Signal(3840, 2160, 60, pixel_clock_khz=threshold), link, only_420=half)
    assert not _fits_link(Signal(3840, 2160, 60, pixel_clock_khz=threshold + 1), link, only_420=half)


def test_frl_requires_both_scdc_and_a_compatible_character_rate():
    mode = Signal(3840, 2160, 120, pixel_clock_khz=1_188_000)
    assert _fits_link(mode, LinkLimits(hdmi=True, forum_mhz=600, frl=6, scdc=True))
    for rate in (0, 300, 595, 605):
        assert not _fits_link(mode, LinkLimits(hdmi=True, forum_mhz=rate, frl=6, scdc=True))
    assert not _fits_link(mode, LinkLimits(hdmi=True, forum_mhz=600, frl=6))


@pytest.mark.parametrize("scdb", [False, True])
@pytest.mark.parametrize(("code", "gbps"), [(7, 64), (8, 80), (9, 96)])
def test_hdmi22_both_selectors_use_the_same_rate_table_and_original_limits(scdb, code, gbps):
    source = _sink(scdb=scdb, frl=code, dsc=code)
    assert source.cta.hf_vsdb.is_scdb is scdb
    assert not source.cta.hf_vsdb.issues
    fields = format_hf_vsdb(source)
    assert fields["Max FRL (Gbit/s)"] == fields["DSC FRL (Gbit/s)"] == str(gbps)

    intermediate = mod.set_dsc_frl_rate(source, code - 1)
    reduced = mod.set_max_frl_rate(intermediate, code - 1)
    assert intermediate.raw == _sink(scdb=scdb, frl=code, dsc=code - 1).raw
    assert reduced.raw == _sink(scdb=scdb, frl=code - 1, dsc=code - 1).raw
    restored = mod.set_dsc_frl_rate(mod.set_max_frl_rate(reduced, code), code)
    assert restored.raw == source.raw
    assert restored.parse_warnings == source.parse_warnings
    for validate in (validate_export, validate_candidate):
        validate(source.raw, reduced.raw)
        with pytest.raises(ValueError, match="FRL rate exceeds the original"):
            validate(reduced.raw, intermediate.raw)
        with pytest.raises(ValueError, match=rf"DSC FRL rate exceeds.*requested code {code}, original code {code - 1}"):
            validate(intermediate.raw, source.raw)
        with pytest.raises(ValueError, match="DSC.*exceeds"):
            validate(source.raw, mod.set_max_frl_rate(source, code - 1).raw)


@pytest.mark.parametrize("code", range(10, 16))
def test_reserved_frl_codes_remain_inspectable_but_cannot_authorize_delivery(code):
    valid = _sink(frl=9, dsc=9)
    for setter in (mod.set_max_frl_rate, mod.set_dsc_frl_rate):
        with pytest.raises(ValueError, match="0-9"):
            setter(valid, code)
    for invalid, issue in (
        (_sink(frl=code, dsc=9), f"Reserved FRL selector {code}"),
        (_sink(scdb=True, frl=9, dsc=code), f"Reserved DSC FRL selector {code}"),
    ):
        assert any(issue in msg for msg in invalid.cta.hf_vsdb.issues)
        assert "reserved" in format_hf_vsdb(invalid).values()
        for validate in (validate_export, validate_candidate):
            with pytest.raises(ValueError, match=issue):
                validate(invalid.raw, invalid.raw)


@pytest.mark.parametrize("code", range(8, 16))
def test_unsupported_dsc_slice_codes_are_distinct_from_reserved_frl_rates(code):
    sink = _sink(frl=9, dsc=8, scdb=bool(code % 2))
    video, hdmi, forum = cta_records(sink.cta.raw)
    data = bytearray(forum.payload)
    data[11] = 8 << 4 | code
    raw = sink.raw[:128] + cta(video.wire, hdmi.wire, encode_cta(forum.tag, data))
    invalid = parse_edid(raw)
    issue = f"Unsupported DSC slice selector {code} (valid: 0–7, up to 16 slices at 400 MHz)"
    assert invalid.cta.hf_vsdb.issues == [issue]
    fields = format_hf_vsdb(invalid)
    assert fields["DSC Max Slices"] == fields["DSC Clock Per Slice (MHz)"] == "unsupported"
    assert fields["DSC FRL (Gbit/s)"] == "80"
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    for validate, report_fn in (
        (validate_export, validate_export_report),
        (validate_candidate, validate_candidate_report),
    ):
        rep = report_fn(invalid.raw, invalid.raw)
        assert rep.ok and any(i.code == "existing_hf_selector" for i in rep.warnings)
        with pytest.raises(ValueError, match=f"Unsupported DSC slice selector {code}"):
            validate(sink.raw, invalid.raw)


@pytest.mark.parametrize(("code", "full", "half"), [
    (7, 2_370_370, 4_740_740), (8, 2_962_962, 5_925_925), (9, 3_555_555, 7_111_111),
])
def test_hdmi22_uncompressed_ceiling_in_whole_khz(code, full, half):
    for subsampled, limit in ((False, full), (True, half)):
        mode = Signal(7680, 4320, 60, pixel_clock_khz=limit)
        link = LinkLimits(hdmi=True, forum_mhz=600, scdc=True, frl=code)
        assert _fits_link(mode, link, only_420=subsampled)
        assert not _fits_link(mode, link, frozenset(), only_420=subsampled)
        assert not _fits_link(Signal(7680, 4320, 60, pixel_clock_khz=limit + 1), link, only_420=subsampled)
        for rate, scdc in ((595, True), (600, False)):
            invalid = LinkLimits(hdmi=True, forum_mhz=rate, scdc=scdc, frl=code)
            assert not _fits_link(mode, invalid, only_420=subsampled)


def _frl_profile(vic, *extensions, frl=4):
    # EDID 1.4 upper horizontal offset. Both 4K120 timings fit the 300 kHz, 1200 MHz range.
    span = bytearray(limits(h_high=45, mhz=1200))
    span[4] = 8
    return edid(_sink(frl=frl, vic=vic).cta.raw, *extensions, span=bytes(span), continuous=True)


def test_unlisted_frl_timing_needs_line_capacity_and_the_original_sampling():
    link = LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=600, frl=4, scdc=True)
    # This exact custom porch is outside the CTA table. Its transport is
    # possible with blanking compression only if this format already exists.
    custom = Signal(3840, 2160, 120, pixel_clock_khz=1_188_000, h_total=4400, v_total=2250,
                    sync=(175, 88, 8, 10, 1, 1))
    assert _fits_link(custom, link, frozenset({(custom, False)}))
    assert not _fits_link(custom, link, frozenset({(custom, True)}))
    assert not _fits_link(custom, link, frozenset())
    # A clock below the simple 16/18 capacity bound still needs room for
    # the reference audio load. At this rate a single line needs 96 tri-bytes.
    for blanking in (95, 96):
        mode = Signal(3840, 2160, 120, pixel_clock_khz=1_000_000, h_total=3840 + blanking, v_total=2200)
        assert _fits_link(mode, link) is (blanking == 96)


@pytest.mark.parametrize("frl", [3, 6, 7, 8, 9])
def test_frl_reference_audio_can_need_another_packet_one_khz_below_the_boundary(frl):
    # 3840 x 2160 with 96 blanking characters can carry exactly one packet.
    # At 48 kHz and four packets per sample the one-packet threshold is
    # 3936 * 48000 * 4 * 1001 / 1005000 = 752704.191... kHz.
    def timing(clock):
        encoded = (clock - 1).to_bytes(3, "little").hex()
        record = f"22 02 14 {encoded} 04 ff0e 5f00 1f80 1f00 6f08 5900 0780 0900"
        proposed = parse_edid(_frl_profile(16, displayid(record), frl=frl))
        return mod.set_block_map(proposed, True).raw

    def _with_4pkt_audio(raw: bytes) -> bytes:
        out = bytearray(raw)
        for i in range(1, len(raw) // 128):
            start = i * 128
            if out[start] == 0x02:
                blk = bytes(out[start:start + 128])
                records = (*(r.wire for r in cta_records(blk)), encode_cta(1, b"\x78\x04\x58"))
                out[start:start + 128] = pack_cta(blk, records, flags=blk[3] | 0x40)
        return bytes(out)

    source = _frl_profile(16, frl=frl)
    one, two = timing(752_705), timing(752_704)
    validate_draft(two, edited_from=source)
    audio_source = _with_4pkt_audio(source)
    audio_one = _with_4pkt_audio(one)
    audio_two = _with_4pkt_audio(two)
    for validate in (validate_export, validate_candidate):
        # D3.1: audio-less sink has 64 tri-byte reserve, so 96 px blanking fits 752,704 kHz.
        validate(source, one)
        validate(source, two)
        # Audio-capable sink needs the extra packet above 752,704 kHz.
        validate(audio_source, audio_one)
        with pytest.raises(ValueError, match="uncompressed HDMI link budget"):
            validate(audio_source, audio_two)


@pytest.mark.parametrize("frl", [8, 9])
def test_nominal_ceiling_cannot_authorize_a_new_unmodeled_signal(frl):
    span = bytearray(limits(h_high=45, mhz=2400))
    span[4] = 8

    def profile(vic):
        return edid(_sink(frl=frl, vic=vic).cta.raw, span=bytes(span), continuous=True)

    source, proposal = profile(16), profile(199)
    validate_draft(proposal, edited_from=source)
    inherited = mod.set_vrr_range(parse_edid(proposal), 40, 100)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="uncompressed HDMI link budget.*48 Gbit/s"):
            validate(source, proposal)
        validate(inherited.raw, mod.set_base_features(inherited, gamma=2.3).raw)


def test_following_an_unmodeled_high_rate_can_widen_vrr_but_cannot_prove_a_higher_limit():
    # This 120 Hz timing is outside FRL6. Its actual receiver might support
    # the higher rate, so following the mode is unsafe under a 100 Hz cap.
    doc = parse_edid(edid(_sink(frl=8, vic=201, half=True).cta.raw))
    source = mod.set_vrr_range(doc, 40, 100)
    following = mod.set_vrr_range(source, 40, 0)
    with pytest.raises(ValueError, match="fastest eligible"):
        mod.set_vrr_goal(source, 48, 60)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, mod.set_base_features(source, gamma=2.3).raw)
        with pytest.raises(ValueError, match="HDMI VRR exceeds the original display range"):
            validate(source.raw, following.raw)
        with pytest.raises(ValueError, match="120 Hz.*60 Hz"):
            validate(mod.set_vrr_range(doc, 40, 144).raw, mod.set_vrr_range(doc, 40, 120).raw)


def test_reducing_only_the_dsc_selector_can_preserve_a_verified_lower_rate():
    source = _sink(frl=8, vic=199, dsc=8)
    for rate in (6, 7):
        changed = mod.set_dsc_frl_rate(source, rate)
        for validate in (validate_export, validate_candidate):
            validate(source.raw, changed.raw)


def test_higher_dsc_maximum_does_not_bypass_all_bpp_metering():
    mode = Signal(10240, 4320, 140, pixel_clock_khz=7_000_000, h_total=11000, v_total=4500)
    for code in (6, 7, 8, 9):
        link = LinkLimits(hdmi=True, forum_mhz=600, scdc=True, frl=9, dsc_frl=code,
                          dsc_flags=0x88, dsc_ycbcr=True, dsc_slices=12, dsc_mhz=400, dsc_kib=16)
        assert not _can_retain_dsc(mode, link, only_420=False)


def test_frl_blanking_must_fit_its_own_period_after_the_line_fits():
    # Lowering the TMDS ceiling exposes a retained 768 x 1024 timing to FRL1.
    # Both lines use 1315 of 1535 available characters and borrow at most 385.
    # The blanking half gets 768.00128 and 767.99971 continuous characters.
    def profile(clock, tmds):
        encoded = (clock - 1).to_bytes(3, "little").hex()
        record = f"22 02 14 {encoded} 08 ff02 ff02 7f80 5f00 ff03 2900 0280 0500"
        doc = parse_edid(edid(_sink(frl=1, rate=tmds).cta.raw, displayid(record)))
        return mod.set_block_map(doc, True).raw

    for validate in (validate_export, validate_candidate):
        validate(profile(486_741, 600), profile(486_741, 400))
        with pytest.raises(ValueError, match="edited HDMI link budget"):
            validate(profile(486_742, 600), profile(486_742, 400))


def test_frl_model_rejects_inconsistent_audio_before_choosing_a_transport():
    mode = Signal(3840, 2160, 120, pixel_clock_khz=1_188_000, h_total=4400, v_total=2250)
    assert _frl.uncompressed_fits(mode, 4)
    assert _frl.dsc_fits(mode, 2, 4, 960, 192)
    assert _frl.primary(mode, 4, 4, 960, 128) == (2, 192)
    for hz, packets in ((0, 1), (-1, 1), (48_000, -1)):
        audio = dict(audio_hz=hz, packets_per_sample=packets)
        assert not _frl.uncompressed_fits(mode, 4, **audio)
        assert not _frl.dsc_fits(mode, 2, 4, 960, 192, **audio)
        assert _frl.primary(mode, 4, 4, 960, 128, **audio) is None


def test_frl_model_requires_a_complete_line_and_known_rate_and_depth():
    # Selectors above six have a separate nominal bound, not a metered result.
    mode = Signal(3840, 2160, 120, pixel_clock_khz=1_188_000, h_total=4400, v_total=2250)
    partial = Signal(3840, 2160, 120, pixel_clock_khz=1_188_000)
    assert not _frl.uncompressed_fits(partial, 4)
    assert not _frl.uncompressed_fits(mode, 4, bpc=6)
    assert not _frl.dsc_fits(mode, 2, 4, 960, 0)
    assert _frl.primary(mode, 4, 4, 960, 120) is None
    for selector in (0, 7):
        assert not _frl.uncompressed_fits(mode, selector)
        assert not _frl.dsc_fits(mode, selector, 4, 960, 192)
        assert _frl.primary(mode, selector, 4, 960, 128) is None


def test_frl_diagnose_uncompressed_audio_blanking_and_cvt_rb():
    rb2_4k144 = Signal(3840, 2160, 144, pixel_clock_khz=1_306_206, h_total=3920, v_total=2314)
    audioless = _frl.diagnose_uncompressed_fit(rb2_4k144, 6, audio_hz=0, packets_per_sample=0)
    assert audioless.fits and audioless.reason == "ok"
    assert (audioless.blank_tribytes, audioless.required_blank_tribytes) == (80, 64)
    assert (audioless.audio_hz, audioless.audio_packets) == (0, 0)
    assert _frl.uncompressed_fits(rb2_4k144, 6, audio_hz=0, packets_per_sample=0)

    with_audio = _frl.diagnose_uncompressed_fit(rb2_4k144, 6, audio_hz=48_000, packets_per_sample=1)
    assert not with_audio.fits and with_audio.reason == "audio_blanking_shortfall"
    assert (with_audio.blank_tribytes, with_audio.required_blank_tribytes) == (80, 96)
    assert (with_audio.audio_hz, with_audio.audio_packets) == (48_000, 1)
    assert "80" in with_audio.detail and "96" in with_audio.detail
    assert "CVT-RB v1" in with_audio.remediation and "96" in with_audio.remediation

    half_rb2 = _frl.diagnose_uncompressed_fit(rb2_4k144, 6, only_420=True, audio_hz=0, packets_per_sample=0)
    assert not half_rb2.fits and half_rb2.reason == "audio_blanking_shortfall"
    assert (half_rb2.blank_tribytes, half_rb2.required_blank_tribytes) == (40, 64)
    assert "192 px" in half_rb2.remediation

    rb1_4k144 = Signal(3840, 2160, 144, pixel_clock_khz=1_332_750, h_total=4000, v_total=2314)
    rb1_fit = _frl.diagnose_uncompressed_fit(rb1_4k144, 6, audio_hz=48_000, packets_per_sample=1)
    assert rb1_fit.fits and rb1_fit.reason == "ok"
    assert (rb1_fit.blank_tribytes, rb1_fit.required_blank_tribytes) == (160, 96)
    assert _frl.uncompressed_fits(rb1_4k144, 6)

    rb1_half = _frl.diagnose_uncompressed_fit(rb1_4k144, 6, only_420=True, audio_hz=48_000, packets_per_sample=1)
    assert not rb1_half.fits and rb1_half.reason == "audio_blanking_shortfall"
    assert (rb1_half.blank_tribytes, rb1_half.required_blank_tribytes) == (80, 96)


def test_frl_diagnose_uncompressed_capacity_metering_and_limits():
    edge = Signal(3840, 2160, 1_166_000_000 / (3936 * 2250), pixel_clock_khz=1_166_000, h_total=3936, v_total=2250)
    capacity = _frl.diagnose_uncompressed_fit(edge, 4)
    assert not capacity.fits and capacity.reason == "line_capacity_exceeded"
    assert (capacity.used_tribytes, capacity.available_tribytes) == (5839, 5838)
    assert "4:2:0-only" in capacity.remediation

    low_clock = Signal(1920, 1080, 500_000_000 / (2020 * 1125), pixel_clock_khz=500_000, h_total=2020, v_total=1125)
    low_capacity = _frl.diagnose_uncompressed_fit(low_clock, 1)
    assert not low_capacity.fits and low_capacity.reason == "line_capacity_exceeded"
    assert "4:2:0-only" not in low_capacity.remediation

    meter = Signal(3840, 2160, 1_273_317_000 / (4400 * 2250), pixel_clock_khz=1_273_317, h_total=4400, v_total=2250)
    overflow = _frl.diagnose_uncompressed_fit(meter, 4)
    assert not overflow.fits and overflow.reason == "metering_overflow"
    assert overflow.borrow_tribytes == 401
    assert (overflow.used_tribytes, overflow.available_tribytes) == (5897, 5976)

    blank_over = Signal(768, 1024, 486_742_000 / (1536 * 1066), pixel_clock_khz=486_742, h_total=1536, v_total=1066)
    blank_res = _frl.diagnose_uncompressed_fit(blank_over, 1)
    assert not blank_res.fits and blank_res.reason == "metering_overflow"
    assert blank_res.borrow_tribytes == 1 and "blanking" in blank_res.detail

    high_rate = _frl.diagnose_uncompressed_fit(meter, 7)
    assert not high_rate.fits and high_rate.reason == "unsupported_rate"
    assert "48 Gbit/s" in high_rate.detail
    assert _frl.diagnose_uncompressed_fit(meter, 0).reason == "unsupported_rate"
    assert _frl.diagnose_uncompressed_fit(meter, 4, bpc=6).reason == "invalid_geometry"
    assert _frl.diagnose_uncompressed_fit(Signal(3840, 2160, 120, pixel_clock_khz=1_188_000), 4).reason == (
        "invalid_geometry"
    )
    assert _frl.diagnose_uncompressed_fit(meter, 4, audio_hz=0, packets_per_sample=1).reason == "invalid_geometry"


def test_audio_stream_for_edid_variants():
    base = _sink(frl=6).raw[:128]
    assert _frl.audio_stream_for_edid(parse_edid(edid())) == (0, 0)
    assert _frl.audio_stream_for_edid(_sink(frl=6)) == (0, 0)

    def with_cta(*records: bytes, flags: int = 0x40) -> EdidData:
        wire = b"".join(records)
        block = checksum_block(bytes([2, 3, 4 + len(wire), flags]) + wire + bytes(124 - len(wire)))
        return parse_edid(base + block)

    assert _frl.audio_stream_for_edid(with_cta(flags=0x40)) == (48_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(1, bytes([0x09, 0x02, 0x07])))) == (48_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(1, bytes([0x0F, 0x04, 0x07])))) == (48_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(1, bytes([0x0F, 0x44, 0x07])))) == (192_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(1, bytes([0xFF, 0x84, 0x6F])))) == (48_000, 4)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(1, bytes([0x67, 0x04, 0x01])))) == (192_000, 1)
    mixed_hz, mixed_pkt = _frl.audio_stream_for_edid(
        with_cta(encode_cta(1, bytes([0x09, 0x44, 0x07, 0xFF, 0x84, 0x6F])))
    )
    assert mixed_hz * mixed_pkt == 192_000
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(4, bytes([0x01, 0x00, 0x00])))) == (48_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(7, bytes([19, 0x00, 0x01, 0x00, 0x00])))) == (48_000, 1)
    assert _frl.audio_stream_for_edid(with_cta(encode_cta(7, b"\x11\x46\xd0\x00\x01\x00"))) == (48_000, 1)
    hdmi_3d_audio = encode_cta(7, bytes([18, 0x00, 0x01, 0x01, 0x1F, 0x04, 0x07, 0x01, 0x00, 0x00, 0x30]))
    assert _frl.audio_stream_for_edid(with_cta(hdmi_3d_audio)) == (48_000, 4)

    nested_silent = parse_edid(edid(displayid("81 00 02 41 10")))
    nested_192k = parse_edid(edid(displayid("81 00 04 23 0f 44 07")))
    nested_32ch = parse_edid(edid(displayid("81 00 04 23 ff 84 6f")))
    assert _frl.audio_stream_for_edid(nested_silent) == (0, 0)
    assert _frl.audio_stream_for_edid(nested_192k) == (192_000, 1)
    assert _frl.audio_stream_for_edid(nested_32ch) == (48_000, 4)


def test_frl_diagnose_dsc_fit_reasons():
    ark = Signal(3840, 2160, 1_697_380_000 / (4400 * 2338), pixel_clock_khz=1_697_380, h_total=4400, v_total=2338)
    shortfall = _frl.diagnose_dsc_fit(ark, 2, 8, 480, 163, audio_hz=192_000, packets_per_sample=1)
    assert not shortfall.fits and shortfall.reason == "audio_blanking_shortfall"
    assert (shortfall.blank_tribytes, shortfall.required_blank_tribytes) == (72, 96)
    assert (shortfall.audio_hz, shortfall.audio_packets) == (192_000, 1)

    ok = _frl.diagnose_dsc_fit(ark, 3, 8, 480, 192, audio_hz=192_000, packets_per_sample=1)
    assert ok.fits and ok.reason == "ok"
    assert (ok.blank_tribytes, ok.required_blank_tribytes) == (280, 96)

    fast = Signal(7680, 4320, 100, pixel_clock_khz=4_752_000, h_total=10560, v_total=4500)
    capacity = _frl.diagnose_dsc_fit(fast, 3, 8, 960, 96)
    assert not capacity.fits and capacity.reason == "line_capacity_exceeded"
    assert (capacity.used_tribytes, capacity.available_tribytes) == (2976, 2882)

    meter = _frl.diagnose_dsc_fit(fast, 5, 8, 960, 135)
    assert not meter.fits and meter.reason == "metering_overflow"
    assert meter.borrow_tribytes == 401

    for count, width in ((0, 960), (4, 0), (4, 959), (4, 1280)):
        assert _frl.diagnose_dsc_fit(ark, 3, count, width, 192).reason == "slice_geometry_invalid"
    assert _frl.diagnose_dsc_fit(ark, 7, 8, 480, 192).reason == "unsupported_rate"
    assert _frl.diagnose_dsc_fit(ark, 0, 8, 480, 192).reason == "unsupported_rate"
    assert _frl.diagnose_dsc_fit(ark, 3, 8, 480, 0).reason == "invalid_geometry"
    assert _frl.diagnose_dsc_fit(Signal(3840, 2160, 120, pixel_clock_khz=1_188_000), 3, 8, 480, 192).reason == (
        "invalid_geometry"
    )
    assert _frl.diagnose_dsc_fit(ark, 3, 8, 480, 192, audio_hz=0, packets_per_sample=1).reason == "invalid_geometry"


def test_alignment_cost_is_reserved_after_repeat_compression():
    link = LinkLimits(hdmi=True, tmds_mhz=340, forum_mhz=600, frl=4, scdc=True)
    for clock, fits in ((1_165_000, True), (1_166_000, False)):
        mode = Signal(3840, 2160, clock * 1000 / (3936 * 2250),
                      pixel_clock_khz=clock, h_total=3936, v_total=2250)
        assert _fits_link(mode, link, frozenset({(mode, False)})) is fits


@pytest.mark.parametrize("dsc", [6, 7])
@pytest.mark.parametrize("porch", ["1d81", "1f81"])
def test_higher_dsc_ceiling_keeps_a_supported_lower_rate(dsc, porch):
    # 10240×4320 at 60 Hz. The first porch is custom, the second matches VIC 215.
    record = f"22 02 14 8f512d 06 ff27 f702 {porch} af00 df10 b300 0f80 1300"
    doc = parse_edid(edid(_sink(frl=8, dsc=dsc).cta.raw, displayid(record)))
    source = mod.set_block_map(doc, True)
    smaller = mod.set_max_frl_rate(source, 7)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, smaller.raw)


def test_table_frl_rate_requires_original_support_for_this_timing():
    # VICs 219 and 118 share a clock, refresh rate and total counts. Their active widths and porches differ.
    source, proposed = _frl_profile(219), _frl_profile(118)
    validate_draft(proposed)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="uncompressed HDMI link budget"):
            validate(source, proposed)
        validate(_frl_profile(219, frl=5), _frl_profile(118, frl=5))


def test_table_frl_rate_keeps_the_fractional_partner_but_not_a_custom_porch():
    # Type VII at 1,186,813 kHz. Only the listed VIC 118 partner uses the 176-pixel front porch.
    def with_porch(porch):
        record = "22 02 14 fc1b12 04 ff0e 2f02 " + porch + " 5700 6f08 5900 0780 0900"
        proposed = parse_edid(_frl_profile(118, displayid(record)))
        return mod.set_block_map(proposed, True).raw

    source = _frl_profile(118)
    for validate in (validate_export, validate_candidate):
        validate(source, with_porch("af80"))
        with pytest.raises(ValueError, match="uncompressed HDMI link budget"):
            validate(source, with_porch("ae80"))


def test_table_frl_rate_requires_the_original_sampling_for_a_retained_timing():
    full = _sink(vic=199, frl=6)
    video, hdmi, forum = cta_records(full.cta.raw)
    optional = full.raw[:128] + cta(video.wire, encode_cta(7, b"\x0f"), hdmi.wire, forum.wire)
    half = _sink(vic=199, frl=4, half=True)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(full.raw, half.raw)
        validate(optional, half.raw)


def test_frame_packing_does_not_borrow_the_2d_frl_rate():
    # VIC 97 with frame packing doubles the 594 MHz clock. VIC 118 at 1188 MHz is a separate 2D format.
    def packed(frl):
        video = encode_cta(2, bytes([97, 118]))
        hdmi = encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44 20 80 01 00"))
        _, _, forum = cta_records(_sink(frl=frl).cta.raw)
        return edid(cta(video, hdmi, forum.wire))

    for validate in (validate_export, validate_candidate):
        validate(packed(6), packed(5))
        with pytest.raises(ValueError, match="frame packing"):
            validate(packed(5), packed(4))


@pytest.mark.parametrize(("vic", "half", "minimum"), [
    (118, False, 4), (219, False, 4), (199, True, 4), (212, False, 5), (215, True, 5),
])
def test_retained_8bpc_cta_timing_fits_its_minimum_frl_selector(vic, half, minimum):
    # Table 7-32 already accounts for blanking. Charging every pixel at
    # the active rate would reject these 1188 or 1485 MHz transport rates.
    source = _sink(frl=6, vic=vic, half=half)
    supported = mod.set_max_frl_rate(source, minimum)
    short = mod.set_max_frl_rate(source, minimum - 1)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, supported.raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(supported.raw, short.raw)


@pytest.mark.parametrize(("vic", "scdb"), [(200, False), (208, True)])
@pytest.mark.parametrize(("all_bpp", "kib", "fits"), [(False, 6, False), (False, 7, True), (True, 6, True)])
def test_8k100_native_420_requires_frl4_even_when_the_chunks_fit(vic, scdb, all_bpp, kib, fits):
    # The native 4:2:0 primary at FRL4 needs 8 × 840 = 6720 bytes at 7 bpp.
    # With All_bpp, 8 × 720 = 5760 bytes at 6 bpp suffice. FRL3 cannot carry either.
    for dsc in (3, 4):
        sink = _sink(scdb=scdb, frl=6, vic=vic, half=True, dsc=dsc)
        if all_bpp:
            sink = mod.set_hdmi_forum_features(sink, dsc_all_bpp=True)
        source = mod.set_dsc_max_chunk_bytes(mod.set_dsc_max_slices(sink, 4), kib)
        assert source.cta.hf_vsdb.raw_payload[-3:] == bytes([0xC8 if all_bpp else 0xC0, dsc << 4 | 4, kib - 1])
        reduced = mod.set_max_frl_rate(source, 4)
        validate_draft(reduced.raw, edited_from=source.raw)
        for validate in (validate_export, validate_candidate):
            validate(source.raw, mod.set_base_features(source, gamma=2.3).raw)
            if dsc == 4 and fits:
                validate(source.raw, reduced.raw)
            else:
                with pytest.raises(ValueError, match="HDMI link budget"):
                    validate(source.raw, reduced.raw)


@pytest.mark.parametrize(("all_bpp", "dsc", "kib", "fits"), [
    (False, 2, 10, False), (False, 3, 9, False), (False, 3, 10, True),
    (True, 2, 7, False), (True, 2, 8, True),
])
def test_native_420_vic_214_distinguishes_primary_and_flexible_limits(all_bpp, dsc, kib, fits):
    # The FRL3 primary at 125/16 bpp needs 8 × 1250 = 10000 bytes.
    # The FRL2 floor at 6 bpp needs 8 × 960 = 7680 bytes.
    source = _sink(frl=4, vic=214, half=True, dsc=dsc)
    if all_bpp:
        source = mod.set_hdmi_forum_features(source, dsc_all_bpp=True)
    source = mod.set_dsc_max_chunk_bytes(source, kib)
    assert source.cta.hf_vsdb.raw_payload[-3:] == bytes([0xC8 if all_bpp else 0xC0, dsc << 4 | 5, kib - 1])
    reduced = mod.set_max_frl_rate(source, 3)
    for validate in (validate_export, validate_candidate):
        if fits:
            validate(source.raw, reduced.raw)
        else:
            with pytest.raises(ValueError, match="HDMI link budget"):
                validate(source.raw, reduced.raw)


def test_native_420_primary_shortfall_cannot_support_a_revised_vrr_maximum():
    sink = _sink(frl=4, vic=200, half=True, dsc=4)
    source = mod.set_vrr_range(mod.set_dsc_max_chunk_bytes(sink, 6), 40, 120)
    revised = mod.set_vrr_range(source, 48, 100)
    validate_draft(revised.raw, edited_from=source.raw)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, mod.set_base_features(source, gamma=2.3).raw)
        with pytest.raises(ValueError, match="100 Hz.*60 Hz"):
            validate(source.raw, revised.raw)


@pytest.mark.parametrize(("frl", "vic", "half"), [(7, 199, False), (8, 199, False), (9, 215, False), (8, 216, True)])
def test_reducing_frl_cannot_leave_an_unverified_mode_above_the_new_budget(frl, vic, half):
    source = _sink(frl=frl, vic=vic, half=half)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, mod.set_hdmi_tmds_clock(source, 300).raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(source.raw, mod.set_max_frl_rate(source, frl - 1).raw)


@pytest.mark.parametrize(("vics", "first"), [([199, 215], "7680×4320p"), ([215, 199], "10240×4320p")])
def test_reduced_link_reports_the_first_over_budget_timing_in_wire_order(vics, first):
    sink = _sink(frl=9)
    _, hdmi, forum = cta_records(sink.cta.raw)
    source = parse_edid(sink.raw[:128] + cta(encode_cta(2, bytes(vics)), hdmi.wire, forum.wire))
    reduced = mod.set_max_frl_rate(source, 7)
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=f"Existing timing {first} .*HDMI link budget"):
            validate(source.raw, reduced.raw)


@pytest.mark.parametrize(("vic", "half"), [(199, False), (216, True)])
def test_already_compressed_timing_keeps_its_declared_path(vic, half):
    source = _sink(frl=7, vic=vic, half=half, dsc=6)
    reduced = mod.set_max_frl_rate(source, 6)
    changed = mod.set_hdmi_forum_features(reduced, dsc_native_420=False)
    for validate in (validate_export, validate_candidate):
        validate(source.raw, reduced.raw)
        if half:
            with pytest.raises(ValueError, match="HDMI link budget"):
                validate(source.raw, changed.raw)
        else:
            validate(source.raw, changed.raw)


@pytest.mark.parametrize(("vic", "half"), [(199, False), (216, True)])
def test_retained_dsc_path_cannot_lose_compressed_bpp_choices(vic, half):
    fixed = mod.set_dsc_max_chunk_bytes(_sink(frl=7, vic=vic, half=half, dsc=6), 8)
    original = mod.set_hdmi_forum_features(fixed, dsc_all_bpp=True)
    for validate in (validate_export, validate_candidate):
        for candidate in (fixed, mod.set_max_frl_rate(fixed, 6)):
            with pytest.raises(ValueError, match="HDMI link budget"):
                validate(original.raw, candidate.raw)


def test_native_420_budget_counts_even_samples_in_each_slice():
    link = LinkLimits(hdmi=True, forum_mhz=600, scdc=True, frl=6, dsc_frl=6,
                      dsc_flags=0xC0, dsc_slices=2, dsc_mhz=340, dsc_kib=2)
    # Two 1,364-pixel slices fit. Two 1,365-pixel slices must each round
    # to 1,366 samples, which requires 1,025 bytes per slice at 6 bpp.
    for width, expected in ((2728, True), (2730, False)):
        mode = Signal(width, 1440, 60, h_total=3000, v_total=1500, pixel_clock_khz=270_000)
        assert _can_retain_dsc(mode, link, only_420=True) is expected


@pytest.mark.parametrize(("vic", "half", "rate"), [(199, False, 2), (215, False, 3), (216, True, 3)])
def test_reduced_link_requires_sufficient_dsc_capacity_for_the_retained_mode(vic, half, rate):
    sink = _sink(frl=7, vic=vic, half=half, dsc=6)
    for source in (
        # VICs 199 and 215 fit a frame-average calculation at these
        # rates but cannot send one compressed line within its period.
        mod.set_dsc_frl_rate(sink, rate),
        mod.set_dsc_max_slices(sink, 4 if half else 1),
        mod.set_dsc_max_chunk_bytes(sink, 6),
        mod.set_dsc_max_chunk_bytes(sink, 0),
    ):
        for validate in (validate_export, validate_candidate):
            validate(source.raw, mod.set_base_features(source, gamma=2.3).raw)
            with pytest.raises(ValueError, match="HDMI link budget"):
                validate(source.raw, mod.set_max_frl_rate(source, 6).raw)


@pytest.mark.parametrize("scdb", [False, True])
def test_orphan_forum_cannot_authorize_new_high_modes_or_bypass_budget_reductions(scdb):
    def orphan(vic, rate=600, frl=0):
        sink = _sink(scdb=scdb, vic=vic, rate=rate, frl=frl)
        video, _, forum = cta_records(sink.cta.raw)
        return parse_edid(sink.raw[:128] + cta(video.wire, forum.wire))

    for validate in (validate_export, validate_candidate):
        for rate in (0, 345, 600):
            low, high = orphan(16, rate), orphan(97, rate)
            with pytest.raises(ValueError, match="HDMI link budget"):
                validate(low.raw, high.raw)
            validate(high.raw, mod.set_base_features(high, gamma=2.3).raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(orphan(97).raw, orphan(97, 345).raw)
        with pytest.raises(ValueError, match="HDMI link budget"):
            validate(orphan(199, frl=8).raw, orphan(199, frl=7).raw)
        # Even if the original already had the Forum block out of order,
        # stripping its HDMI identity cannot retain a high-rate mode.
        sink = _sink(scdb=scdb, vic=97, frl=7)
        video, hdmi, forum = cta_records(sink.cta.raw)
        misplaced = sink.raw[:128] + cta(hdmi.wire, video.wire, forum.wire)
        with pytest.raises(ValueError, match="requires HDMI capability information"):
            validate(misplaced, orphan(97, frl=7).raw)


def test_no_hdmi_or_forum_records_do_not_impose_an_hdmi_budget():
    base = _sink().raw[:128]
    source = base + cta(encode_cta(2, bytes([16])))
    candidate = base + cta(encode_cta(2, bytes([97])))
    validate_export(source, candidate)
    validate_candidate(source, candidate)
