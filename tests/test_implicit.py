"""Regression checks for inferred timings observed via Linux KMS."""

import pytest

from edid_wizard._implicit import established, standard
from edid_wizard.editor import edit_document
from edid_wizard.parser import DisplayRangeLimits
from edid_wizard.signals import inventory, standard_signal


def limits(kind, data):
    return DisplayRangeLimits(24, 155, 10, 255, 1120, kind, bytes.fromhex(data))


def test_all_established_modes_have_transmission_rates(lg_g4):
    names = [m.signal for m in inventory(lg_g4).modes if m.source == "Established"]
    assert all(m.pixel_clock_khz and m.h_rate_khz for m in names)
    assert established(720, 400, 70, False).actual_refresh_hz == pytest.approx(70.081663)
    assert established(1152, 870, 75, False).v_total == 915
    assert established(640, 480, 67, False).pixel_clock_khz == 30240
    assert established(1024, 768, 87, True).interlaced
    assert established(832, 624, 75, False).h_total == 1152
    assert established(720, 400, 88, False).h_sync_width == 108
    with pytest.raises(ValueError, match="established"):
        established(1, 2, 3, False)


def test_gtf_and_cvt_inferred_clocks():
    # A 1152×864 at 60 standard timing has no matching DMT identifier.
    pair = bytes.fromhex("71 40")
    assert standard_signal(pair, 1).pixel_clock_khz == 0
    assert standard_signal(pair, 3).pixel_clock_khz == 81579
    assert standard_signal(pair, 4).pixel_clock_khz == 81768
    assert standard_signal(pair, 3).hz == pytest.approx(59.96692149)
    assert standard_signal(pair, 3).ceiling_hz == 60
    assert standard_signal(bytes.fromhex("45 40"), 3).ceiling_hz == pytest.approx(60.316541)
    assert standard_signal(b"\1\1", 3) is None


def test_secondary_gtf_is_selected_only_above_breakpoint():
    gtf2 = limits(2, "00 1a 58 58 02 80 28")
    before = standard(848, 678, 70, 3, gtf2, True)
    after = standard(1152, 864, 60, 3, gtf2, True)
    assert (before.pixel_clock_khz, before.h_sync_positive) == (55364, False)
    assert (after.pixel_clock_khz, after.h_total, after.h_sync_positive) == (84156, 1568, True)
    with pytest.raises(ValueError, match="coefficients"):
        standard(1152, 864, 60, 4, limits(2, "00 1a 00 00 00 00 00"), True)


def test_dmt_blank_and_hdtv_selection():
    cvt = limits(4, "11 00 00 f8 18 00 3c")
    assert standard(1280, 800, 60, 3, None, True).code == 0x1B
    assert standard(1280, 800, 60, 3, None, False).code == 0x1C
    assert standard(1280, 800, 60, 4, None, True).code == 0x1C
    assert standard(1280, 800, 60, 4, cvt, True).code == 0x1B
    for w, h in ((1360, 765), (1368, 769)):
        hd = standard(w, h, 60, 3, None, True)
        assert (hd.width, hd.height, hd.h_front_porch, hd.pixel_clock_khz) == (1366, 768, 65, 84963)


def test_reprogram_same_displayid_geometry_preserves_picture_aspect(lg_g4_raw):
    before = edit_document(lg_g4_raw, [
        {"type": "set_displayid_timing", "params": {"index": 0, "aspect_code": 8}},
    ])
    t = before.displayid.timings[0]
    fields = {k: getattr(t, k) for k in (
        "h_front_porch", "h_sync_width", "v_front_porch", "v_sync_width", "pixel_clock_khz",
        "h_sync_positive", "v_sync_positive",
    )}
    fields.update(h_blanking=t.h_blank, v_blanking=t.v_blank)
    after = edit_document(before.raw, [{"type": "program_timing", "params": {
        "width": t.h_active, "height": t.v_active, "method": "manual", "manual": fields,
        "target": "displayid", "replace_index": 0,
    }}])
    assert after.raw == before.raw
