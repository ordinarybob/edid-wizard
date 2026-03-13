"""
EDID Wizard CLI — skeleton with `inspect` and `modify` subcommands.

Safety: No hardware access occurs in this module.
All hardware writes require explicit --confirm flag (Write Safety invariant).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .backup import create_backup, restore_backup
from .gui import format_all_fields, format_warnings
from .modifier import (
    add_audio_format,
    remove_audio_format,
    serialize,
    set_allm,
    set_base_features,
    set_colorimetry,
    set_dsc_1p2,
    set_dsc_frl_rate,
    set_dsc_max_chunk_bytes,
    set_dsc_max_slices,
    set_fapa,
    set_hdmi_content_types,
    set_hdmi_deep_color,
    set_hdmi_physical_address,
    set_hdmi_tmds_clock,
    set_hdr_static,
    set_manufacturer_id,
    set_max_frl_rate,
    set_max_tmds_character_rate,
    set_model_code,
    set_monitor_name,
    set_serial_number,
    set_speaker_allocation,
    set_video_capability,
    set_vrr_range,
)
from .modifier.dtd import add_resolution_preset, remove_detailed_timing
from .parser import BLOCK_SIZE, EdidData, load_edid_file, parse_edid, validate_checksum
from .parser.cta import resolve_vic
from .parser.models import DetailedTiming
from .system import (
    list_drm_connectors,
    read_all_edids,
    read_edid_from_drm,
    write_edid_to_drm,
)


def _format_dtd_line(dt: DetailedTiming) -> str:
    """Format a DetailedTiming as a human-readable resolution line."""
    total_h = dt.h_active + dt.h_blanking
    total_v = dt.v_active + dt.v_blanking
    refresh = dt.pixel_clock_khz * 1000 / (total_h * total_v) if total_h and total_v else 0
    suffix = "i" if dt.interlaced else ""
    return f"{dt.h_active}x{dt.v_active}{suffix} @ {refresh:.2f} Hz"


# Audio format code names (CTA-861 Table 34)
_AUDIO_FORMAT_NAMES: dict[int, str] = {
    1: "LPCM",
    2: "AC-3",
    3: "MPEG-1",
    4: "MP3",
    5: "MPEG2",
    6: "AAC LC",
    7: "DTS",
    8: "ATRAC",
    9: "One Bit Audio",
    10: "Enhanced AC-3",
    11: "DTS-HD",
    12: "MAT (TrueHD)",
    13: "DST",
    14: "WMA Pro",
    15: "Extension",
}


def cmd_inspect(args: argparse.Namespace) -> int:
    """Inspect and display EDID information from a file."""
    try:
        edid = load_edid_file(args.file)
    except (OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    fmt = getattr(args, "format", "text")
    if fmt == "json":
        return _inspect_json(edid)

    b = edid.base
    print(f"Manufacturer:    {b.manufacturer_id}")
    print(f"Model code:      {b.model_code} (0x{b.model_code:04X})")
    print(f"Serial number:   {b.serial_number}")
    print(f"EDID version:    {b.edid_version}.{b.edid_revision}")
    print(f"Extension count: {b.extension_count}")
    print(f"Checksum:        0x{b.checksum:02X}")

    # Base block features
    if b.features is not None:
        feat = b.features
        vi = feat.video_input
        if vi.is_digital:
            depth_str = f"{vi.bit_depth}-bit" if vi.bit_depth else "unspecified depth"
            iface_str = vi.interface if vi.interface else "unspecified"
            print(f"Video input:     digital, {depth_str}, {iface_str}")
        else:
            print("Video input:     analog")
        print(f"Screen size:     {feat.screen_width_cm}x{feat.screen_height_cm} cm")
        if feat.gamma is not None:
            print(f"Gamma:           {feat.gamma}")
        print(f"Manufacture date: week {feat.manufacture_week}, year {feat.manufacture_year}")

    # Base block detailed timings
    if b.detailed_timings:
        print("Detailed timings:")
        for dt in b.detailed_timings:
            print(f"  {_format_dtd_line(dt)}")

    # CTA-861 extension
    if edid.cta is not None:
        cta = edid.cta
        print(f"\nCTA-861 revision: {cta.revision}")

        if cta.hf_vsdb is not None:
            hf = cta.hf_vsdb
            print(f"  HF-VSDB version:        {hf.version}")
            print(f"  Max FRL Rate:           {hf.max_frl_rate} (encoded)")
            print(f"  VRR:                    {hf.vrr_min_hz}-{hf.vrr_max_hz} Hz")
            print(f"  DSC 1.2:                {'yes' if hf.dsc_1p2 else 'no'}")
            print(f"  SCDC Present:           {'yes' if hf.scdc_present else 'no'}")
        if cta.hdmi_vsdb is not None:
            hdmi = cta.hdmi_vsdb
            print(f"  HDMI VSDB Max TMDS:     {hdmi.max_tmds_clock_mhz} MHz")

        # Video modes
        if cta.video_data_block:
            print("  Video modes:")
            for svd in cta.video_data_block:
                res = resolve_vic(svd.vic)
                if res is not None:
                    i_flag = "i" if res.interlaced else ""
                    native = " (native)" if svd.native else ""
                    print(
                        f"    VIC {svd.vic}: "
                        f"{res.width}x{res.height}{i_flag}@{res.refresh_hz:g} Hz{native}"
                    )
                else:
                    native = " (native)" if svd.native else ""
                    print(f"    VIC {svd.vic}: unknown{native}")

        # Audio
        if cta.audio_data_block:
            print("  Audio:")
            for sad in cta.audio_data_block:
                name = _AUDIO_FORMAT_NAMES.get(sad.format_code, f"code {sad.format_code}")
                rates = ", ".join(str(r) for r in sad.sample_rates_khz)
                print(f"    {name}: {sad.max_channels}ch, {rates} kHz")

        # Speaker allocation
        if cta.speaker_allocation is not None:
            spk = cta.speaker_allocation
            channels: list[str] = []
            if spk.fl_fr:
                channels.append("FL/FR")
            if spk.lfe:
                channels.append("LFE")
            if spk.fc:
                channels.append("FC")
            if spk.bl_br:
                channels.append("BL/BR")
            if spk.bc:
                channels.append("BC")
            if spk.flc_frc:
                channels.append("FLC/FRC")
            if spk.rlc_rrc:
                channels.append("RLC/RRC")
            print(f"  Speaker allocation: {', '.join(channels)}")

        # HDR Static
        if cta.hdr_static is not None:
            hdr = cta.hdr_static
            eotfs: list[str] = []
            if hdr.eotf_sdr:
                eotfs.append("SDR")
            if hdr.eotf_hdr:
                eotfs.append("HDR")
            if hdr.eotf_pq:
                eotfs.append("PQ")
            if hdr.eotf_hlg:
                eotfs.append("HLG")
            print(f"  HDR Static EOTF: {', '.join(eotfs)}")
            if hdr.max_luminance is not None:
                print(f"    Max luminance:       {hdr.max_luminance}")
            if hdr.max_frame_avg_luminance is not None:
                print(f"    Max frame avg:       {hdr.max_frame_avg_luminance}")
            if hdr.min_luminance is not None:
                print(f"    Min luminance:       {hdr.min_luminance}")

        # HDR Dynamic
        if cta.hdr_dynamic is not None:
            types = ", ".join(str(t) for t in cta.hdr_dynamic.supported_types)
            print(f"  HDR Dynamic types: {types}")

        # Colorimetry
        if cta.colorimetry is not None:
            col = cta.colorimetry
            caps: list[str] = []
            if col.bt2020_rgb:
                caps.append("BT.2020 RGB")
            if col.bt2020_ycc:
                caps.append("BT.2020 YCC")
            if col.dci_p3:
                caps.append("DCI-P3")
            if caps:
                print(f"  Colorimetry: {', '.join(caps)}")

        # CTA DTDs
        if cta.detailed_timings:
            print("  CTA detailed timings:")
            for dt in cta.detailed_timings:
                print(f"    {_format_dtd_line(dt)}")

    # DisplayID extension
    if edid.displayid is not None:
        did = edid.displayid
        print(f"\nDisplayID v{did.version_major}.{did.version_minor}")

        if did.product_identity is not None:
            pid = did.product_identity
            print(f"  Manufacturer:  {pid.manufacturer}")
            print(f"  Product code:  {pid.product_code}")
            print(f"  Model string:  {pid.model_string}")

        if did.display_params is not None:
            dp = did.display_params
            h_mm = dp.h_image_size_um / 1000
            v_mm = dp.v_image_size_um / 1000
            print(f"  Image size:    {h_mm:.1f}x{v_mm:.1f} mm")
            print(f"  Pixel count:   {dp.h_pixel_count}x{dp.v_pixel_count}")
            if dp.gamma is not None:
                print(f"  Gamma:         {dp.gamma}")
            print(f"  Color depth:   {dp.color_depth}-bit")

        if did.timings:
            print("  Timings:")
            for did_t in did.timings:
                total_h = did_t.h_active + did_t.h_blank
                total_v = did_t.v_active + did_t.v_blank
                refresh = (
                    did_t.pixel_clock_khz * 1000 / (total_h * total_v)
                    if total_h and total_v
                    else 0
                )
                suffix = "i" if did_t.interlaced else ""
                print(f"    {did_t.h_active}x{did_t.v_active}{suffix} @ {refresh:.2f} Hz")

    return 0


def _inspect_json(edid: EdidData) -> int:
    """Output parsed EDID data as JSON to stdout."""
    fields = format_all_fields(edid)
    data: dict[str, str] = {}
    for label, value in fields:
        # Skip section headers (they have empty values)
        if value == "":
            continue
        data[label] = value
    warnings = format_warnings(edid)
    output = {"fields": data, "warnings": warnings}
    print(json.dumps(output, indent=2))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    """Compare two EDID binary files and show field-by-field differences."""
    try:
        edid1 = load_edid_file(args.file1)
    except (OSError, ValueError) as e:
        print(f"Error loading {args.file1}: {e}", file=sys.stderr)
        return 1

    try:
        edid2 = load_edid_file(args.file2)
    except (OSError, ValueError) as e:
        print(f"Error loading {args.file2}: {e}", file=sys.stderr)
        return 1

    fields1 = format_all_fields(edid1)
    fields2 = format_all_fields(edid2)

    # Build ordered dicts, skipping section headers
    dict1: dict[str, str] = {}
    for label, value in fields1:
        if value != "":
            dict1[label] = value
    dict2: dict[str, str] = {}
    for label, value in fields2:
        if value != "":
            dict2[label] = value

    # Collect all keys preserving order
    all_keys: list[str] = list(dict1.keys())
    for k in dict2:
        if k not in dict1:
            all_keys.append(k)

    diffs: list[str] = []
    for key in all_keys:
        old_val = dict1.get(key, "(absent)")
        new_val = dict2.get(key, "(absent)")
        if old_val != new_val:
            diffs.append(f"{key}: {old_val} -> {new_val}")

    if not diffs:
        print("EDIDs are identical")
    else:
        for line in diffs:
            print(line)

    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    """Run EDID health checks and report issues."""
    try:
        with open(args.file, "rb") as f:
            data = f.read()
    except OSError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    issues: list[str] = []

    # Check data length
    if len(data) % BLOCK_SIZE != 0:
        issues.append(f"Data length {len(data)} is not a multiple of {BLOCK_SIZE}")
        # Can't do further block-level checks
        for issue in issues:
            print(issue)
        return 1

    num_blocks = len(data) // BLOCK_SIZE
    if num_blocks < 1:
        issues.append("No blocks found")
        for issue in issues:
            print(issue)
        return 1

    # Base block checksum
    base_block = data[:BLOCK_SIZE]
    if not validate_checksum(base_block):
        issues.append("Base block checksum invalid")

    # Extension block checksums
    for i in range(1, num_blocks):
        ext_block = data[i * BLOCK_SIZE : (i + 1) * BLOCK_SIZE]
        if not validate_checksum(ext_block):
            issues.append(f"Extension block {i} checksum invalid")

    # Parse the EDID for structural checks
    try:
        edid = parse_edid(data)
    except ValueError as e:
        issues.append(f"Parse error: {e}")
        for issue in issues:
            print(issue)
        return 1

    # Extension count matches actual blocks
    actual_extensions = num_blocks - 1
    if edid.base.extension_count != actual_extensions:
        issues.append(
            f"Extension count mismatch: declared {edid.base.extension_count}, "
            f"actual {actual_extensions}"
        )

    # VRR range valid
    if edid.cta is not None and edid.cta.hf_vsdb is not None:
        hf = edid.cta.hf_vsdb
        if hf.vrr_min_hz != 0 and hf.vrr_max_hz != 0 and hf.vrr_min_hz >= hf.vrr_max_hz:
            issues.append(
                f"VRR range invalid: min ({hf.vrr_min_hz}) >= max ({hf.vrr_max_hz})"
            )

    # TMDS consistency (HF-VSDB vs HDMI VSDB)
    # HF-VSDB supersedes HDMI VSDB; flag only when HF-VSDB rate is
    # non-zero yet *lower* than the legacy HDMI VSDB rate (contradictory).
    if edid.cta is not None:
        hf_tmds = None
        hdmi_tmds = None
        if edid.cta.hf_vsdb is not None:
            hf_tmds = edid.cta.hf_vsdb.max_tmds_character_rate_mhz
        if edid.cta.hdmi_vsdb is not None:
            hdmi_tmds = edid.cta.hdmi_vsdb.max_tmds_clock_mhz
        if (
            hf_tmds is not None
            and hdmi_tmds is not None
            and hf_tmds != 0
            and hdmi_tmds != 0
            and hf_tmds < hdmi_tmds
        ):
            issues.append(
                f"TMDS rate inconsistency: HF-VSDB={hf_tmds} MHz < "
                f"HDMI VSDB={hdmi_tmds} MHz"
            )

    # All DTD pixel clocks non-zero
    for i, dt in enumerate(edid.base.detailed_timings, 1):
        if dt.pixel_clock_khz == 0:
            issues.append(f"Base DTD {i} has zero pixel clock")
    if edid.cta is not None:
        for i, dt in enumerate(edid.cta.detailed_timings, 1):
            if dt.pixel_clock_khz == 0:
                issues.append(f"CTA DTD {i} has zero pixel clock")

    if not issues:
        print("PASS")
        return 0
    else:
        for issue in issues:
            print(issue)
        return 1


def _build_change_summary(
    args: argparse.Namespace,
    original: EdidData,
    modified: EdidData,
) -> str:
    """Build a human-readable summary of changes between original and modified EDID."""
    lines: list[str] = []
    lines.append(f"Input file:  {args.file}")
    lines.append(f"Output file: {args.output}")
    lines.append("Changes:")

    has_changes = False

    # Compare base block fields
    ob = original.base
    mb = modified.base
    if ob.manufacturer_id != mb.manufacturer_id:
        lines.append(f"  Manufacturer ID: {ob.manufacturer_id} → {mb.manufacturer_id}")
        has_changes = True
    if ob.model_code != mb.model_code:
        lines.append(f"  Model code: {ob.model_code} → {mb.model_code}")
        has_changes = True
    if ob.serial_number != mb.serial_number:
        lines.append(f"  Serial number: {ob.serial_number} → {mb.serial_number}")
        has_changes = True
    if ob.features is not None and mb.features is not None:
        of = ob.features
        mf = mb.features
        if of.screen_width_cm != mf.screen_width_cm:
            lines.append(
                f"  Screen width: {of.screen_width_cm} cm → {mf.screen_width_cm} cm"
            )
            has_changes = True
        if of.screen_height_cm != mf.screen_height_cm:
            lines.append(
                f"  Screen height: {of.screen_height_cm} cm → {mf.screen_height_cm} cm"
            )
            has_changes = True
        if of.gamma != mf.gamma:
            lines.append(f"  Gamma: {of.gamma} → {mf.gamma}")
            has_changes = True

    # Compare monitor name
    orig_name = _extract_monitor_name(original)
    mod_name = _extract_monitor_name(modified)
    if orig_name != mod_name:
        lines.append(f"  Monitor name: {orig_name!r} → {mod_name!r}")
        has_changes = True

    # Compare base DTD count
    orig_base_dtds = len(ob.detailed_timings)
    mod_base_dtds = len(mb.detailed_timings)
    if orig_base_dtds != mod_base_dtds:
        lines.append(f"  Base DTDs: {orig_base_dtds} → {mod_base_dtds}")
        has_changes = True

    # Compare HF-VSDB fields if present
    if original.cta is not None and original.cta.hf_vsdb is not None:
        orig_hf = original.cta.hf_vsdb
        mod_hf = modified.cta.hf_vsdb if modified.cta is not None else None
        if mod_hf is not None and orig_hf.max_frl_rate != mod_hf.max_frl_rate:
            lines.append(
                f"  FRL rate: {orig_hf.max_frl_rate} → {mod_hf.max_frl_rate}"
            )
            has_changes = True
        if mod_hf is not None and (
            orig_hf.vrr_min_hz != mod_hf.vrr_min_hz
            or orig_hf.vrr_max_hz != mod_hf.vrr_max_hz
        ):
            lines.append(
                f"  VRR range: {orig_hf.vrr_min_hz}-{orig_hf.vrr_max_hz} Hz"
                f" → {mod_hf.vrr_min_hz}-{mod_hf.vrr_max_hz} Hz"
            )
            has_changes = True
        if mod_hf is not None and orig_hf.dsc_1p2 != mod_hf.dsc_1p2:
            orig_dsc = "yes" if orig_hf.dsc_1p2 else "no"
            mod_dsc = "yes" if mod_hf.dsc_1p2 else "no"
            lines.append(f"  DSC 1.2: {orig_dsc} → {mod_dsc}")
            has_changes = True
        if (mod_hf is not None
                and orig_hf.max_tmds_character_rate_mhz
                != mod_hf.max_tmds_character_rate_mhz):
            lines.append(
                f"  TMDS rate: {orig_hf.max_tmds_character_rate_mhz} MHz"
                f" → {mod_hf.max_tmds_character_rate_mhz} MHz"
            )
            has_changes = True
        if mod_hf is not None and getattr(orig_hf, 'allm', None) != getattr(mod_hf, 'allm', None):
            lines.append(f"  ALLM: {getattr(orig_hf, 'allm', '?')} → {getattr(mod_hf, 'allm', '?')}")
            has_changes = True

    # Compare HDMI VSDB fields
    if original.cta is not None and original.cta.hdmi_vsdb is not None:
        orig_hdmi = original.cta.hdmi_vsdb
        mod_hdmi = modified.cta.hdmi_vsdb if modified.cta is not None else None
        if mod_hdmi is not None and orig_hdmi.max_tmds_clock_mhz != mod_hdmi.max_tmds_clock_mhz:
            lines.append(
                f"  HDMI TMDS clock: {orig_hdmi.max_tmds_clock_mhz} MHz"
                f" → {mod_hdmi.max_tmds_clock_mhz} MHz"
            )
            has_changes = True

    # Compare CTA audio data block
    if original.cta is not None and modified.cta is not None:
        orig_audio = original.cta.audio_data_block or []
        mod_audio = modified.cta.audio_data_block or []
        if len(orig_audio) != len(mod_audio):
            lines.append(f"  Audio formats: {len(orig_audio)} → {len(mod_audio)}")
            has_changes = True

    # Compare CTA DTDs
    if original.cta is not None and modified.cta is not None:
        orig_cta_dtds = len(original.cta.detailed_timings)
        mod_cta_dtds = len(modified.cta.detailed_timings)
        if orig_cta_dtds != mod_cta_dtds:
            lines.append(f"  CTA DTDs: {orig_cta_dtds} → {mod_cta_dtds}")
            has_changes = True

    # Generic raw comparison as fallback
    if not has_changes and original.raw != modified.raw:
        lines.append("  (binary changes detected)")
        has_changes = True

    if not has_changes:
        lines.append("  (none)")

    return "\n".join(lines)


def _extract_monitor_name(edid: EdidData) -> str | None:
    """Extract monitor name from base block descriptor."""
    raw = edid.base.raw
    for i in range(4):
        offset = 54 + i * 18
        if raw[offset] == 0 and raw[offset + 1] == 0 and raw[offset + 3] == 0xFC:
            name_bytes = raw[offset + 5 : offset + 18]
            name = name_bytes.split(b"\n")[0].decode("ascii", errors="replace").strip()
            return name
    return None


def _parse_key_value_pairs(items: list[str]) -> dict[str, str]:
    """Parse a list of KEY=VAL strings into a dict."""
    result: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"Expected KEY=VALUE format, got {item!r}")
        k, v = item.split("=", 1)
        result[k] = v
    return result


def _bool_val(s: str) -> bool:
    """Parse 'on'/'off' string to bool."""
    if s.lower() == "on":
        return True
    elif s.lower() == "off":
        return False
    raise ValueError(f"Expected 'on' or 'off', got {s!r}")


def _parse_resolution_spec(spec: str) -> tuple[int, int, float]:
    """Parse 'WIDTHxHEIGHT@REFRESH' into (width, height, refresh_hz)."""
    import re
    m = re.match(r"^(\d+)x(\d+)@([\d.]+)$", spec)
    if not m:
        raise ValueError(
            f"Resolution must be WIDTHxHEIGHT@REFRESH (e.g. 1920x1080@60), got {spec!r}"
        )
    return int(m.group(1)), int(m.group(2)), float(m.group(3))


def cmd_modify(args: argparse.Namespace) -> int:
    """Modify EDID parameters and write to output file."""
    try:
        edid = load_edid_file(args.file)
    except (OSError, ValueError) as e:
        print(f"Error loading EDID: {e}", file=sys.stderr)
        return 1

    original = edid
    modified = edid

    # --- Base block modifiers ---

    if getattr(args, "manufacturer_id", None) is not None:
        try:
            modified = set_manufacturer_id(modified, args.manufacturer_id)
        except ValueError as e:
            print(f"Error modifying manufacturer ID: {e}", file=sys.stderr)
            return 1

    if getattr(args, "model_code", None) is not None:
        try:
            modified = set_model_code(modified, args.model_code)
        except ValueError as e:
            print(f"Error modifying model code: {e}", file=sys.stderr)
            return 1

    if getattr(args, "serial", None) is not None:
        try:
            modified = set_serial_number(modified, args.serial)
        except ValueError as e:
            print(f"Error modifying serial number: {e}", file=sys.stderr)
            return 1

    if getattr(args, "monitor_name", None) is not None:
        try:
            modified = set_monitor_name(modified, args.monitor_name)
        except ValueError as e:
            print(f"Error modifying monitor name: {e}", file=sys.stderr)
            return 1

    if (getattr(args, "screen_width", None) is not None
            or getattr(args, "screen_height", None) is not None
            or getattr(args, "gamma", None) is not None):
        try:
            modified = set_base_features(
                modified,
                screen_width_cm=getattr(args, "screen_width", None),
                screen_height_cm=getattr(args, "screen_height", None),
                gamma=getattr(args, "gamma", None),
            )
        except ValueError as e:
            print(f"Error modifying base features: {e}", file=sys.stderr)
            return 1

    # --- HDMI HF-VSDB modifiers ---

    if args.frl_rate is not None:
        try:
            modified = set_max_frl_rate(modified, args.frl_rate)
        except ValueError as e:
            print(f"Error modifying FRL rate: {e}", file=sys.stderr)
            return 1

    if args.vrr_min is not None or args.vrr_max is not None:
        if modified.cta is None or modified.cta.hf_vsdb is None:
            print("Error: VRR requires HF-VSDB in EDID", file=sys.stderr)
            return 1
        min_hz = args.vrr_min if args.vrr_min is not None else modified.cta.hf_vsdb.vrr_min_hz
        max_hz = args.vrr_max if args.vrr_max is not None else modified.cta.hf_vsdb.vrr_max_hz
        try:
            modified = set_vrr_range(modified, min_hz, max_hz)
        except ValueError as e:
            print(f"Error modifying VRR range: {e}", file=sys.stderr)
            return 1

    if args.dsc is not None:
        try:
            modified = set_dsc_1p2(modified, args.dsc == "on")
        except ValueError as e:
            print(f"Error modifying DSC: {e}", file=sys.stderr)
            return 1

    if args.tmds_rate is not None:
        try:
            modified = set_max_tmds_character_rate(modified, args.tmds_rate)
        except ValueError as e:
            print(f"Error modifying TMDS rate: {e}", file=sys.stderr)
            return 1

    if getattr(args, "allm", None) is not None:
        try:
            modified = set_allm(modified, args.allm == "on")
        except ValueError as e:
            print(f"Error modifying ALLM: {e}", file=sys.stderr)
            return 1

    if getattr(args, "fapa", None) is not None:
        try:
            modified = set_fapa(modified, args.fapa == "on")
        except ValueError as e:
            print(f"Error modifying FAPA: {e}", file=sys.stderr)
            return 1

    if getattr(args, "dsc_max_slices", None) is not None:
        try:
            modified = set_dsc_max_slices(modified, args.dsc_max_slices)
        except ValueError as e:
            print(f"Error modifying DSC max slices: {e}", file=sys.stderr)
            return 1

    if getattr(args, "dsc_max_chunk", None) is not None:
        try:
            modified = set_dsc_max_chunk_bytes(modified, args.dsc_max_chunk)
        except ValueError as e:
            print(f"Error modifying DSC max chunk: {e}", file=sys.stderr)
            return 1

    if getattr(args, "dsc_frl_rate", None) is not None:
        try:
            modified = set_dsc_frl_rate(modified, args.dsc_frl_rate)
        except ValueError as e:
            print(f"Error modifying DSC FRL rate: {e}", file=sys.stderr)
            return 1

    # --- HDMI VSDB (1.4) modifiers ---

    if getattr(args, "hdmi_address", None) is not None:
        try:
            modified = set_hdmi_physical_address(modified, args.hdmi_address)
        except ValueError as e:
            print(f"Error modifying HDMI address: {e}", file=sys.stderr)
            return 1

    if getattr(args, "hdmi_deep_color", None):
        try:
            kv = _parse_key_value_pairs(args.hdmi_deep_color)
            modified = set_hdmi_deep_color(
                modified,
                dc_30bit=_bool_val(kv["dc_30"]) if "dc_30" in kv else None,
                dc_36bit=_bool_val(kv["dc_36"]) if "dc_36" in kv else None,
                dc_48bit=_bool_val(kv["dc_48"]) if "dc_48" in kv else None,
                dc_y444=_bool_val(kv["dc_y444"]) if "dc_y444" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying HDMI deep color: {e}", file=sys.stderr)
            return 1

    if getattr(args, "hdmi_tmds_clock", None) is not None:
        try:
            modified = set_hdmi_tmds_clock(modified, args.hdmi_tmds_clock)
        except ValueError as e:
            print(f"Error modifying HDMI TMDS clock: {e}", file=sys.stderr)
            return 1

    if getattr(args, "hdmi_content_type", None):
        try:
            kv = _parse_key_value_pairs(args.hdmi_content_type)
            modified = set_hdmi_content_types(
                modified,
                graphics=_bool_val(kv["graphics"]) if "graphics" in kv else None,
                photo=_bool_val(kv["photo"]) if "photo" in kv else None,
                cinema=_bool_val(kv["cinema"]) if "cinema" in kv else None,
                game=_bool_val(kv["game"]) if "game" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying HDMI content types: {e}", file=sys.stderr)
            return 1

    # --- CTA modifiers ---

    if getattr(args, "add_audio", None) is not None:
        try:
            # add_audio is [FORMAT, CHANNELS, RATES]
            format_code = int(args.add_audio[0])
            channels = int(args.add_audio[1])
            rates = [int(r) for r in args.add_audio[2].split(",")]
            modified = add_audio_format(
                modified,
                format_code,
                channels,
                rates,
                max_bitrate_kbps=getattr(args, "bitrate", None),
                bit_depths=(
                    [int(b) for b in args.bit_depths.split(",")]
                    if getattr(args, "bit_depths", None) is not None
                    else None
                ),
            )
        except ValueError as e:
            print(f"Error adding audio format: {e}", file=sys.stderr)
            return 1

    if getattr(args, "remove_audio", None) is not None:
        try:
            modified = remove_audio_format(modified, args.remove_audio)
        except ValueError as e:
            print(f"Error removing audio format: {e}", file=sys.stderr)
            return 1

    if getattr(args, "video_capability", None):
        try:
            kv = _parse_key_value_pairs(args.video_capability)
            modified = set_video_capability(
                modified,
                ce_overunderscan=int(kv["ce"]) if "ce" in kv else None,
                it_overunderscan=int(kv["it"]) if "it" in kv else None,
                pt_overunderscan=int(kv["pt"]) if "pt" in kv else None,
                qs=_bool_val(kv["qs"]) if "qs" in kv else None,
                qy=_bool_val(kv["qy"]) if "qy" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying video capability: {e}", file=sys.stderr)
            return 1

    if getattr(args, "hdr_eotf", None):
        try:
            kv = _parse_key_value_pairs(args.hdr_eotf)
            modified = set_hdr_static(
                modified,
                eotf_sdr=_bool_val(kv["sdr"]) if "sdr" in kv else None,
                eotf_hdr=_bool_val(kv["hdr"]) if "hdr" in kv else None,
                eotf_pq=_bool_val(kv["pq"]) if "pq" in kv else None,
                eotf_hlg=_bool_val(kv["hlg"]) if "hlg" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying HDR EOTF: {e}", file=sys.stderr)
            return 1

    if getattr(args, "colorimetry", None):
        try:
            kv = _parse_key_value_pairs(args.colorimetry)
            modified = set_colorimetry(
                modified,
                bt2020_rgb=_bool_val(kv["bt2020_rgb"]) if "bt2020_rgb" in kv else None,
                bt2020_ycc=_bool_val(kv["bt2020_ycc"]) if "bt2020_ycc" in kv else None,
                dci_p3=_bool_val(kv["dci_p3"]) if "dci_p3" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying colorimetry: {e}", file=sys.stderr)
            return 1

    if getattr(args, "speaker", None):
        try:
            kv = _parse_key_value_pairs(args.speaker)
            modified = set_speaker_allocation(
                modified,
                fl_fr=_bool_val(kv["fl_fr"]) if "fl_fr" in kv else None,
                lfe=_bool_val(kv["lfe"]) if "lfe" in kv else None,
                fc=_bool_val(kv["fc"]) if "fc" in kv else None,
                bl_br=_bool_val(kv["bl_br"]) if "bl_br" in kv else None,
                bc=_bool_val(kv["bc"]) if "bc" in kv else None,
                flc_frc=_bool_val(kv["flc_frc"]) if "flc_frc" in kv else None,
                rlc_rrc=_bool_val(kv["rlc_rrc"]) if "rlc_rrc" in kv else None,
            )
        except (ValueError, KeyError) as e:
            print(f"Error modifying speaker allocation: {e}", file=sys.stderr)
            return 1

    # --- DTD modifiers ---

    if getattr(args, "add_resolution", None) is not None:
        try:
            width, height, refresh = _parse_resolution_spec(args.add_resolution)
            method = getattr(args, "method", "cvt-rb2") or "cvt-rb2"
            target = getattr(args, "target", "base") or "base"
            modified = add_resolution_preset(
                modified, width, height, refresh,
                method=method, target=target,
            )
        except ValueError as e:
            print(f"Error adding resolution: {e}", file=sys.stderr)
            return 1

    if getattr(args, "remove_dtd", None) is not None:
        try:
            target = getattr(args, "target", "base") or "base"
            modified = remove_detailed_timing(modified, args.remove_dtd, target=target)
        except ValueError as e:
            print(f"Error removing DTD: {e}", file=sys.stderr)
            return 1

    summary = _build_change_summary(args, original, modified)

    # --dry-run always wins: print summary and exit without writing
    if args.dry_run:
        print(summary)
        return 0

    # Without --confirm, show summary and error
    if not args.confirm:
        print(summary)
        print(
            "Use --confirm to write changes or --dry-run to preview.",
            file=sys.stderr,
        )
        return 1

    # --confirm: optionally back up, then write the file
    if args.backup:
        connector_name = Path(args.file).stem
        try:
            with open(args.file, "rb") as f:
                original_data = f.read()
            bp = create_backup(original_data, connector_name)
            print(f"Backup saved to {bp}")
        except OSError as e:
            print(f"Error creating backup: {e}", file=sys.stderr)
            return 1

    output_data = serialize(modified)

    try:
        with open(args.output, "wb") as f:
            f.write(output_data)
        print(f"Written {len(output_data)} bytes to {args.output}")
    except OSError as e:
        print(f"Error writing output: {e}", file=sys.stderr)
        return 1

    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    """Restore an EDID backup to an output file."""
    if not args.confirm:
        print(
            "Use --confirm to write the restored backup.",
            file=sys.stderr,
        )
        return 1

    try:
        data = restore_backup(args.backup_file)
    except (OSError, ValueError) as e:
        print(f"Error restoring backup: {e}", file=sys.stderr)
        return 1

    try:
        with open(args.output, "wb") as f:
            f.write(data)
        print(f"Restored {len(data)} bytes to {args.output}")
    except OSError as e:
        print(f"Error writing output: {e}", file=sys.stderr)
        return 1

    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List available DRM connectors."""
    connectors = list_drm_connectors()
    for name in connectors:
        print(name)
    return 0


def cmd_read(args: argparse.Namespace) -> int:
    """Read EDID from a DRM connector and write to a file."""
    if not args.confirm:
        print("Error: --confirm is required to write output file.", file=sys.stderr)
        return 1

    try:
        data = read_edid_from_drm(args.connector)
    except (ValueError, FileNotFoundError) as e:
        print(f"Error reading EDID: {e}", file=sys.stderr)
        return 1

    try:
        with open(args.output, "wb") as f:
            f.write(data)
        print(f"Written {len(data)} bytes to {args.output}")
    except OSError as e:
        print(f"Error writing output: {e}", file=sys.stderr)
        return 1

    return 0


def cmd_write(args: argparse.Namespace) -> int:
    """Write EDID from a file to a DRM connector."""
    if not args.confirm:
        print("Error: --confirm is required to write to hardware.", file=sys.stderr)
        return 1

    try:
        with open(args.input, "rb") as f:
            data = f.read()
    except OSError as e:
        print(f"Error reading input file: {e}", file=sys.stderr)
        return 1

    backup_dir: str | None = "~/.edid-wizard/backups/" if args.backup else None

    try:
        write_edid_to_drm(args.connector, data, confirm=True, backup_dir=backup_dir)
        print(f"Written {len(data)} bytes to connector {args.connector}")
    except (ValueError, FileNotFoundError, OSError) as e:
        print(f"Error writing EDID: {e}", file=sys.stderr)
        return 1

    return 0


def _format_frl_rate(rate: int) -> str:
    """Convert encoded FRL rate to human-readable string."""
    frl_table = {
        0: "-",
        1: "3G3L",
        2: "6G3L",
        3: "6G4L",
        4: "8G4L",
        5: "10G4L",
        6: "12G4L",
    }
    return frl_table.get(rate, str(rate))


def _format_hdmi_version(edid: EdidData) -> str:
    """Determine HDMI version string from parsed EDID."""
    if edid.cta is None:
        return "-"
    if edid.cta.hf_vsdb is not None:
        return "2.1"
    if edid.cta.hdmi_vsdb is not None:
        return "1.4"
    return "-"


def _format_vrr(edid: EdidData) -> str:
    """Format VRR range from parsed EDID."""
    if edid.cta is None or edid.cta.hf_vsdb is None:
        return "-"
    hf = edid.cta.hf_vsdb
    if hf.vrr_min_hz == 0 and hf.vrr_max_hz == 0:
        return "-"
    return f"{hf.vrr_min_hz}-{hf.vrr_max_hz} Hz"


def _format_dsc(edid: EdidData) -> str:
    """Format DSC support from parsed EDID."""
    if edid.cta is None or edid.cta.hf_vsdb is None:
        return "-"
    return "Yes" if edid.cta.hf_vsdb.dsc_1p2 else "No"


def cmd_read_all(args: argparse.Namespace) -> int:
    """Read EDID from all connected displays."""
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids = read_all_edids(drm_base=drm_base)

    if not edids:
        print("No connectors with EDID data found.")
        return 0

    fmt = getattr(args, "format", "summary")

    if fmt == "binary":
        output_dir = Path(args.output_dir) if args.output_dir else Path(".")
        output_dir.mkdir(parents=True, exist_ok=True)
        for connector, data in sorted(edids.items()):
            out_file = output_dir / f"{connector}.bin"
            out_file.write_bytes(data)
            print(f"Saved {len(data)} bytes to {out_file}")
        return 0

    if fmt == "hex":
        for connector, data in sorted(edids.items()):
            print(f"--- {connector} ({len(data)} bytes) ---")
            print(data.hex())
        return 0

    # summary (default)
    for connector, data in sorted(edids.items()):
        print(f"--- {connector} ---")
        try:
            edid = parse_edid(data)
            print(f"  Manufacturer: {edid.base.manufacturer_id}")
            print(f"  Model:        {edid.base.model_code}")
            if edid.cta is not None and edid.cta.hf_vsdb is not None:
                hf = edid.cta.hf_vsdb
                print("  HDMI:         2.1")
                print(f"  FRL:          {_format_frl_rate(hf.max_frl_rate)}")
                print(f"  VRR:          {_format_vrr(edid)}")
                print(f"  DSC:          {_format_dsc(edid)}")
            elif edid.cta is not None and edid.cta.hdmi_vsdb is not None:
                print("  HDMI:         1.4")
        except ValueError as e:
            print(f"  (parse error: {e})")
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    """Launch the web-based GUI."""
    import webbrowser

    from .web.app import create_app

    app = create_app()
    webbrowser.open("http://localhost:5000")
    app.run(host="127.0.0.1", port=5000, debug=False)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Show a status table of all connectors with key EDID info."""
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids = read_all_edids(drm_base=drm_base)

    if not edids:
        print("No connectors with EDID data found.")
        return 0

    # Build rows
    headers = ["Connector", "Manufacturer", "Model", "HDMI", "FRL", "VRR", "DSC"]
    rows: list[list[str]] = []
    for connector, data in sorted(edids.items()):
        try:
            edid = parse_edid(data)
            frl = "-"
            if edid.cta is not None and edid.cta.hf_vsdb is not None:
                frl = _format_frl_rate(edid.cta.hf_vsdb.max_frl_rate)
            rows.append([
                connector,
                edid.base.manufacturer_id,
                str(edid.base.model_code),
                _format_hdmi_version(edid),
                frl,
                _format_vrr(edid),
                _format_dsc(edid),
            ])
        except ValueError:
            rows.append([connector, "?", "?", "?", "?", "?", "?"])

    # Calculate column widths
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    # Print table
    header_line = " | ".join(h.ljust(widths[i]) for i, h in enumerate(headers))
    print(header_line)
    sep_line = "-+-".join("-" * widths[i] for i in range(len(headers)))
    print(sep_line)
    for row in rows:
        print(" | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))

    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build and return the argument parser."""
    p = argparse.ArgumentParser(
        prog="edid-wizard",
        description="EDID inspection and modification tool",
    )
    subparsers = p.add_subparsers(dest="command", required=True)

    inspect_p = subparsers.add_parser("inspect", help="Inspect an EDID binary file")
    inspect_p.add_argument("file", help="Path to EDID binary file")
    inspect_p.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )

    modify_p = subparsers.add_parser("modify", help="Modify EDID parameters")
    modify_p.add_argument("file", help="Path to input EDID binary file")
    modify_p.add_argument("--output", "-o", required=True, help="Path to output file")

    # Base block args
    modify_p.add_argument(
        "--manufacturer-id", type=str, default=None, metavar="STR",
        help="Set manufacturer ID (3 uppercase letters, e.g. SAM)",
    )
    modify_p.add_argument(
        "--model-code", type=int, default=None, metavar="N",
        help="Set model code (0-65535)",
    )
    modify_p.add_argument(
        "--serial", type=int, default=None, metavar="N",
        help="Set serial number (0-4294967295)",
    )
    modify_p.add_argument(
        "--monitor-name", type=str, default=None, metavar="STR",
        help="Set monitor name (1-13 ASCII characters)",
    )
    modify_p.add_argument(
        "--screen-width", type=int, default=None, metavar="CM",
        help="Set screen width in cm (0-255)",
    )
    modify_p.add_argument(
        "--screen-height", type=int, default=None, metavar="CM",
        help="Set screen height in cm (0-255)",
    )
    modify_p.add_argument(
        "--gamma", type=float, default=None, metavar="F",
        help="Set gamma value (1.0-3.54)",
    )

    # HDMI HF-VSDB args
    modify_p.add_argument(
        "--frl-rate",
        type=int,
        default=None,
        metavar="N",
        help="Set Max FRL Rate (0-6 encoded value)",
    )
    modify_p.add_argument(
        "--vrr-min", type=int, default=None, metavar="HZ",
        help="Set VRR minimum rate (0-63 Hz)",
    )
    modify_p.add_argument(
        "--vrr-max", type=int, default=None, metavar="HZ",
        help="Set VRR maximum rate (0-1023 Hz)",
    )
    modify_p.add_argument(
        "--dsc", choices=["on", "off"], default=None,
        help="Enable or disable DSC 1.2 support",
    )
    modify_p.add_argument(
        "--tmds-rate", type=int, default=None, metavar="MHZ",
        help="Set Max TMDS Character Rate (must be multiple of 5, 0-1275 MHz)",
    )
    modify_p.add_argument(
        "--allm", choices=["on", "off"], default=None,
        help="Enable or disable Auto Low Latency Mode (ALLM)",
    )
    modify_p.add_argument(
        "--fapa", choices=["on", "off"], default=None,
        help="Enable or disable Fixed Audio Port Allocation (FAPA)",
    )
    modify_p.add_argument(
        "--dsc-max-slices", type=int, default=None, metavar="N",
        help="Set DSC max slices (0-7)",
    )
    modify_p.add_argument(
        "--dsc-max-chunk", type=int, default=None, metavar="N",
        help="Set DSC max chunk bytes (0-63)",
    )
    modify_p.add_argument(
        "--dsc-frl-rate", type=int, default=None, metavar="N",
        help="Set DSC-specific FRL rate (0-6)",
    )

    # HDMI VSDB (1.4) args
    modify_p.add_argument(
        "--hdmi-address", type=str, default=None, metavar="X.Y.Z.W",
        help="Set HDMI physical address (e.g. 1.0.0.0)",
    )
    modify_p.add_argument(
        "--hdmi-deep-color", nargs="+", default=None, metavar="KEY=VAL",
        help="Set HDMI deep color flags (dc_30=on, dc_36=off, dc_48=on, dc_y444=off)",
    )
    modify_p.add_argument(
        "--hdmi-tmds-clock", type=int, default=None, metavar="MHZ",
        help="Set HDMI VSDB max TMDS clock (multiple of 5, 0-1275 MHz)",
    )
    modify_p.add_argument(
        "--hdmi-content-type", nargs="+", default=None, metavar="KEY=VAL",
        help="Set HDMI content type flags (graphics=on, photo=off, cinema=on, game=off)",
    )

    # CTA args
    modify_p.add_argument(
        "--add-audio", nargs=3, default=None, metavar=("FORMAT", "CHANNELS", "RATES"),
        help="Add audio format: FORMAT (1-15) CHANNELS (1-8) RATES (comma-separated kHz)",
    )
    modify_p.add_argument(
        "--bitrate", type=int, default=None, metavar="KBPS",
        help="Max bitrate for compressed audio (used with --add-audio)",
    )
    modify_p.add_argument(
        "--bit-depths", type=str, default=None, metavar="DEPTHS",
        help="Bit depths for LPCM (comma-separated: 16,20,24; used with --add-audio)",
    )
    modify_p.add_argument(
        "--remove-audio", type=int, default=None, metavar="INDEX",
        help="Remove audio format at index from Audio Data Block",
    )
    modify_p.add_argument(
        "--video-capability", nargs="+", default=None, metavar="KEY=VAL",
        help="Set video capability (ce=0, it=1, pt=2, qs=on, qy=off)",
    )
    modify_p.add_argument(
        "--hdr-eotf", nargs="+", default=None, metavar="KEY=VAL",
        help="Set HDR EOTF flags (sdr=on, hdr=off, pq=on, hlg=off)",
    )
    modify_p.add_argument(
        "--colorimetry", nargs="+", default=None, metavar="KEY=VAL",
        help="Set colorimetry flags (bt2020_rgb=on, bt2020_ycc=off, dci_p3=on)",
    )
    modify_p.add_argument(
        "--speaker", nargs="+", default=None, metavar="KEY=VAL",
        help="Set speaker allocation (fl_fr=on, lfe=on, fc=off, bl_br=on, bc=off, flc_frc=off, rlc_rrc=off)",
    )

    # DTD args
    modify_p.add_argument(
        "--add-resolution", type=str, default=None, metavar="WxH@R",
        help="Add resolution preset (e.g. 1920x1080@60)",
    )
    modify_p.add_argument(
        "--method", type=str, default=None,
        choices=["cvt", "cvt-rb", "cvt-rb2", "gtf"],
        help="Timing calculation method for --add-resolution (default: cvt-rb2)",
    )
    modify_p.add_argument(
        "--remove-dtd", type=int, default=None, metavar="INDEX",
        help="Remove detailed timing descriptor at index",
    )
    modify_p.add_argument(
        "--target", type=str, default=None, choices=["base", "cta"],
        help="Target block for --add-resolution / --remove-dtd (default: base)",
    )

    # Safety flags
    modify_p.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview changes without writing any file",
    )
    modify_p.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help="Confirm and write changes to the output file",
    )
    modify_p.add_argument(
        "--backup",
        action="store_true",
        default=False,
        help="Back up input EDID before writing (requires --confirm)",
    )

    restore_p = subparsers.add_parser("restore", help="Restore an EDID backup")
    restore_p.add_argument("backup_file", help="Path to backup file")
    restore_p.add_argument("--output", "-o", required=True, help="Path to output file")
    restore_p.add_argument(
        "--confirm",
        action="store_true",
        default=False,
        help="Confirm and write the restored backup",
    )

    subparsers.add_parser("list", help="List available DRM connectors")

    read_p = subparsers.add_parser("read", help="Read EDID from a DRM connector")
    read_p.add_argument("connector", help="DRM connector name (e.g. card0-HDMI-A-1)")
    read_p.add_argument("--output", "-o", required=True, help="Path to output file")
    read_p.add_argument("--confirm", action="store_true", help="Confirm write to file")

    write_p = subparsers.add_parser("write", help="Write EDID to a DRM connector")
    write_p.add_argument("connector", help="DRM connector name (e.g. card0-HDMI-A-1)")
    write_p.add_argument("input", help="Path to input EDID binary file")
    write_p.add_argument("--confirm", action="store_true", help="Confirm write to hardware")
    write_p.add_argument(
        "--backup", action="store_true", default=False,
        help="Backup existing EDID before writing",
    )

    read_all_p = subparsers.add_parser("read-all", help="Read EDID from all connected displays")
    read_all_p.add_argument(
        "-o", "--output-dir",
        default=None,
        help="Output directory for binary files (used with --format binary)",
    )
    read_all_p.add_argument(
        "--format",
        choices=["binary", "hex", "summary"],
        default="summary",
        help="Output format (default: summary)",
    )

    subparsers.add_parser("status", help="Show status table of all connectors")

    diff_p = subparsers.add_parser("diff", help="Compare two EDID binary files")
    diff_p.add_argument("file1", help="Path to first EDID binary file")
    diff_p.add_argument("file2", help="Path to second EDID binary file")

    validate_p = subparsers.add_parser("validate", help="Validate EDID health")
    validate_p.add_argument("file", help="Path to EDID binary file")

    subparsers.add_parser("gui", help="Launch the web-based GUI")

    return p


def main() -> int:
    """CLI entry point."""
    p = build_parser()
    args = p.parse_args()

    if args.command == "inspect":
        return cmd_inspect(args)
    elif args.command == "modify":
        return cmd_modify(args)
    elif args.command == "restore":
        return cmd_restore(args)
    elif args.command == "list":
        return cmd_list(args)
    elif args.command == "read":
        return cmd_read(args)
    elif args.command == "write":
        return cmd_write(args)
    elif args.command == "read-all":
        return cmd_read_all(args)
    elif args.command == "status":
        return cmd_status(args)
    elif args.command == "diff":
        return cmd_diff(args)
    elif args.command == "validate":
        return cmd_validate(args)
    elif args.command == "gui":
        return cmd_gui(args)
    else:
        p.print_help()
        return 1


if __name__ == "__main__":
    sys.exit(main())
