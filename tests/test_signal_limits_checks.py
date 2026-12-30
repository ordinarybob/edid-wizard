"""Independent offline EDID wire vectors for signal limits, projections and editor goals."""

import pytest

from edid_wizard.diagnostics import drm_mode_aliases, drm_mode_signal, observations
from edid_wizard.modifier import (
    add_video_mode,
    cap_refresh,
    limit_color_depth,
    set_hdmi_deep_color,
    set_hdmi_forum_features,
    set_vrr_goal,
    set_vrr_range,
)
from edid_wizard.parser import parse_edid
from edid_wizard.signals import inventory
from edid_wizard.validation import (
    _fits_link,
    displayid_adaptive_ranges,
    displayid_rb3_rates,
    drm_inferred_modes,
    hdmi_vrr_signals,
    link_limits,
    validate_candidate,
    validate_draft,
    validate_export,
)

DUMMY = bytes.fromhex("00 00 00 10") + bytes(14)
FULL_HD = bytes.fromhex("02 3a 80 18 71 38 2d 40 58 2c 45 00 08 22 21 00 00 1e")
VGA = bytes.fromhex("d6 09 80 a0 20 e0 2d 10 10 60 a2 00 00 00 00 00 00 18")
HDMI = "67 03 0c 00 10 00 00 21"  # 33 units of 5 MHz.


def block(data):
    assert len(data) <= 127
    return data.ljust(127, b"\0") + bytes([-sum(data) & 255])


def clock(khz, timing=FULL_HD):
    assert khz % 10 == 0
    return (khz // 10).to_bytes(2, "little") + timing[2:]


def limits(low=24, high=144, h_low=15, h_high=170, mhz=300, support=1):
    data = bytes.fromhex("11 00 f0 c0 38 00 3c") if support == 4 else b"\n" + b" " * 6
    return bytes([0, 0, 0, 0xFD, 0, low, high, h_low, h_high, mhz // 10, support]) + data


def edid(*extensions, timings=(FULL_HD,), span=None, revision=4, continuous=False, interface=128):
    descriptors = timings if span is None else (*timings, span)
    assert all(len(row) == 18 for row in descriptors) and len(descriptors) <= 4
    base = bytearray(127)
    base[:10] = bytes.fromhex("00 ff ff ff ff ff ff 00 04 43")
    base[16:25] = bytes([1, 34, 1, revision, interface, 53, 30, 120, 2 | continuous])
    base[38:54] = b"\x01\x01" * 8
    base[54:126] = b"".join(descriptors) + DUMMY * (4 - len(descriptors))
    base[126] = len(extensions)
    return block(bytes(base)) + b"".join(extensions)


def cta(data="", flags=0):
    rows = bytes.fromhex(data)
    return block(bytes([2, 3, 4 + len(rows), flags]) + rows)


def displayid(rows="", version=0x20, product=2, following=0):
    data = bytes.fromhex(rows).ljust(121, b"\0")
    section = bytes([version, len(data), product, following]) + data
    return block(b"\x70" + section + bytes([-sum(section) & 255]))


def reject_both(source, candidate, reason):
    for check in (validate_export, validate_candidate):
        with pytest.raises(ValueError, match=reason):
            check(source, candidate)


@pytest.mark.parametrize(("span", "edge", "step", "reason"), [
    (limits(high=60), 148500, 10, "outside vertical range"),
    (limits(low=60), 148500, -10, "outside vertical range"),
    (limits(h_high=68), 149600, 10, "outside horizontal range"),
    (limits(h_low=67), 147400, -10, "outside horizontal range"),
    (limits(mhz=150), 150000, 10, "150 MHz pixel clock"),
])
def test_frequency_limit_is_inclusive_to_one_dtd_clock_step(span, edge, step, reason):
    # 2200 pixels per line and 1125 lines per frame. Do not round Hz or kHz.
    def signal(khz):
        return edid(span=span, continuous=True, timings=(clock(khz),))

    source = signal(edge - step)
    validate_export(source, signal(edge))
    validate_candidate(source, signal(edge))
    if "pixel clock" in reason:
        reject_both(source, signal(edge + step), reason)
    else:
        # D3.2: 1 DTD clock tick (10 kHz) is within nominal ±0.5 Hz/kHz; >0.5 Hz/kHz still blocks.
        validate_candidate(source, signal(edge + step))
        reject_both(source, signal(edge + (1500 if step > 0 else -1500)), reason)


@pytest.mark.parametrize("nested", [False, True])
def test_vfdb_partner_binds_new_scan_floor_in_both_preference_orders(nested):
    # Keep other Linux modes above 60 Hz with an off-table DTD and 67 kHz minimum.
    record = "c3 41 08 82 e2 0d a6" if nested else "c3 01 08 82 e2 0d a6"
    extension = displayid("81 00 07 " + record) if nested else cta(record)

    def profile(low, high=144, *, include=True):
        return edid(extension if include else cta(), timings=(clock(148640),),
                    span=limits(low, high, h_low=67), continuous=True, interface=0x85)

    control = parse_edid(profile(24, include=False))
    assert set_vrr_goal(control, 60, 144).raw == profile(60, include=False)
    source = parse_edid(profile(24))
    with pytest.raises(ValueError, match="fixed timing at 59.94.*lower minimum"):
        set_vrr_goal(source, 60, 144)
    # D3.2: 59.940 Hz matches nominal min_v=60; raising to 61 Hz still rejects it.
    validate_candidate(source.raw, profile(60))
    reject_both(source.raw, profile(61), "59.940 Hz.*edited display range")
    reject_both(profile(61, include=False), profile(61), "59.940 Hz.*outside vertical range")
    narrowed = set_vrr_goal(source, 59, 144)
    assert narrowed.raw == profile(59)
    for check in (validate_export, validate_candidate):
        check(source.raw, narrowed.raw)
        check(profile(60), profile(60, 120))  # Preserve an unchanged inherited floor.


def test_legacy_vertical_limit_saturates_at_the_proven_rate():
    def signal(khz):
        return edid(revision=3, span=limits(high=255, support=0), timings=(clock(khz, VGA),))

    # 800 x 525 totals at 260 Hz cannot be written as an EDID 1.3 range maximum.
    original = signal(109200)
    validate_candidate(original, signal(108780))  # 259 Hz is already covered.
    # D3.2: 109,210 kHz (260.024 Hz) matches nominal 260 Hz; >0.5 Hz (109,420 kHz = 260.524 Hz) blocks.
    validate_candidate(original, signal(109210))
    reject_both(original, signal(109420), "vertical range 24–260")
    assert any("cannot encode a higher limit" in note for note in observations(parse_edid(original)))


def test_cvt_width_is_an_independent_limit():
    span = limits(high=80, support=4)  # 240 eight-pixel cells.
    original = edid(span=span, continuous=True, timings=(VGA,))
    validate_export(original, edid(span=span, continuous=True))
    wide = FULL_HD[:2] + b"\x88" + FULL_HD[3:]
    reject_both(original, edid(span=span, continuous=True, timings=(wide,)), "1920 pixel CVT active width")


def test_hdmi_clock_distinguishes_exact_limit_and_next_step():
    def document(khz):
        return edid(cta(HDMI), span=limits(), continuous=True, timings=(clock(khz),))

    source = document(148500)
    validate_candidate(source, document(165000))
    reject_both(source, document(165010), "HDMI link budget")
    reject_both(edid(), edid(cta("65 03 0c 00 10 00")), "no HDMI capability block")


@pytest.mark.parametrize(("edit", "options", "label"), [
    (set_hdmi_deep_color, {"dc_36bit": True}, "Deep Color"),
    (set_hdmi_forum_features, {"dc_420_30bit": True}, "4:2:0 Deep Color"),
    (set_hdmi_forum_features, {"dsc_all_bpp": True}, "DSC"),
])
def test_unchanged_hdmi_rates_do_not_authorize_new_format_flags(edit, options, label):
    # VIC 97 supports optional 4:2:0 and fits the 600 MHz link without DSC.
    source = parse_edid(edid(cta("41 61 e1 0f 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 30 00 00 00 80 35 04")))
    expanded = edit(source, **options)
    validate_draft(expanded.raw)
    reject_both(source.raw, expanded.raw, f"^{label} capability is absent from the original display")
    validate_export(expanded.raw, source.raw)
    validate_candidate(expanded.raw, source.raw)


@pytest.mark.parametrize(("vic", "target", "nested"), [
    (1, 60, False), (2, 60, False), (3, 60, True),
    (48, 120, False), (49, 120, True), (56, 240, False), (57, 240, True),
])
def test_hdmi_vrr_uses_both_clocks_of_a_listed_cta_vic(vic, target, nested):
    # The only base timing is 50 Hz. CTA lists the fractional version of
    # these formats, e.g. VIC 48 supplies both 54,000 and 54,054 kHz.
    video = f"41 {vic:02x}"
    link = HDMI + " 6a d8 5d c4 01 00 00 00 00 28 f0"
    blocks = (cta(link), displayid("81 00 02 " + video)) if nested else (cta(video + " " + link),)
    source = parse_edid(edid(*blocks, timings=(clock(123750),)))
    result = set_vrr_goal(source, 48, target)
    assert link_limits(result).vrr_max == (0 if target == 60 else target)
    assert set_vrr_goal(result, 48, target).raw == result.raw
    validate_export(source.raw, result.raw)
    validate_candidate(source.raw, result.raw)


def test_hdmi_vrr_uses_only_the_original_custom_frl_timing():
    # Type VII 4K120 at 1188 MHz just exceeds the nominal FRL4 estimate.
    # A nonstandard horizontal front porch requires the actual line check.
    def profile(front, frl=4):
        link = cta(f"67 03 0c 00 10 00 00 44 6a d8 5d c4 01 78 80 {frl}0 00 28 90")
        timing = displayid(f"22 02 14 9f2012 04 ff0e 2f02 {front - 1:02x}80 5700 6f08 5900 0780 0900")
        return parse_edid(edid(link, timing))

    source = profile(174)
    custom, = (m.signal for m in inventory(source).supported() if m.block)
    # Without the original's format list this custom timing cannot claim line savings.
    assert not _fits_link(custom, link_limits(source))
    for minimum, result in ((48, set_vrr_goal(source, 48, 120)), (40, cap_refresh(source, 120))):
        link = link_limits(result)
        assert (link.vrr_min, link.vrr_max) == (minimum, 120)
        validate_export(source.raw, result.raw)
        validate_candidate(source.raw, result.raw)

    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(profile(174, frl=3), 48, 120)
    # The other timing fits on its own, but cannot borrow the original's support.
    shifted = set_vrr_goal(profile(175), 48, 120)
    with pytest.raises(ValueError, match="HDMI VRR maximum of 120 Hz.*60 Hz"):
        validate_export(source.raw, shifted.raw)


def test_linux_clock_snap_is_not_an_explicit_hdmi_vrr_timing():
    # A DTD 3 kHz from the 296,703 kHz VIC 63 clock can give DRM an
    # additional 297 MHz mode. The EDID itself does not list that VIC.
    link = cta("67 03 0c 00 10 00 00 44 6a d8 5d c4 01 00 00 00 00 28 90")
    source = parse_edid(edid(link, timings=(clock(296700),)))
    assert any(s.hz == 120 for _, s in drm_mode_aliases(source, inventory(source)))
    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 119"):
        set_vrr_goal(source, 48, 120)
    # D3.13: 119.991 Hz rounds nominally to 120 Hz; 121 Hz is still unreachable.
    validate_candidate(source.raw, set_vrr_range(source, 48, 120).raw)
    reject_both(source.raw, set_vrr_range(source, 48, 121).raw, "121 Hz.*120 Hz")


@pytest.mark.parametrize("video", ["41 3f e1 0f", "41 3f e2 0f 01", "e2 0e 3f"])
def test_hdmi_vrr_cannot_rely_on_low_clock_420(video):
    # VIC 63 at 297 MHz exceeds 165 MHz. Neither a blanket map nor an
    # explicit 4:2:0 entry can waive the editor's 590 MHz minimum base clock.
    source = parse_edid(edid(cta(video + " " + HDMI + " 6a d8 5d c4 01 00 00 00 00 28 90")))
    validate_candidate(source.raw, source.raw)
    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(source, 48, 120)
    reject_both(source.raw, set_vrr_range(source, 48, 120).raw, "120 Hz.*60 Hz")
    result = set_vrr_goal(source, 48, 60)
    validate_candidate(source.raw, result.raw)


def test_hdmi_only_rejects_a_new_unusable_420_only_restriction():
    # D3.16: 4:2:0-only below 590 MHz is a spec_profile warning rather than a hard blocker.
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    full, half = "41 3f e1 0f", "e2 0e 3f"
    validate_candidate(edid(cta(full)), edid(cta(half)))
    legacy = "67 03 0c 00 10 00 00 44 "
    proposed = edid(cta(legacy + half))
    validate_draft(proposed)
    validate_candidate(proposed, proposed)
    for report_fn in (validate_export_report, validate_candidate_report):
        rep = report_fn(edid(cta(legacy + full)), proposed)
        assert any(
            i.tier == "spec_profile" and i.code == "hdmi_420_only_below_590mhz" and "590 MHz" in i.message
            for i in rep.warnings
        )


def test_inherited_420_only_vic95_survives_unrelated_edit():
    # DRM HDMI test update v4 12/24. Preserve the 297 MHz VIC in the
    # published CTA block while removing an unrelated deep color flag.
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    prefix = ("41 10 6c 03 0c 00 10 00 78 28 20 00 00 01 03 "
              "6d d8 5d c4 01 00 80 07 00 00 00 00 00 00 e2 00 ca")
    plain = edid(cta(prefix, 0xb1))
    raw = edid(cta(prefix + " e2 0e 5f", 0xb1))
    assert add_video_mode(parse_edid(plain), 95, y420_only=True).raw == raw
    validate_draft(raw)
    # D3.16: 4:2:0-only VIC 95 emits spec_profile warning (still rejected if outside rangeless display modes).
    for report_fn in (validate_export_report, validate_candidate_report):
        rep = report_fn(plain, raw)
        assert any(
            i.tier == "spec_profile" and i.code == "hdmi_420_only_below_590mhz" and "VIC 95" in i.message
            for i in rep.warnings
        )

    edited = set_hdmi_deep_color(parse_edid(raw), dc_48bit=False)
    assert edited.raw == edid(cta(prefix.replace("78 28", "38 28") + " e2 0e 5f", 0xb1))
    for check in (validate_export, validate_candidate):
        check(raw, raw)
        check(raw, edited.raw)


def test_inherited_link_excess_cannot_back_a_new_hdmi_vrr_limit():
    # Only 1080p60 fits the 165 MHz link. The inherited 297 MHz VIC 63 can
    # remain present, but cannot establish support for a 120 Hz VRR maximum.
    source = parse_edid(edid(cta("41 3f " + HDMI + " 6a d8 5d c4 01 00 00 00 00 28 90")))
    validate_candidate(source.raw, source.raw)
    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(source, 48, 120)
    reject_both(source.raw, set_vrr_range(source, 48, 120).raw, "120 Hz.*60 Hz")
    result = set_vrr_goal(source, 48, 60)
    assert link_limits(result).vrr_max == 0
    validate_candidate(source.raw, result.raw)


@pytest.mark.parametrize(("video", "forum"), [
    # 4K120 can travel over 600 MHz TMDS at half rate, or by four DSC slices.
    ("e2 0e 76", "6a d8 5d c4 01 78 80 00 00 28 90"),
    ("41 76 e2 0f 01", "6a d8 5d c4 01 78 80 00 00 28 90"),
    ("41 76 e1 0f", "6a d8 5d c4 01 78 80 00 00 28 90"),
    ("41 76", "6d d8 5d c4 01 78 80 20 00 28 90 88 23 05"),
])
def test_hdmi_vrr_accepts_a_supported_alternate_transport(video, forum):
    source = parse_edid(edid(cta(video + " 67 03 0c 00 10 00 00 44 " + forum)))
    result = set_vrr_goal(source, 48, 120)
    assert link_limits(result).vrr_max == 120
    assert set_vrr_goal(result, 48, 120).raw == result.raw
    validate_candidate(source.raw, result.raw)


@pytest.mark.parametrize(("width", "depth", "floor", "usable"), [
    ("ff09", 0, 0, False), ("ff09", 1, 7, False), ("ff09", 1, 6, False),
    ("7f0c", 0, 0, False), ("7f0c", 1, 9, False), ("7f0c", 1, 8, True),
])
def test_hdmi_vrr_checks_displayid_420_interface_limits(width, depth, floor, usable):
    # Both Type X timings need half-rate transport on this 340 MHz link.
    # 2560×1440 at 483.12 MHz misses HDMI's floor even if 26h allows it.
    # 3200×1440 at 600.24 MHz meets HDMI's floor and needs 26h support.
    hdmi = cta("67 03 0c 00 10 00 00 44 6a d8 5d c4 01 00 00 00 00 28 90")
    section = displayid(f"26 00 09 02 00 00 {depth:02x} {floor:02x} 00 01 00 00 2a 00 06 82 {width} 9f05 77")
    source = parse_edid(edid(hdmi, section))
    if usable:
        result = set_vrr_goal(source, 48, 120)
        assert link_limits(result).vrr_max == 120
        validate_candidate(source.raw, result.raw)
    else:
        with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
            set_vrr_goal(source, 48, 120)
        reject_both(source.raw, set_vrr_range(source, 48, 120).raw, "120 Hz.*60 Hz")


def _short_forum(vic, *, full=True):
    # Five DTDs leave exactly 33 bytes for the collection. The Forum record
    # has a minimum but no byte for an explicit maximum.
    records = bytes.fromhex(
        f"41 {vic:02x} 67 03 0c 00 10 00 00 44 69 d8 5d c4 01 00 00 00 00 28 "
        "2c 09 07 07 11 07 50 39 07 22 51 07 00"
    )
    clocks = (148500, 123750, 118800, 74250, 59400)  # 60, 50, 48, 30 and 24 Hz.
    timings = b"".join(clock(khz) for khz in (clocks if full else clocks[:-1]))
    return block(bytes([2, 3, 4 + len(records), 64]) + records + timings)


@pytest.mark.parametrize("full", [False, True])
def test_exact_vrr_keeps_a_short_mode_relative_record_only_when_full(full):
    source = parse_edid(edid(_short_forum(63, full=full)))
    result = set_vrr_goal(source, 48, 120)
    assert result.raw == set_vrr_range(source, 48, 0 if full else 120).raw
    validate_candidate(source.raw, result.raw)
    assert set_vrr_goal(result, 48, 120).raw == result.raw
    if full:
        with pytest.raises(ValueError, match="Not enough space"):
            set_vrr_goal(source, 48, 110)


def test_short_vrr_cannot_ignore_a_faster_linux_mode_when_full():
    # VIC 64 reaches 100 Hz. Linux infers higher rates from the continuous range.
    source = parse_edid(edid(_short_forum(64), revision=3, span=limits(support=0), continuous=True))
    assert any(s.hz > 100 for s in drm_inferred_modes(source, inventory(source)))
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        set_vrr_goal(source, 48, 100)


def test_short_vrr_checks_linux_clock_aliases_when_full():
    section = displayid("2a 00 06 00 ff09 9f05 77")
    source = parse_edid(edid(_short_forum(63), section))
    assert any(s.hz > 120 for _, s in drm_mode_aliases(source, inventory(source)))
    with pytest.raises(ValueError, match="mode-dependent HDMI VRR"):
        set_vrr_goal(source, 48, 120)


def test_short_vrr_fits_a_full_embedded_cta_collection():
    # Three distinct vendor records occupy the remaining 85 bytes.
    other = b"".join(bytes([0x60 + n]) + bytes([i, 3, 5]).ljust(n, b"\0") for i, n in enumerate((31, 31, 20), 1))
    payload = _short_forum(63)[4:37] + other
    assert len(payload) == 118
    source = parse_edid(edid(displayid("81 00 76 " + payload.hex())))
    result = set_vrr_goal(source, 48, 120)
    assert result.raw == set_vrr_range(source.with_cta_collection(1, 0), 48, 0).raw
    validate_candidate(source.raw, result.raw)


@pytest.mark.parametrize(("vic", "colors", "features", "chunk", "usable"), [
    # VIC 219 needs 6144 bytes for either primary, regardless of the color-depth bits.
    (219, 0, 0x80, 3, False),
    (219, 0x30, 0x83, 4, False),
    (219, 0, 0x80, 5, True),
    (219, 0, 0x88, 3, True),  # All_bpp permits 4096 bytes at 8 compressed bpp.
    # VIC 118 has a lower-rate 4:2:2 primary with both YCbCr indications.
    (118, 0, 0x80, 3, False),
    (118, 0x30, 0x80, 3, True),
])
def test_hdmi_vrr_needs_a_declared_dsc_target(vic, colors, features, chunk, usable):
    wire = f"41 {vic:02x} 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 28 90 {features:02x} 23 {chunk:02x}"
    source = parse_edid(edid(cta(wire, colors)))
    validate_candidate(source.raw, source.raw)
    if usable:
        result = set_vrr_goal(source, 48, 120)
        assert link_limits(result).vrr_max == 120
        validate_candidate(source.raw, result.raw)
    else:
        with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
            set_vrr_goal(source, 48, 120)
        reject_both(source.raw, set_vrr_range(source, 48, 120).raw, "120 Hz.*60 Hz")


def test_reduced_frl_rechecks_primary_dsc_without_rejecting_inherited_shortfall():
    def profile(frl, chunk):
        return edid(cta(f"41 db 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 {frl}0 00 00 00 80 23 {chunk:02x}"))

    short = profile(3, 4)
    gamma = block(short[:23] + b"\x81" + short[24:127]) + short[128:]
    for check in (validate_candidate, validate_export):
        check(short, gamma)
        check(profile(3, 5), profile(2, 5))
    reject_both(short, profile(2, 4), "edited HDMI link budget")


def test_ycbcr_loss_cannot_leave_a_timing_relying_on_the_422_primary():
    wire = "41 76 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 00 00 80 23 03"
    reject_both(edid(cta(wire, 0x30)), edid(cta(wire)), "loses its last usable HDMI transport")


def test_hdmi_vrr_checks_dsc_line_capacity_even_when_the_chunk_fits():
    # A custom front porch keeps 4K120 outside the preset table. At 8 bpp,
    # four slices need 3840 bytes. FRL1 has only 3702 even before overhead.
    timing = displayid("22 02 14 9f2012 04 ff0e 2f02 ad80 5700 6f08 5900 0780 0900")

    def profile(dsc):
        link = cta(f"67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 28 90 88 {dsc}3 03")
        return parse_edid(edid(link, timing))

    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(profile(1), 48, 120)
    source = profile(2)
    result = set_vrr_goal(source, 48, 120)
    assert link_limits(result).vrr_max == 120
    validate_candidate(source.raw, result.raw)


def test_hdmi_vrr_cannot_count_an_undersized_dsc_path():
    # Two 340 MHz slices cannot carry 4K120. FRL 2 alone cannot carry it either.
    info = cta("41 76 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 28 90 88 22 05")
    source = parse_edid(edid(info))
    with pytest.raises(ValueError, match="120 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(source, 48, 120)


_HDMI_600 = "67 03 0c 00 10 00 00 44 67 d8 5d c4 01 78 80 00"


def test_a_fast_rb3_timing_alone_does_not_advertise_adaptive_refresh():
    doc = parse_edid(edid(cta(_HDMI_600), displayid("2a 00 06 03 ff09 9f05 77")))
    modes = inventory(doc)
    assert displayid_rb3_rates(modes) == {120}
    assert displayid_adaptive_ranges(modes, ()) == {}
    assert hdmi_vrr_signals(doc, modes, link_limits(doc)) == ()


def test_retained_vic_cannot_lose_its_only_hdmi_path_with_vrr_disabled():
    # VIC 118 uses 1188 MHz, so it needs 4:2:0 at 594 MHz. VIC 97 fits either way.
    source = edid(cta("42 76 61 e1 0f " + _HDMI_600))
    lost = edid(cta("42 76 61 e2 0f 02 " + _HDMI_600))
    validate_draft(lost)
    reject_both(source, lost, "loses its last usable HDMI transport")
    reject_both(source, edid(cta("42 76 61 " + _HDMI_600)), "loses its last usable HDMI transport")
    for check in (validate_candidate, validate_export):
        check(source, edid(cta("42 61 76 e2 0f 02 " + _HDMI_600)))  # Map follows the move.
        check(source, edid(cta("41 61 " + _HDMI_600)))  # Remove the dependent timing.
        check(lost, edid(cta("42 76 61 " + _HDMI_600)))  # Only an inherited excess remains.


def test_reduced_frl_keeps_an_existing_optional_420_route_only():
    def profile(frl, video="41 76 e2 0f 01"):
        return edid(cta(f"{video} 67 03 0c 00 10 00 00 44 67 d8 5d c4 01 78 80 {frl}0"))

    # Neither FRL3 nor FRL2 carries VIC 118 at full rate. Both retain 594 MHz TMDS at 4:2:0.
    original, reduced = profile(3), profile(2)
    for check in (validate_export, validate_candidate):
        check(original, reduced)
    reject_both(original, profile(2, "41 76"), "edited HDMI link budget")
    reject_both(profile(3, "41 76"), reduced, "edited HDMI link budget")
    reject_both(profile(4), reduced, "edited HDMI link budget")  # FRL4 carried full rate.

    # The same geometry cannot give a newly added picture aspect a Linux map entry.
    added = profile(2, "42 76 78 e2 0f 01")
    validate_export(original, added)
    with pytest.raises(ValueError, match="Linux has no usable HDMI transport for CTA VIC 120"):
        validate_candidate(original, added)


def test_hdmi_cannot_trade_a_working_422_primary_for_optional_420():
    # VIC 118 needs 3390 bytes for 4:2:2 or 5760 for RGB. Its 4:2:0 map allows TMDS.
    def profile(frl, colors, *, kib=4, video="41 76 e2 0f 01"):
        wire = f"{video} 67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 {frl}0 00 00 00 80 23 {kib - 1:02x}"
        return edid(cta(wire, colors))

    original = profile(3, 0x30)
    reject_both(original, profile(2, 0), "edited HDMI link budget")
    reject_both(original, profile(3, 0), "edited HDMI link budget")
    for check in (validate_export, validate_candidate):
        check(original, profile(2, 0x30))  # Retain the 4:2:2 primary.
        check(original, profile(3, 0, video=""))  # Remove the dependent VIC.
        check(profile(3, 0x30, kib=3), profile(3, 0, kib=3))  # Only 4:2:0 worked before.
        check(profile(3, 0x30, kib=6), profile(3, 0, kib=6))  # RGB still fits.
        check(profile(4, 0x30), profile(4, 0))  # Uncompressed FRL4 still works.


def test_removing_optional_420_can_leave_an_existing_full_color_dsc_path():
    link = "67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 00 00 88 23 05"
    source = edid(cta("41 76 e2 0f 01 " + link))
    for check in (validate_candidate, validate_export):
        check(source, edid(cta("41 76 " + link)))


@pytest.mark.parametrize(("mapped", "added", "nested"), [(118, 120, False), (120, 118, True)])
def test_linux_420_map_cannot_supply_a_new_vic_with_another_aspect(mapped, added, nested):
    # Both 4K120 formats need 1188 MHz or their own 594 MHz 4:2:0 path.
    def profile(video):
        if nested:
            return edid(cta(_HDMI_600), displayid(f"81 00 {len(bytes.fromhex(video)):02x} " + video))
        return edid(cta(video + " " + _HDMI_600))

    original = profile(f"41 {mapped:02x} e2 0f 01")
    source = parse_edid(original)
    if nested:
        source = source.with_cta_collection(2, 0)
    changed = add_video_mode(source, added).raw
    assert changed == profile(f"42 {mapped:02x} {added:02x} e2 0f 01")
    validate_export(original, changed)
    with pytest.raises(ValueError, match=f"Linux has no usable HDMI transport for CTA VIC {added}"):
        validate_candidate(original, changed)

    # A display that already declared both may reorder them with the map intact.
    validate_candidate(changed, profile(f"42 {added:02x} {mapped:02x} e2 0f 02"))


@pytest.mark.parametrize("link", [
    "67 03 0c 00 10 00 00 44 67 d8 5d c4 01 78 80 60",  # Full-rate FRL.
    "67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 20 00 00 00 88 23 05",  # Full-color DSC.
])
def test_linux_accepts_a_new_aspect_with_a_full_color_path(link):
    original = edid(cta("41 76 e2 0f 01 " + link))
    validate_candidate(original, edid(cta("42 76 78 e2 0f 01 " + link)))


def test_linux_420_permission_follows_a_retained_displayid_signal():
    # CTA VII allows 4:2:0 for the same 4K120 signal as VIC 118. DRM reads the
    # native VII timing but gets its 4:2:0 permission only from the CTA VIC.
    fields = "ff0e 2f02 af80 5700 6f08 5900 0780 0900"
    native = displayid("22 02 14 9f2012 04 " + fields)
    optional = "f6 22 02 9f2012 84 " + fields

    def profile(video):
        return edid(cta(video + optional + " " + _HDMI_600), native)

    # VIC 120 has identical timing with a different picture aspect. DRM
    # assigns the earlier VIC 118 to a native VII mode without an aspect.
    both = profile("42 76 78 e1 0f ")
    validate_candidate(both, profile("41 76 e1 0f "))
    with pytest.raises(ValueError, match="Linux loses .* CTA VIC 118"):
        validate_candidate(both, profile("41 78 e1 0f "))

    mapped, restricted = profile("41 76 e2 0f 01 "), profile("e2 0e 76 ")
    validate_candidate(mapped, restricted)  # The 4:2:0-only list supplies the route.
    for source in (mapped, restricted):
        validate_export(source, profile(""))
        validate_candidate(source, edid(cta(_HDMI_600)))  # Nothing needs the lost route.
        with pytest.raises(ValueError, match="Linux loses .* CTA VIC 118"):
            validate_candidate(source, profile(""))


def test_linux_last_420_map_can_lose_a_path_even_if_the_first_map_is_unchanged():
    # Retain the original duplicate count. Only the second map changes.
    source = edid(cta("42 76 61 e2 0f 03 e2 0f 03 " + _HDMI_600))
    moved = edid(cta("42 76 61 e2 0f 03 e2 0f 02 " + _HDMI_600))
    validate_export(source, moved)
    with pytest.raises(ValueError, match="Linux loses .* CTA VIC 118"):
        validate_candidate(source, moved)
    validate_candidate(moved, moved)


def test_linux_420_map_loses_vic_after_slot_64_without_changing_declared_support():
    # A zero-length map covers every regular SVD in CTA. Linux uses a u64.
    def profile(slot):
        codes = list(range(1, 65))
        codes.insert(slot - 1, 118)
        data = b"".join(bytes([0x40 | len(codes[i:i + 31]), *codes[i:i + 31]]) for i in range(0, len(codes), 31))
        return edid(cta(data.hex() + " e1 0f " + _HDMI_600))

    old, moved = profile(64), profile(65)
    validate_export(old, moved)
    with pytest.raises(ValueError, match="Linux loses .* CTA VIC 118"):
        validate_candidate(old, moved)
    validate_candidate(moved, moved)
    validate_candidate(moved, old)


def test_over_budget_full_rate_can_be_restricted_but_not_promoted():
    # VIC 97 is 594 MHz. Even half-rate is over this inherited 165 MHz limit.
    full = edid(cta(HDMI + " 41 61 e2 0f 01"))
    half = edid(cta(HDMI + " e2 0e 61"))
    validate_candidate(full, half)
    with pytest.raises(ValueError, match="only in 4:2:0"):
        validate_candidate(half, full)


def test_no_timing_or_range_does_not_grant_capabilities():
    empty = edid(timings=())
    source = edid()
    reject_both(edid(cta("41 10"), timings=()), empty, "removes every advertised mode")
    with pytest.raises(ValueError, match="no original timing limits"):
        validate_export(empty, source)
    with pytest.raises(ValueError, match="no declared range"):
        validate_export(source, edid(timings=(clock(148510),)))
    continuous = parse_edid(edid(continuous=True))
    assert not drm_inferred_modes(continuous, inventory(continuous))
    for action, args in ((cap_refresh, (60,)), (limit_color_depth, (8,)), (set_vrr_goal, (0, 0))):
        with pytest.raises(ValueError, match="At least one usable video mode"):
            action(parse_edid(empty), *args)
    with pytest.raises(ValueError, match="must be a boolean"):
        limit_color_depth(parse_edid(source), 8, remove_dolby_vision=1)


@pytest.mark.parametrize("span", [limits(low=61, high=60), limits(h_low=80, h_high=79)])
def test_reversed_display_range_is_not_a_cap(span):
    reject_both(edid(span=limits()), edid(span=span), "Inverted .* display range")


def test_legacy_gtf_range_removal_requires_clearing_gtf_before_activation():
    # EDID 1.2 uses feature bit 0 for default GTF. Removing the range is a
    # valid file edit, but leaves no bounds for the driver's inferred modes.
    original = edid(revision=2, continuous=True, span=limits(support=0))
    unbounded = edid(revision=2, continuous=True)
    discrete = edid(revision=2)
    validate_export(original, unbounded)
    with pytest.raises(ValueError, match="requires display range limits"):
        validate_candidate(original, unbounded)
    validate_candidate(original, discrete)


@pytest.mark.parametrize("revision", [3, 4])
def test_removing_required_range_is_draft_only(revision):
    options = dict(revision=revision, continuous=revision == 4)
    original = edid(span=limits(support=0), **options)
    candidate = edid(**options)
    validate_draft(candidate)
    reject_both(original, candidate, "requires display range limits")


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(("first", "ignored", "reason"), [
    ("e2 00 0a", "e2 00 4a", "selectable video quantization in the first block"),
    ("e2 00 4a", "e2 00 ca", "selectable video quantization in the first block"),
    # VESA DDDB with an 8-bit or 10-bit input. The panel remains 8-bit.
    ("ff 02 92 11 03 01 54 7f07 3704 4e 00 00 18 18 00 00 00 00 3c 77" + "00" * 10,
     "ff 02 92 11 03 01 54 7f07 3704 4e 00 00 18 18 00 00 00 00 3c 97" + "00" * 10, "VESA display device"),
])
def test_later_cta_video_capability_cannot_become_effective(first, ignored, reason, nested):
    def profile(primary, extra=""):
        if extra and nested:
            return edid(cta(primary), displayid(f"81 00 {len(bytes.fromhex(extra)):02x} " + extra))
        return edid(cta(primary + " " + extra))

    inherited = profile(first, ignored)
    validate_candidate(inherited, inherited)
    validate_candidate(inherited, profile(first))
    validate_candidate(profile(ignored, first), profile(first))
    for promoted in (profile(ignored), profile(ignored, first)):
        validate_export(inherited, promoted)
        with pytest.raises(ValueError, match=reason):
            validate_candidate(inherited, promoted)


@pytest.mark.parametrize("nested", [False, True])
def test_linux_exact_vcdb_length_can_change_effective_rgb_range(nested):
    def profile(wire, **kwargs):
        block = displayid(f"81 00 {len(bytes.fromhex(wire)):02x} " + wire) if nested else cta(wire)
        return edid(block, **kwargs)

    inherited, repaired = "e3 00 4a 00", "e2 00 4a"
    validate_export(profile(inherited), profile(repaired))
    with pytest.raises(ValueError, match="selectable RGB quantization in Linux DRM"):
        validate_candidate(profile(inherited), profile(repaired))
    validate_candidate(profile(inherited), profile("e3 00 4b 00"))
    validate_candidate(profile("e3 00 0a 00"), profile("e2 00 0a"))
    validate_candidate(profile(inherited, revision=2), profile(repaired, revision=2))
    validate_candidate(profile(inherited + " " + repaired), profile(repaired))


@pytest.mark.parametrize(("original", "changed", "narrowed"), [
    ("e3 00 0a 01", "e3 00 0a 02", "e3 00 0b 01"),
    ("e4 05 80 00 01", "e4 05 80 00 02", "e4 05 00 00 01"),
])
def test_unrecognized_video_suffixes_cannot_be_changed_for_activation(original, changed, narrowed):
    raw = edid(cta(original))
    validate_candidate(raw, edid(cta(narrowed)))
    validate_export(raw, edid(cta(changed)))
    with pytest.raises(ValueError, match="trailing bytes"):
        validate_candidate(raw, edid(cta(changed)))


@pytest.mark.parametrize(("first", "last"), [
    ("e3 00 4a", "e3 00 0a"), ("e4 05 80 00", "e4 05 00 00"),
])
def test_exchanging_unknown_cta_suffixes_cannot_change_the_effective_first_block(first, last):
    source = edid(cta(first + " 01 " + last + " 02"))
    altered = edid(cta(first + " 02 " + last + " 01"))
    validate_export(source, altered)
    with pytest.raises(ValueError, match="trailing bytes"):
        validate_candidate(source, altered)


def test_analog_digital_switch_needs_a_different_target():
    source, changed = edid(), edid(interface=0)
    validate_export(source, changed)
    with pytest.raises(ValueError, match="analog/digital interface"):
        validate_candidate(source, changed)


@pytest.mark.parametrize(("extensions", "reason"), [
    ((cta(flags=0x40), cta()), "Conflicting CTA extension headers"),
    ((cta(flags=2),), "native count exceeds"),
    ((cta("23 09 07 01"),), "Basic Audio flag"),
])
def test_cta_declared_counts_and_audio_need_matching_data(extensions, reason):
    with pytest.raises(ValueError, match=reason):
        validate_draft(edid(*extensions))


def test_inspection_preserves_but_reports_invalid_native_count_and_version():
    validate_draft(edid(cta("23 09 07 01", flags=0x41)))
    raw = edid(cta(flags=2), revision=5)
    doc = parse_edid(raw)
    notes = observations(doc)
    assert "Unrecognized EDID version 1.5." in notes
    assert any("2 native detailed timings" in note and "only 1" in note for note in notes)
    assert doc.raw == raw


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(("detail", "dtd", "issue"), [
    # CTA Type VII forbids interlace. A 1080i DTD uses field counts instead.
    ("09 22 01 14 7f07 1701 5780 2b00 3704 2c00 0380 0900",
     "01 1d 80 18 71 1c 16 20 58 2c 25 00 48 20 42 00 00 9e", "requires progressive"),
    # 1280 x 720p with reserved aspect 9. The same sync fits a legal DTD.
    ("09 22 01 09 ff04 7101 6d80 2700 cf02 1d00 0480 0400",
     "01 1d 00 72 51 d0 1e 20 6e 28 55 00 00 00 00 00 00 1e", "Reserved CTA Type VII aspect"),
])
def test_invalid_cta_vii_cannot_establish_dtd_support(detail, dtd, issue, nested):
    def profile(raw):
        row = "f6 22 02 " + raw
        return edid(displayid("81 00 17 " + row) if nested else cta(row))

    source = profile(detail)
    doc = parse_edid(source)
    modes = inventory(doc)
    assert len(modes.modes) == 2 and len(list(modes.supported())) == 1
    assert any(issue in note for note in observations(doc))
    validate_candidate(source, source)
    validate_candidate(source, edid())
    # The inherited error text is unchanged, but the clock has moved by 1 kHz.
    reject_both(source, profile("0a" + detail[2:]), "unsupported carrier layout")
    repaired = edid(timings=(FULL_HD, bytes.fromhex(dtd)))
    validate_export(source, repaired)
    with pytest.raises(ValueError, match="no original display range"):
        validate_candidate(source, repaired)


def _unsupported_cta(rows, flags):
    if flags is None:
        return block(b"\x02\x04" + cta(rows)[2:127])
    return displayid(f"81 {flags:02x} {len(bytes.fromhex(rows)):02x} {rows}")


@pytest.mark.parametrize("flags", [1, 0x80], ids=["nested-revision", "nested-reserved"])
def test_unsupported_cta_collection_cannot_authorize_hdmi_forum_deep_color(flags):
    # The only Forum feature is 10 bpc for 4:2:0. The legacy HDMI record is already valid.
    forum = "67 d8 5d c4 01 00 00 01"
    unknown = _unsupported_cta(forum, flags)
    source = edid(cta(HDMI), unknown)
    physical = cta(HDMI + " " + forum)
    repaired = edid(physical)

    validate_candidate(source, source)
    validate_export(source, repaired)
    with pytest.raises(ValueError, match="HDMI Forum support"):
        validate_candidate(source, repaired)
    validate_candidate(edid(physical, unknown), repaired)


@pytest.mark.parametrize("flags", [None, 1, 0x80], ids=["cta4", "nested-revision", "nested-reserved"])
def test_unsupported_cta_container_cannot_authorize_native_type_vii(flags):
    # 74,249 kHz cannot be represented as an EDID DTD. The base has only 1080p and no range.
    timing = "08 22 01 04 ff04 7101 6d80 2700 cf02 1d00 0480 0400"
    row = "f6 22 02 " + timing
    unsupported = _unsupported_cta(row, flags)
    source = edid(unsupported)
    native = edid(displayid("22 02 14 " + timing))
    before, after = parse_edid(source), parse_edid(native)
    modes = inventory(before)
    skipped = modes.modes[-1]
    assert skipped in modes.misplaced and drm_mode_signal(before, skipped) is None
    assert drm_mode_signal(after, inventory(after).modes[-1]) == skipped.signal

    validate_candidate(source, source)
    validate_candidate(source, edid(unsupported, cta()))
    validate_candidate(source, edid())
    validate_export(source, native)
    with pytest.raises(ValueError, match="no original display range"):
        validate_candidate(source, native)
    # A valid copy is independent evidence, including when the unknown copy remains in the source.
    validate_candidate(edid(cta(row)), native)
    validate_candidate(edid(cta(row), unsupported), native)


def test_future_physical_cta_keeps_visible_vic_but_not_video_format_evidence():
    rows = "41 04 c3 01 08 82"
    source = edid(_unsupported_cta(rows, None))
    modes = inventory(parse_edid(source))
    base, vic, video_format = modes.modes
    assert list(modes.supported()) == [base, vic] and vic.code == 4
    assert video_format in modes.misplaced and video_format.fractional_signal is not None
    validate_candidate(source, source)
    validate_candidate(source, edid(cta("41 04")))
    with pytest.raises(ValueError, match="no original display range"):
        validate_candidate(source, edid(cta(rows)))


@pytest.mark.parametrize("flags", [1, 0x80], ids=["nested-revision", "nested-reserved"])
@pytest.mark.parametrize("row", ["41 04", "e2 0e 04"], ids=["regular", "420-only"])
def test_unsupported_nested_cta_projects_vic_without_authorizing_it(flags, row):
    unsupported = _unsupported_cta(row + " c3 01 08 82", flags)
    source = edid(unsupported)
    document = parse_edid(source)
    modes = inventory(document)
    base, vic, video_format = modes.modes
    assert vic.code == 4 and drm_mode_signal(document, vic) == vic.signal
    assert vic in modes.misplaced and list(modes.supported()) == [base]
    assert video_format in modes.misplaced and video_format.fractional_signal is not None

    repaired = edid(cta(row))
    validate_candidate(source, source)
    validate_candidate(source, edid())
    validate_export(source, repaired)
    with pytest.raises(ValueError, match="no original display range"):
        validate_candidate(source, repaired)
    validate_candidate(edid(cta(row), unsupported), repaired)


def test_future_cta_revision_binds_skipped_timing_but_keeps_dtd_evidence():
    def profile(revision, rate):
        return edid(block(bytes([2, revision, 8, 0, 0xC3, 1, 8, rate]) + VGA))

    source = profile(4, 0x82)
    validate_candidate(source, edid(timings=(FULL_HD, VGA)))
    reject_both(source, profile(5, 0x82), "unsupported carrier layout")
    reject_both(source, profile(4, 0x83), "unsupported carrier layout")


def test_displayid_topology_requires_an_identity_and_consistent_headers():
    tile = "28 00 16 c0 10 00 00 7f07 3704 01 00000000 012345 0100 01000000"
    first = displayid(tile)
    for extensions, text in (
        ((first,), "tiled DisplayID layout requires"),
        ((first, displayid(product=2)), "Inconsistent DisplayID section count"),
        ((first, displayid(version=0x12)), "Mixed DisplayID versions"),
        ((displayid(product=0xff),), "reserved product type"),
        ((displayid("7e 00 03 01 02 03"),), "non-VESA vendor"),
    ):
        raw = edid(*extensions)
        doc = parse_edid(raw)
        assert any(text in note for note in observations(doc)), text
        assert doc.raw == raw


def test_refresh_cap_respects_prior_hdmi_limit_when_vrr_becomes_mode_relative():
    # Removing 144 Hz leaves only 60 Hz eligible. VRRmax=0 now follows each
    # mode, so Linux must not infer 120 Hz beyond the previous 100 Hz ceiling.
    info = cta("67 03 0c 00 10 00 00 44 6a d8 5d c4 01 78 80 00 00 28 64")
    source = parse_edid(edid(info, timings=(FULL_HD, clock(356400)), revision=3,
                             span=limits(high=144, mhz=400, support=0), continuous=True))
    assert any(s.ceiling_hz > 100 for s in drm_inferred_modes(source, inventory(source)))
    result = cap_refresh(source, 122)
    link = link_limits(result)
    assert (link.vrr_min, link.vrr_max) == (40, 0)
    assert result.base.display_range_limits.max_v_rate_hz == 122
    assert not drm_inferred_modes(result, inventory(result))
    validate_candidate(source.raw, result.raw)
    assert cap_refresh(result, 122).raw == result.raw


@pytest.mark.parametrize(("vic", "rate", "partner"), [(16, 60, 148352), (32, 24, 74176)])
@pytest.mark.parametrize("carrier", ["video", "nested", "dtd"])
def test_dp_range_floor_includes_the_linux_fractional_partner(vic, rate, partner, carrier):
    # Limit the horizontal range so inferred DMT modes cannot mask the
    # difference between 60 and 59.94 Hz, or between 24 and 23.976 Hz.
    video = f"41 {vic:02x}"
    if carrier == "dtd":
        extension = cta()
        timing = FULL_HD if rate == 60 else bytes.fromhex("01 1d 80 3e 73 38 2d 40 7e 2c 45 80 08 22 21 00 00 1e")
    else:
        extension = cta(video) if carrier == "video" else displayid("81 00 02 " + video)
        timing = FULL_HD[:-1] + b"\x18"  # Opposite polarities, so only the listed VIC supplies the pair.

    def document(low):
        span = limits(low=low, h_low=67 if rate == 60 else 26, h_high=68, mhz=150)
        return edid(extension, timings=(timing,), span=span, continuous=True, interface=0x85)

    source = parse_edid(document(20))
    proposed = parse_edid(document(rate))
    variants = drm_mode_aliases(source, inventory(source), scan_limits=proposed.base.display_range_limits)
    assert [s.pixel_clock_khz for _, s in variants] == [partner]
    with pytest.raises(ValueError, match="fixed timing.*lower minimum"):
        set_vrr_goal(source, rate, 144)
    # D3.2: 59.940 Hz / 23.976 Hz match nominal min_v=60 / 24; rate+1 still blocks.
    validate_candidate(source.raw, document(rate))
    reject_both(source.raw, document(rate + 1), "conflicts with the edited display range")
    result = set_vrr_goal(source, rate - 1, 144)
    assert result.base.display_range_limits.min_v_rate_hz == rate - 1
    validate_candidate(source.raw, result.raw)


def test_dp_range_floor_requires_a_matching_mode_before_the_linux_cta_pass():
    # This native Type VII timing matches VIC 16 exactly, but DRM adds it
    # after the CTA clock pass. The base timing has different sync polarity.
    native = displayid("22 02 14 134402 04 7f07 1701 5780 2b00 3704 2c00 0380 0400")
    span = limits(low=48, h_low=67, h_high=68, mhz=150)
    for extensions, timing in (((), FULL_HD), ((cta(), native), FULL_HD[:-1] + b"\x18")):
        source = parse_edid(edid(*extensions, timings=(timing,), span=span, continuous=True, interface=0x85))
        result = set_vrr_goal(source, 60, 144)
        assert result.base.display_range_limits.min_v_rate_hz == 60
        validate_candidate(source.raw, result.raw)


def test_horizontal_minimum_covers_the_lower_vic_clock():
    # VIC 4 uses 45 kHz with the integer clock, 44.955 kHz with its partner.
    original = edid(cta("41 04"), span=limits(h_low=40))
    validate_candidate(original, edid(cta("41 04"), span=limits(h_low=44)))
    # D3.2: 44.955 kHz matches nominal h_low=45; h_low=46 still blocks.
    validate_candidate(original, edid(cta("41 04"), span=limits(h_low=45)))
    reject_both(original, edid(cta("41 04"), span=limits(h_low=46)), "edited display range")


@pytest.mark.parametrize(("video", "low", "h_low", "reason"), [
    ("41 20", 24, 26, "outside vertical range"),  # 24 / 23.976 Hz
    ("41 04", 24, 45, "outside horizontal range"),  # 45 / 44.955 kHz
])
def test_new_cta_partner_must_fit_an_unchanged_scan_floor(video, low, h_low, reason):
    def document(records, delta=0, high=144):
        span = limits(low=low - delta, high=high, h_low=h_low - delta, h_high=68, mhz=150)
        return edid(cta(records), span=span, continuous=True, interface=0x85)

    # D3.2: 23.976 Hz / 44.955 kHz match nominal 24 / 45; delta=-1 (25 / 46) still blocks.
    validate_candidate(document("", 0), document(video, 0))
    reject_both(document("", -1), document(video, -1), reason)
    validate_candidate(document("", 1), document(video, 1))
    # A pre-existing partner out of range does not prohibit a separate cap.
    validate_candidate(document(video), document(video, high=143))


def test_first_cta_can_expose_a_lower_partner_on_a_retained_dtd():
    def document(*extensions, low):
        return edid(*extensions, span=limits(low=low), interface=0x85)

    # D3.2: 59.940 Hz matches nominal low=60; low=61 still blocks export and activation.
    validate_export(document(low=60), document(cta(), low=60))
    with pytest.raises(ValueError, match="outside vertical range"):
        validate_export(document(low=61), document(cta(), low=61))
    with pytest.raises(ValueError, match="original discrete display modes"):
        validate_candidate(document(low=61), document(cta(), low=61))
    # If the pair fits, adding an empty CTA does not require a new listed mode.
    validate_candidate(document(low=59), document(cta(), low=59))


@pytest.mark.parametrize("with_base_range", [False, True], ids=["static-only", "loose-base"])
def test_first_cta_lower_partner_must_fit_the_static_displayid_floor(with_base_range):
    def document(low, *extensions):
        static = displayid(f"09 00 0f 000000 2f7500 0f aa 2000 {low:02x} 90 0a00 60", version=0x12)
        span = limits(low=48, high=61, h_low=67, h_high=68, mhz=150) if with_base_range else None
        return edid(*extensions, static, span=span, continuous=with_base_range)

    # D3.2: 59.940 Hz matches nominal low=60; low=61 still blocks activation.
    source, added = document(61), document(61, cta())
    validate_export(source, added)
    with pytest.raises(ValueError, match=r"59\.940 Hz.*outside DisplayID timing ranges"):
        validate_candidate(source, added)
    validate_candidate(document(60), document(60, cta()))
    validate_candidate(document(59), document(59, cta()))
    # An unrelated gamma edit preserves a pre-existing partner below the floor.
    validate_candidate(added, block(added[:23] + b"\x77" + added[24:127]) + added[128:])


def test_dtd_vic_partner_needs_exact_frame_totals():
    # VIC 16's fractional clock is 148352 kHz. This DTD is within the 5 kHz
    # matching tolerance. One extra blank line must break the correspondence.
    nominal = clock(148350)
    extra = nominal[:6] + b"\x2e" + nominal[7:]

    def aliases(timing):
        doc = parse_edid(edid(cta("41 10"), timings=(timing,)))
        return [s.pixel_clock_khz for m, s in drm_mode_aliases(doc, inventory(doc)) if m.source == "DTD"]

    assert aliases(nominal) == [148352, 148500]
    assert not aliases(extra)
    assert not aliases(clock(148360))


def _type_x_and_cta_1080p60(minimum):
    # The same RB2 signal is skipped in Type X and visible as a CTA DTD.
    selector, dtd = {
        300: ("01", "90 33 80 50 70 38 14 40 08 20 68 00 00 00 00 00 00 1a"),
        460: ("00", "14 34 80 50 70 38 1f 40 08 20 18 04 00 00 00 00 00 1a"),
    }[minimum]
    return displayid("2a 20 08 02 7f07 3704 3b 00 " + selector), block(bytes.fromhex("02 03 04 00 " + dtd))


@pytest.mark.parametrize(("minimum", "khz"), [(300, 132000), (460, 133320)])
@pytest.mark.parametrize(("authority", "reason"), [
    ("base", "exceeds the 120 MHz pixel clock limit"),
    ("DisplayID", "outside DisplayID timing ranges"),
])
def test_newly_visible_type_x_equivalent_must_fit_the_display_range(minimum, khz, authority, reason):
    formula, detailed = _type_x_and_cta_1080p60(minimum)

    def profile(mhz, video, *extra):
        if authority == "base":
            return edid(video, *extra, timings=(VGA,), span=limits(mhz=mhz))
        top = (mhz * 100 - 1).to_bytes(3, "little").hex()
        static = displayid("09 00 0f 000000 " + top + " 0f aa 2000 18 90 0a00 60", version=0x12)
        return edid(video, static, *extra, timings=(VGA,))

    source = profile(120, cta(), formula)
    copied = profile(120, detailed, formula)
    moved = profile(120, detailed)
    before, after = parse_edid(source), parse_edid(moved)
    hidden, visible = inventory(before).modes[-1], inventory(after).modes[-1]
    assert hidden.requested_vblank_us == minimum
    assert drm_mode_signal(before, hidden) is None
    assert drm_mode_signal(after, visible) == visible.signal
    assert hidden.signal.pixel_clock_khz == visible.signal.pixel_clock_khz == khz

    validate_candidate(source, source)
    for candidate in (copied, moved):
        validate_export(source, candidate)
        with pytest.raises(ValueError, match=reason):
            validate_candidate(source, candidate)
    validate_candidate(copied, moved)  # Removing the hidden copy exposes nothing new.
    allowed = profile(140, cta(), formula)
    validate_candidate(allowed, profile(140, detailed, formula))
    validate_candidate(allowed, profile(140, detailed))


@pytest.mark.parametrize(("ranges", "reason"), [
    ((limits(mhz=140), limits(mhz=120)), "unambiguous display range descriptor"),
    ((limits(mhz=0),), "Cannot verify the display range limits"),
    ((limits(support=3),), "Cannot verify the display range limits"),
    ((), None),
], ids=["conflicting", "zero-clock", "reserved-formula", "no-range"])
def test_newly_visible_type_x_equivalent_requires_reliable_declared_limits(ranges, reason):
    # The first descriptor alone would allow 132 MHz. The second rules it out.
    formula, detailed = _type_x_and_cta_1080p60(300)
    slots = (VGA, *ranges)
    hidden = edid(cta(), formula, timings=slots)
    copied = edid(detailed, formula, timings=slots)
    visible = edid(detailed, timings=slots)
    validate_candidate(hidden, hidden)
    validate_candidate(copied, visible)
    validate_export(hidden, visible)
    if reason is None:
        validate_candidate(hidden, visible)
    else:
        with pytest.raises(ValueError, match=reason):
            validate_candidate(hidden, visible)


def test_type_x_rb3_rate_boundary_and_exact_detailed_equivalent():
    # 4096 x 2160 at 1024 Hz, the largest ten-bit Type X rate. At 300 us
    # vertical blanking, 959 idle lines and +350 ppm require 13342211 kHz.
    # The longer 460 us interval would exceed the 24-bit clock field.
    formula = displayid("2a 20 08 03 ff0f 6f08 ff 03 01")
    section = parse_edid(edid(formula))
    modes = inventory(section)
    extended, = (m for m in modes.modes if m.block)
    assert (extended.signal.h_total, extended.signal.v_total) == (4176, 3119)
    assert extended.signal.pixel_clock_khz == 13342211
    assert displayid_rb3_rates(modes) == {1024}

    def detailed(khz, blank):
        timing = ((khz - 1).to_bytes(3, "little") + bytes.fromhex("04 ff0f 4f00 0780 1f00 6f08")
                  + (blank - 1).to_bytes(2, "little") + (blank - 15).to_bytes(2, "little") + b"\x07\x00")
        return inventory(parse_edid(edid(displayid("22 02 14 " + timing.hex()))))

    assert displayid_rb3_rates(detailed(13342211, 959)) == {1024}
    assert not displayid_rb3_rates(detailed(13342212, 959))  # One kHz above the formula.
    assert not displayid_rb3_rates(detailed(13359523, 960))  # 1025 Hz is not encodable.


def test_repeated_product_identity_in_later_section_is_reported():
    identity = "20 00 10 123456 3412 78563412 341a 04 54657374"
    for raw in (edid(displayid(identity + " " + identity)), edid(displayid(identity), displayid(identity, product=0))):
        notes = observations(parse_edid(raw))
        assert any("more than one product identification record" in note for note in notes)
        assert any("identification belongs first" in note for note in notes)


@pytest.mark.parametrize(("width", "warning"), [(5399, False), (5400, True)])
def test_displayid_width_compared_to_rounded_base_in_centimetres(width, warning):
    # The DisplayID 1.x width is in tenths of a millimetre. The 53 cm
    # base declaration tolerates a difference below one full centimetre.
    params = "01 00 0c " + width.to_bytes(2, "little").hex() + " b80b 8007 3804 80 78 4e b9"
    vtb = block(b"\x10\x01")
    doc = parse_edid(edid(vtb, displayid(params, version=0x12)))
    assert doc.displayid.display_params is not None
    assert any("differs from the base EDID size" in note for note in observations(doc)) is warning


def test_dsc_selector_seven_proves_only_shared_slice_counts():
    def profile(khz, frl=6):
        # DSC_FRL 5 and All_bpp. RGB at 8 bpp needs 7680 bytes of the 8192 available.
        forum = cta(f"67 03 0c 00 10 00 00 44 6d d8 5d c4 01 78 80 {frl}0 00 28 90 88 57 07")
        # Type VII, 7680 x 4320 with 8800 x 4500 totals, just above 103 Hz.
        timing = (khz - 1).to_bytes(3, "little") + bytes.fromhex(
            "04 ff1d 5f04 2782 af00 df10 b300 0f80 1300"
        )
        return edid(forum, displayid("22 02 14 " + timing.hex()))

    edge = parse_edid(profile(4_080_000))
    excess = parse_edid(profile(4_080_001))
    link = link_limits(edge)
    assert (link.dsc_slices, link.dsc_mhz) == (16, 400)
    assert any("DSC slice selector 7" in note and "340 Mpixel/s" in note for note in observations(edge))
    changed = set_vrr_goal(edge, 48, 100)
    gamma = block(excess.raw[:23] + b"\x81" + excess.raw[24:127]) + excess.raw[128:]
    for check in (validate_export, validate_candidate):
        check(edge.raw, changed.raw)
        check(edge.raw, profile(4_080_000, 5))
        check(excess.raw, gamma)
    with pytest.raises(ValueError, match="100 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(excess, 48, 100)
    reject_both(excess.raw, set_vrr_range(excess, 48, 100).raw, "100 Hz.*60 Hz")
    reject_both(excess.raw, profile(4_080_001, 5), "edited HDMI link budget")


def test_dsc_link_rate_cannot_remain_above_frl_when_capabilities_change():
    # An inherited selector 4 DSC discrepancy on FRL 3 can be inspected.
    # Reducing deep color alone does not repair the link.
    def document(deep, dsc):
        return edid(cta(f"67 03 0c 00 10 00 {deep:02x} 44 6d d8 5d c4 01 78 80 30 00 00 00 88 {dsc}5 04"))

    source = document(0x10, 4)
    validate_candidate(source, source)
    reject_both(source, document(0, 4), "DSC link rate exceeds")
    validate_candidate(source, document(0, 3))


def test_selector_seven_does_not_authorize_a_new_over_budget_signal():
    # VIC 97 exceeds both 345 MHz TMDS and uncompressed FRL 1.
    hdmi = "67 03 0c 00 10 00 00 44 6d d8 5d c4 01 45 80 10 00 00 00 80 17 05"

    def profile(video):
        return edid(cta(video + hdmi), span=limits(mhz=600), continuous=True)

    initial, candidate = profile(""), profile("41 61 ")
    validate_draft(candidate)
    reject_both(initial, candidate, "uncompressed HDMI link budget")


def test_revised_dual_link_mapping_rechecks_new_clock_on_export():
    # DI-EXT high-resolution dual link splits successive pixels above
    # 165 MHz. 330 MHz is therefore legal, but 330.010 MHz is not.
    display_info = block(bytes.fromhex("40 01 03 00 00 00 00 00 48 19 a5 00 a5 00"))
    source = edid(span=limits(mhz=400), continuous=True)

    def packed(khz):
        return edid(display_info, timings=(clock(khz),), span=limits(mhz=400), continuous=True)

    validate_export(source, packed(330000))
    with pytest.raises(ValueError, match="DI-EXT per-link pixel clock"):
        validate_export(source, packed(330010))
    with pytest.raises(ValueError, match="DI-EXT.*differs"):
        validate_candidate(source, packed(330000))


def test_displayid_dynamic_refresh_high_bits_depend_on_the_range_revision():
    def document(revision, high, flags):
        return edid(displayid(f"25 {revision:02x} 09 ff0000 ffff0f 30 {high:02x} {flags:02x}"))

    # At revision zero, bit 0 is reserved even if treating it as a high
    # refresh bit would appear to repair the 48–47 Hz interval.
    original = document(0, 60, 0x80)
    reserved = document(0, 60, 0x81)
    assert parse_edid(reserved).displayid.timing_ranges[0].max_hz == 60
    validate_draft(reserved)
    reject_both(original, reserved, "Reserved DisplayID dynamic range payload byte 8 bit 0")

    inverted = document(0, 47, 0x81)
    section = parse_edid(inverted).displayid
    assert not section.timing_ranges and section.data_blocks[0].payload[-3:] == bytes.fromhex("30 2f 81")
    assert any("clock or vertical refresh range" in warning for warning in section.parse_warnings)
    with pytest.raises(ValueError, match="clock or vertical refresh range"):
        validate_draft(inverted)

    extended = document(1, 47, 0x81)
    span, = parse_edid(extended).displayid.timing_ranges
    assert (span.min_hz, span.max_hz, span.seamless) == (48, 303, True)
    validate_draft(extended)


def test_new_displayid_static_range_applies_to_the_same_edit():
    def document(mhz, khz, high=70):
        top = (mhz * 100 - 1).to_bytes(3, "little").hex()
        static = displayid("09 00 0f 000000 " + top + " 0f aa 2000 18 90 0a00 60", version=0x12)
        return edid(static, timings=(clock(khz),), span=limits(high=high), continuous=True)

    source = document(300, 148500)
    restricted = document(150, 150000)
    validate_export(source, restricted)
    validate_candidate(source, restricted)
    reject_both(source, document(150, 150010), "outside DisplayID timing ranges")

    # A wider continuous range also permits Linux to infer the 157.5 MHz
    # 1280 x 1024 mode, invalidating the same 150 MHz edit for activation.
    wide = document(300, 148500, high=144)
    changed = document(150, 150000, high=144)
    doc = parse_edid(changed)
    assert any(s.pixel_clock_khz == 157500 for s in drm_inferred_modes(doc, inventory(doc)))
    validate_export(wide, changed)
    with pytest.raises(ValueError, match="outside DisplayID timing ranges"):
        validate_candidate(wide, changed)


def test_two_spaces_cannot_invent_a_standard_timing_clock():
    source = edid(span=limits(), continuous=True)
    candidate = block(source[:38] + b"  " + source[40:127])
    reject_both(source, candidate, "lacks verified blanking and clock")
    # The same inherited padding cannot supply evidence of a 92 Hz VRR mode.
    original = edid(cta(HDMI + " 6a d8 5d c4 01 00 00 00 00 28 90"))
    padded = parse_edid(block(original[:38] + b"  " + original[40:127]) + original[128:])
    with pytest.raises(ValueError, match="92 Hz exceeds the achievable 60 Hz"):
        set_vrr_goal(padded, 48, 92)
    empty = edid(span=limits(high=80), timings=())
    raw = block(empty[:38] + b"  " + empty[40:127])
    doc = parse_edid(raw)
    notes = observations(doc)
    assert any("Advertised vertical rates" in s for s in notes)
    assert not any("Advertised horizontal rates" in s for s in notes)


@pytest.mark.parametrize(("carrier", "expected"), [
    ("base", 106500), ("base-rb", 88750), ("cta", 88750), ("vtb", 88750), ("pad", 88750),
    ("bad-header", 106500), ("unknown-vtb", 106500), ("bad-cta-offset", 106500),
])
def test_drm_standard_timing_range_slots(carrier, expected):
    # DMT Table 2-1 maps 9500h to 2Fh. DRM may prefer reduced blanking
    # 2Eh, even when only an extension advertises support.
    rb = limits(support=4)
    extra = {
        "base": (),
        "base-rb": (),
        "cta": (block(bytes.fromhex("02 03 04 00") + rb + limits(support=0)),),
        "vtb": (block(bytes.fromhex("10 01 01 00 00") + rb),),
        "pad": (block(bytes.fromhex("02 03 04 00") + bytes(18) + rb),),
        "bad-header": (block(bytes.fromhex("02 03 04 00 00 00 01") + rb[3:]),),
        "unknown-vtb": (block(bytes.fromhex("10 02 01 00 00") + rb),),
        "bad-cta-offset": (block(bytes.fromhex("02 03 03") + rb),),
    }[carrier]
    base_rb = carrier == "base-rb"
    raw = edid(*extra, span=rb if base_rb else limits(), continuous=base_rb)
    source = parse_edid(block(raw[:38] + bytes.fromhex("95 00") + raw[40:127]) + raw[128:])
    mode, = [m for m in inventory(source).modes if m.source == "Standard"]
    assert mode.signal.pixel_clock_khz == 106500
    assert drm_mode_signal(source, mode).pixel_clock_khz == expected
    assert any("88.75 MHz" in note for note in observations(source)) == (expected == 88750)
    if carrier == "cta":
        from edid_wizard.validation import checked_display_range

        with pytest.raises(ValueError, match="unambiguous display range"):
            checked_display_range(source)


def test_drm_standard_uses_last_recognized_range_formula():
    # 1288 × 805 at 61 Hz has no DMT. DRM chooses its formula separately
    # from the monitor-wide reduced-blanking test.
    def clock_for(*descriptors):
        raw = edid(block(bytes.fromhex("02 03 04 00") + b"".join(descriptors)))
        doc = parse_edid(block(raw[:38] + bytes.fromhex("82 01") + raw[40:127]) + raw[128:])
        mode, = [m for m in inventory(doc).modes if m.source == "Standard"]
        return drm_mode_signal(doc, mode).pixel_clock_khz

    gtf, cvt, bare = limits(support=0), limits(support=4), limits()
    assert clock_for(gtf) != clock_for(cvt)
    assert clock_for(cvt, gtf, bare) == clock_for(gtf)
    assert clock_for(gtf, cvt) == clock_for(cvt)
