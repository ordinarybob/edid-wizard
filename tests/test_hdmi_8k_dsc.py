"""Check the editor’s slice policy for uncompressed 8K formats advertised alongside DSC."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard.diagnostics import observations
from edid_wizard.layout import checksum_block, encode_cta
from edid_wizard.parser import parse_edid
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_delivery import _display
from tests.test_hdmi_records import cta


def _sink(*vics, scdb=False, mapping=None, frl_dc=0x51, dsc=0x81):
    base = bytearray(_display(limit=240))
    base[76] = 8  # EDID 1.4 horizontal range up to 425 kHz.
    base[126] = 1
    # VIC 97 occupies the first regular SVD slot. A map must select the right slot.
    if mapping is None:
        video, y420 = bytes([97]), bytes([14, *vics])
    else:
        video, y420 = bytes([97, *vics]), bytes([15, mapping])
    prefix = bytes.fromhex("79 00 00" if scdb else "d8 5d c4")
    # DSC FRL 4 is independent of the uncompressed rate. Selector 3 means four slices.
    forum = prefix + bytes([1, 120, 0x80, frl_dc, 0, 0, 0, dsc, 0x43, 9])
    return parse_edid(checksum_block(base) + cta(
        encode_cta(2, video), encode_cta(7, y420),
        encode_cta(3, bytes.fromhex("03 0c 00 10 00 00 44")),
        encode_cta(7 if scdb else 3, forum),
    ))


@pytest.mark.parametrize(("vic", "mode"), [(198, "8K50A"), (199, "8K60A")])
@pytest.mark.parametrize(("scdb", "mapping", "frl_dc", "dsc", "selector"), [
    (False, None, 0x51, 0x81, 2),
    (True, 0x02, 0x61, 0x80, 1),  # DSC itself need not advertise 10 bpc or native 4:2:0.
])
def test_8k_a_formats_require_four_dsc_slices(vic, mode, scdb, mapping, frl_dc, dsc, selector):
    original = _sink(vic, scdb=scdb, mapping=mapping, frl_dc=frl_dc, dsc=dsc)
    edited = mod.set_dsc_max_slices(original, selector)
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    validate_draft(edited.raw)
    assert not any(mode in issue for issue in observations(original))
    assert any(f"{mode} (VIC {vic}) requires at least four slices" in issue for issue in observations(edited))
    # D3.16: 8K50A/8K60A four-slice policy is a spec_profile warning.
    for report_fn in (validate_export_report, validate_candidate_report):
        rep = report_fn(original.raw, edited.raw)
        assert any(i.tier == "spec_profile" and mode in i.message for i in rep.warnings)


@pytest.mark.parametrize(("vic", "frl_dc", "mapping"), [
    (206, 0x51, None), (207, 0x51, None),  # Same clocks, different aspect ratios.
    (199, 0x41, None),  # 32 Gbit/s cannot carry this uncompressed 10-bit format.
    (198, 0x50, None),  # DSC 10 bpc alone is insufficient.
    (199, 0x62, None),  # 12-bit 4:2:0 only.
    (198, 0x51, 0x01),  # Only VIC 97 is mapped.
])
def test_four_slice_floor_is_specific_to_8k_a_formats(vic, frl_dc, mapping):
    source = _sink(vic, frl_dc=frl_dc, mapping=mapping)
    edited = mod.set_dsc_max_slices(source, 2)
    assert not any("requires at least four slices" in issue for issue in observations(edited))


def test_inherited_8k_dsc_issue_can_be_preserved_or_removed_but_not_worsened_or_extended():
    inherited = mod.set_dsc_max_slices(_sink(199), 2)
    unrelated = mod.set_base_features(inherited, gamma=2.3)
    repaired = mod.set_dsc_1p2(inherited, False)
    worsened = mod.set_dsc_max_slices(inherited, 1)
    extended = mod.set_dsc_max_slices(_sink(198, 199), 2)
    from edid_wizard.validation import validate_candidate_report, validate_export_report

    assert not any("8K60A" in issue for issue in observations(repaired))
    for validate, report_fn in (
        (validate_export, validate_export_report),
        (validate_candidate, validate_candidate_report),
    ):
        validate(inherited.raw, unrelated.raw)
        validate(inherited.raw, repaired.raw)
        # D3.16: 8K four-slice policy is a spec_profile warning.
        assert any(
            i.tier == "spec_profile" and "8K60A" in i.message
            for i in report_fn(inherited.raw, worsened.raw).warnings
        )
        assert any(
            i.tier == "spec_profile" and "8K50A" in i.message
            for i in report_fn(inherited.raw, extended.raw).warnings
        )
