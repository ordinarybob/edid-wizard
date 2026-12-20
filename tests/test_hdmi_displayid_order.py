"""HDMI 2.1b Amendment A2 §10.3.11. Keep the HDMI rules separate from generic DisplayID."""

import pytest

from edid_wizard import modifier as mod
from edid_wizard.diagnostics import observations
from edid_wizard.parser import parse_edid
from edid_wizard.parser.models import HdmiVsdb
from edid_wizard.validation import validate_candidate, validate_draft, validate_export
from tests.test_signal_limits_checks import HDMI, block, cta, displayid, edid, reject_both


def _sink(lg_g4, interface=0x80, *, vsdb=True):
    # Retain a real Type I section with a mode beyond the 18-byte DTD clock range.
    hdmi = "67 03 0c 00 10 00 00 44 67 d8 5d c4 01 78 80 50" if vsdb else ""
    return parse_edid(edid(cta("41 10 " + hdmi), cta(), lg_g4.extension(3).raw, interface=interface))


def test_hdmi_displayid_must_follow_all_cta_even_with_one_version(lg_g4):
    # The original LG has a map, CTA and DisplayID. The override variant has two CTAs.
    overridden = mod.set_extension_override(_sink(lg_g4), True)
    assert overridden.raw[132:135] == bytes.fromhex("e2 78 03")
    for source in (lg_g4, overridden):
        misplaced = mod.move_extension(source, 3, 2)
        validate_draft(misplaced.raw)
        reject_both(source.raw, misplaced.raw, "must follow all CTA")
        unrelated = mod.set_base_features(misplaced, gamma=2.3)
        for check in (validate_export, validate_candidate):
            check(misplaced.raw, unrelated.raw)
            check(misplaced.raw, source.raw)


@pytest.mark.parametrize(("interface", "vsdb"), [(0x80, True), (0x82, False), (0x83, False)])
def test_hdmi_displayid_needs_an_override_or_map(lg_g4, interface, vsdb):
    covered = mod.set_extension_override(_sink(lg_g4, interface, vsdb=vsdb), True)
    uncovered = mod.set_extension_override(covered, False)
    mapped = mod.set_block_map(uncovered, True)
    validate_draft(uncovered.raw)
    reject_both(covered.raw, uncovered.raw, "HF-EEODB or listed in a block map")
    unrelated = mod.set_base_features(uncovered, gamma=2.3)
    for check in (validate_export, validate_candidate):
        check(uncovered.raw, unrelated.raw)
        check(uncovered.raw, mapped.raw)
        check(mapped.raw, covered.raw)


@pytest.mark.parametrize(("interface", "vsdb"), [(0x80, False), (0xA5, True)])
def test_generic_and_displayport_layouts_are_independent_of_hdmi(lg_g4, interface, vsdb):
    plain = _sink(lg_g4, interface, vsdb=vsdb)
    mapped = mod.set_block_map(plain, True)
    reordered = mod.move_extension(plain, 3, 2)
    assert not any("HDMI DisplayID" in message for message in observations(reordered))
    validate_export(mapped.raw, reordered.raw)
    validate_candidate(mapped.raw, reordered.raw)


def _interface_sink(port, *, base=0x80):
    section = displayid(f"0f 00 0a {port:02x} 11 03 00 00 00 00 00 00 00", version=0x12, product=3)
    return parse_edid(edid(cta("41 10"), section, interface=base))


@pytest.mark.parametrize(("interface", "vsdb", "port"), [
    (0x82, "", None), (0x80, HDMI, None), (0x80, "", 0x71),
], ids=["base", "physical-vsdb", "displayid"])
def test_activation_retains_hdmi_layout_after_identity_removal(interface, vsdb, port):
    # Each source has only one HDMI identifier. Keep the video timings unchanged.
    video = cta("41 10")
    section = displayid(version=0x12, product=3)
    original_video = cta("41 10 " + vsdb)
    original_section = _interface_sink(port).extension(2).raw if port else section
    mapping = block(b"\xf0\x02\x70")
    source = edid(mapping, original_video, original_section, interface=interface)
    validate_candidate(source, edid(mapping, video, section))
    unmapped = edid(video, section)
    misplaced = edid(block(b"\xf0\x70\x02"), section, video)
    for candidate, reason in ((unmapped, "HF-EEODB or listed in a block map"), (misplaced, "must follow all CTA")):
        validate_export(source, candidate)
        with pytest.raises(ValueError, match=reason):
            validate_candidate(source, candidate)

    inherited = edid(original_video, original_section, interface=interface)
    validate_candidate(inherited, unmapped)
    with pytest.raises(ValueError, match="must follow all CTA"):
        validate_candidate(inherited, edid(section, video))


@pytest.mark.parametrize(("port", "name"), [(0x71, "HDMI-A"), (0x82, "HDMI-B")])
def test_displayid_interface_alone_selects_hdmi_layout(port, name):
    plain = _interface_sink(port)
    assert plain.displayid.interface_features.interface_type == name
    mapped = mod.set_block_map(plain, True)
    misplaced = mod.move_extension(mapped, 3, 2)
    assert any("other DisplayID tags (0Fh)" in message for message in observations(mapped))
    validate_draft(plain.raw)
    validate_draft(misplaced.raw)
    reject_both(mapped.raw, plain.raw, "HF-EEODB or listed in a block map")
    reject_both(mapped.raw, misplaced.raw, "must follow all CTA")
    validate_candidate(misplaced.raw, mapped.raw)


@pytest.mark.parametrize(("base", "port"), [
    (0x80, 0x61),  # DVI-I digital.
    (0xA5, 0x71),  # Base DisplayPort takes precedence over DisplayID HDMI-A.
    (0x82, 0xA4),  # DisplayID DisplayPort takes precedence over base HDMI-A.
])
def test_displayid_interface_respects_dvi_and_displayport_precedence(base, port):
    plain = _interface_sink(port, base=base)
    mapped = mod.set_block_map(plain, True)
    reordered = mod.move_extension(plain, 2, 1)
    assert not any("HDMI 2.1b A2" in message for message in observations(reordered))
    validate_export(mapped.raw, reordered.raw)
    validate_candidate(mapped.raw, reordered.raw)


def test_embedded_only_hdmi_vsdb_does_not_impose_hdmi_displayid_layout():
    # The physical CTA advertises video only. The HDMI VSDB is inside DisplayID's 81h collection.
    embedded = displayid("81 00 08 67 03 0c 00 10 00 00 44")
    plain = parse_edid(edid(cta("41 10"), embedded))
    mapped = mod.set_block_map(plain, True)
    reordered = mod.move_extension(plain, 2, 1)
    assert isinstance(reordered.displayid.nested_cta_records[0].decoded, HdmiVsdb)
    assert not any("HDMI DisplayID" in message for message in observations(reordered))
    validate_export(mapped.raw, reordered.raw)
    validate_candidate(mapped.raw, reordered.raw)


def test_hdmi_displayid_needs_a_second_map_beyond_block_127(lg_g4):
    # EDID 1.4 permits ordinary data at 128. The first map ends at 127.
    section = lg_g4.extension(3).raw
    first = block(b"\xf0" + b"\x02" * 126)
    uncovered = parse_edid(edid(first, *([cta()] * 126), section, interface=0x82))
    covered = mod.set_block_map(uncovered, True)
    assert covered.extension(128).raw == block(b"\xf0\x70")
    assert covered.extension(129).raw == section
    validate_draft(uncovered.raw)
    reject_both(covered.raw, uncovered.raw, "HF-EEODB or listed in a block map")
    # An inherited omission at 128 cannot excuse a second missing entry at 129.
    additional = mod.add_extension(uncovered, "displayid-1")
    reject_both(uncovered.raw, additional.raw, "HF-EEODB or listed in a block map")
    last_slot = mod.remove_extension(covered, 2)
    assert last_slot.extension(127).raw == section
    for check in (validate_export, validate_candidate):
        check(uncovered.raw, covered.raw)
        check(covered.raw, last_slot.raw)
