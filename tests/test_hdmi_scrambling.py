"""A Forum rate alone cannot authorize a new scrambled HDMI signal."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard.editor import review_document
from edid_wizard.format import format_hf_vsdb
from edid_wizard.interchange import copy_indexed_extensions
from edid_wizard.layout import checksum_block, cta_records, encode_cta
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
    assert deep.raw != original.raw and mod.limit_color_depth(deep, 8).raw == original.raw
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
    assert mod.set_dsc_frl_rate(mod.set_max_frl_rate(reduced, code), code).raw == source.raw
    for validate in (validate_export, validate_candidate):
        validate(source.raw, reduced.raw)
        with pytest.raises(ValueError, match="FRL rate exceeds the original"):
            validate(reduced.raw, intermediate.raw)
        with pytest.raises(ValueError, match="DSC FRL rate exceeds the original"):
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
        assert issue in invalid.cta.hf_vsdb.issues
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
    issue = f"Unsupported DSC slice selector {code}"
    assert invalid.cta.hf_vsdb.issues == [issue]
    fields = format_hf_vsdb(invalid)
    assert fields["DSC Max Slices"] == fields["DSC Clock Per Slice (MHz)"] == "unsupported"
    assert fields["DSC FRL (Gbit/s)"] == "80"
    for validate in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=issue):
            validate(invalid.raw, invalid.raw)


@pytest.mark.parametrize(("code", "full", "half"), [
    (7, 2_370_370, 4_740_740), (8, 2_962_962, 5_925_925), (9, 3_555_555, 7_111_111),
])
def test_hdmi22_uncompressed_ceiling_in_whole_khz(code, full, half):
    for subsampled, limit in ((False, full), (True, half)):
        mode = Signal(7680, 4320, 60, pixel_clock_khz=limit)
        link = LinkLimits(hdmi=True, forum_mhz=600, scdc=True, frl=code)
        assert _fits_link(mode, link, only_420=subsampled)
        assert not _fits_link(Signal(7680, 4320, 60, pixel_clock_khz=limit + 1), link, only_420=subsampled)
        for rate, scdc in ((595, True), (600, False)):
            invalid = LinkLimits(hdmi=True, forum_mhz=rate, scdc=scdc, frl=code)
            assert not _fits_link(mode, invalid, only_420=subsampled)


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
