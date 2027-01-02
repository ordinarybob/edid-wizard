"""EDID Wizard command entry point. Web dependencies are loaded only for the GUI."""

from __future__ import annotations

import argparse
import io
import logging
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TextIO, cast
from urllib.parse import quote

from . import _live_guard, _watchdog, editor, validation
from . import system as _system
from ._atomic import atomic_write
from ._cli_args import build_parser
from ._cli_common import EX_DATAERR as EX_DATAERR
from ._cli_common import EX_GENERIC, EX_OK, UsageError, _emit_cli_error, command, emit, json_requested, logger
from ._cli_common import EX_IOERR as EX_IOERR
from ._cli_common import EX_NOPERM as EX_NOPERM
from ._cli_common import EX_USAGE as EX_USAGE
from ._cli_files import _build_change_summary as _build_change_summary
from ._cli_files import (
    cmd_backups,
    cmd_catalog,
    cmd_convert,
    cmd_diff,
    cmd_modify,
    cmd_repair,
    cmd_restore,
    cmd_validate,
    load_document,
    new_path,
    print_profiles,
)
from ._cli_linux import (
    cmd_clear_override,
    cmd_diagnose,
    cmd_install_polkit,
    cmd_override_status,
    cmd_read,
    cmd_reprobe,
    cmd_restore_override,
    cmd_signal,
    cmd_uninstall_polkit,
    cmd_write,
    cmd_write_group,
)
from ._cli_model import cmd_export_model, cmd_model
from ._cli_persist import (
    cmd_confirm,
    cmd_grace_deadline,
    cmd_grace_revert,
    cmd_persist,
    cmd_persist_group,
    cmd_persist_status,
    cmd_rehearse_recovery,
    cmd_reset_all,
    cmd_retry_service_reload,
    cmd_unpersist,
    cmd_unpersist_group,
    cmd_verify,
)
from ._logging import apply_log_format
from ._naming import extract_connector_suffix, validate_connector
from ._subprocess import find_executable
from .format import (
    cta_record_summary,
    displayid_adaptive_rates,
    format_all_fields,
    format_audio_block,
    format_colorimetry,
    format_dtd_line,
    format_frl_summary,
    format_hdr,
    format_mode_line,
    format_model_code,
    format_speaker_allocation,
    format_warnings,
)
from .layout import collections
from .modifier._adaptive import drm_vrr_range
from .modifier.dispatch import _kv_to_kwargs as _kv_to_kwargs
from .modifier.hdmi import _is_forum
from .parser import DisplayIdBlock, EdidData, HfVsdb, parse_edid
from .parser.cta import HF_FLAGS, _parse_hf_vsdb, resolve_vic
from .signals import inventory
from .system import connector_connected, list_drm_connectors, read_all_edids, read_edid_from_drm, scan_all_edids

_format_dtd_line = format_dtd_line
_NO_JSON_COMMANDS = frozenset({
    "gui", "grace-revert", "_trial-watchdog", "_live-udev-guard", "_grace-deadline",
})
_ASCII_TRANSLITERATIONS = str.maketrans({
    "×": "x",
    "·": "|",
    "→": "->",
    "—": "--",
    "µ": "u",
    "²": "^2",
})


class _TransliteratingStream:
    """Transliterate common Unicode punctuation/units on non-UTF-8 stdout streams."""

    def __init__(self, wrapped: io.TextIOWrapper) -> None:
        self._wrapped = wrapped

    def write(self, text: str) -> int:
        return self._wrapped.write(text.translate(_ASCII_TRANSLITERATIONS))

    def writelines(self, lines: Iterable[str]) -> None:
        self._wrapped.writelines(line.translate(_ASCII_TRANSLITERATIONS) for line in lines)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)


def _extract_section_fields(
    fields: list[tuple[str, str]],
    ext_index: int | None,
    fallback_title: str,
) -> dict[str, str]:
    """Extract one section's key/value entries from format_all_fields output."""
    result: dict[str, str] = {}
    prefix = f"Extension {ext_index} · " if ext_index is not None else ""
    exact_header = f"— {fallback_title} —"
    sub_prefix = f"— Extension {ext_index} · " if ext_index is not None else f"— {fallback_title} · "
    in_section = False
    for label, value in fields:
        if label.startswith("— ") and label.endswith(" —"):
            in_section = label.startswith(sub_prefix) if ext_index is not None else (
                label == exact_header or label.startswith(sub_prefix)
            )
            continue
        if in_section:
            result[label.removeprefix(prefix) if prefix else label] = value
    return result


@command
def cmd_inspect(args: argparse.Namespace) -> int:
    """Keep the original text labels. JSON also includes all physical records and modes."""
    if getattr(args, "format", None) == "text" and getattr(args, "json", False):
        raise UsageError("Cannot combine --format text with --json.")
    if getattr(args, "recovery", False):
        from ._cli_files import inspect_recovery

        return inspect_recovery(args)
    profiles: dict[str, Any] = {}
    edid = load_document(args.file, getattr(args, "input_format", "auto"), profiles)
    modes = inventory(edid)
    calculated_rates = displayid_adaptive_rates(edid, modes)
    fields = format_all_fields(edid, calculated_rates=calculated_rates)
    document = editor.inspect_document(edid, modes=modes, calculated_rates=calculated_rates)
    warnings = list(dict.fromkeys([*document["warnings"], *format_warnings(edid)]))
    if json_requested(args):
        data = {
            label: value for label, value in fields
            if not (label.startswith("— ") and label.endswith(" —"))
        }
        emit({**document, **profiles, "fields": data, "warnings": warnings})
        return EX_OK

    print_profiles(profiles)
    b = edid.base
    base_fields = _extract_section_fields(fields, None, "Base Block")
    print(f"Manufacturer:    {base_fields['Manufacturer ID']}")
    product = edid.product_information
    if product and product.identifier:
        print(f"CTA IEEE ID:     {base_fields['CTA Manufacturer ID']}")
        if product.name:
            print(f"Product name:    {edid.display_name} (CTA)")
    print(f"Model code:      {b.model_code} (0x{b.model_code:04X})")
    print(f"Serial number:   {base_fields['Serial Number']}")
    print(f"EDID version:    {base_fields['EDID Version']}")
    print(f"Extension count: {base_fields['Extension Count']}")
    print(f"Checksum:        {base_fields['Checksum']}")
    if document["effective_extension_count"] != b.extension_count:
        print(f"Effective extension count (HF-EEODB): {document['effective_extension_count']}")

    # Base block features
    if b.features is not None:
        feat = b.features
        print(f"Video input:     {base_fields['Video Input']}")
        if feat.aspect_ratio is not None:
            print(f"Screen aspect:   {base_fields['Screen Aspect Ratio']}")
        else:
            print(f"Screen size:     {base_fields['Screen Size']}")
        print(f"Gamma:           {base_fields['Gamma']}")
        if feat.model_year is not None:
            print(f"Model year:      {feat.model_year}")
        elif feat.manufacture_year is not None:
            print(f"Manufacture date: {base_fields['Manufacture Date']}")

    for label, value in base_fields.items():
        if label.startswith("Display Color Management "):
            print(f"{label}: {value}")

    # Base block detailed timings
    if b.detailed_timings:
        print("Detailed timings:")
        base_timings = _extract_section_fields(fields, None, "Base Timings")
        for index, dt in enumerate(b.detailed_timings, 1):
            print(f"  {base_timings.get(f'DTD {index}', format_dtd_line(dt))}")

    # CTA-861 extension
    if edid.cta is not None:
        cta = edid.cta
        cta_fields = _extract_section_fields(fields, edid.cta_index, "CTA-861")
        print(f"\nCTA-861 revision: {cta_fields.get('CTA Revision', cta.revision)}")

        if cta.hf_vsdb is not None:
            hf = cta.hf_vsdb
            record = "HF-SCDB" if hf.is_scdb else "HF-VSDB"
            print(f"  {record} version:        {cta_fields.get('HDMI Forum Version', hf.version)}")
            for name, code in (("Max FRL Rate", hf.max_frl_rate), ("DSC FRL Rate", hf.dsc_frl_rate)):
                speed = "0 Gbit/s" if code == 0 else format_frl_summary(code)
                print(f"  {name}:           {code} ({speed})")
            if hf.version == 1 and 0 < hf.max_frl_rate < len(validation.FRL_GBPS):
                print("  FRL training:           EDID does not report the negotiated rate or lane lock.")
            vrr = _format_vrr(edid)
            if vrr == "-":
                vrr = "disabled" if hf.vrr_min_present else "not advertised"
            elif hf.vrr_enabled and not hf.vrr_max_hz:
                vrr += " (mode-dependent maximum)"
            print(f"  VRR:                    {vrr}")
            print(f"  DSC 1.2:                {'yes' if hf.dsc_1p2 else 'no'}")
            print(f"  SCDC Present:           {'yes' if hf.scdc_present else 'no'}")
        if cta.hdmi_vsdb is not None:
            hdmi = cta.hdmi_vsdb
            tmds = cta_fields.get("HDMI Max TMDS Clock (MHz)", hdmi.max_tmds_clock_mhz)
            print(f"  HDMI VSDB Max TMDS:     {tmds} MHz")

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

        # Basic Audio is independent of any explicit descriptors.
        if cta.revision >= 2:
            print(f"  Basic Audio: {'yes' if cta.basic_audio else 'no'}")
        if cta.audio_data_block:
            print("  Audio:")
            for description in format_audio_block(edid, name_separator=": ").values():
                print(f"    {description}")

        # Speaker allocation
        if cta.speaker_allocation is not None:
            speakers = cta_fields.get("Speakers") or format_speaker_allocation(edid).get("Speakers", "none declared")
            print(f"  Speaker allocation: {speakers}")

        # Keep the established labels and distinguish codes from cd/m².
        if cta.hdr_static is not None:
            hdr = format_hdr(edid)
            print(f"  HDR Static EOTF: {cta_fields.get('HDR Static EOTF', hdr['HDR Static EOTF'])}")
            print(
                "  HDR Static Metadata Type 1: "
                f"{cta_fields.get('HDR Static Metadata Type 1', hdr['HDR Static Metadata Type 1'])}"
            )
            if "Max Luminance Code" in hdr:
                print("  Desired content luminance from EDID")
            for label, key in (("Max luminance", "Max Luminance"), ("Max frame avg", "Max Frame Avg Luminance"),
                               ("Min luminance", "Min Luminance")):
                if key + " Code" in hdr:
                    value = hdr[key + " (cd/m²)"]
                    reading = value if value == "unspecified" else value + " cd/m²"
                    print(f"    {label + ':':<21}code {hdr[key + ' Code']} ({reading})")
        if cta.hdr_dynamic is not None:
            types = ", ".join(str(t) for t in cta.hdr_dynamic.supported_types)
            print(f"  HDR Dynamic types: {types}")
        for index, row in enumerate(cta.records):
            if not row.error and (summary := cta_record_summary(row.tag, row.payload)):
                print(f"  CTA record {index}: {summary}")
        if color_text := cta_fields.get("Colorimetry") or format_colorimetry(edid).get("Colorimetry"):
            print(f"  Colorimetry: {color_text}")

        # CTA DTDs
        if cta.detailed_timings:
            print("  CTA detailed timings:")
            for index, dt in enumerate(cta.detailed_timings, 1):
                print(f"    {cta_fields.get(f'CTA DTD {index}', format_dtd_line(dt))}")

    # DisplayID extension
    if edid.displayid is not None:
        did = edid.displayid
        did_fields = _extract_section_fields(fields, edid.displayid_index, "DisplayID")
        print(f"\nDisplayID v{did_fields.get('DisplayID Version', f'{did.version_major}.{did.version_minor}')}")

        if did.product_identity is not None:
            pid = did.product_identity
            print(f"  Manufacturer:  {did_fields.get('DID Manufacturer', pid.manufacturer)}")
            print(f"  Product code:  {did_fields.get('DID Product Code', pid.product_code)}")
            print(f"  Model string:  {did_fields['DID Model']}")

        if did.display_params is not None:
            dp = did.display_params
            h_mm = dp.h_image_size_um / 1000
            v_mm = dp.v_image_size_um / 1000
            print(f"  Image size:    {h_mm:.1f}x{v_mm:.1f} mm")
            print(f"  Pixel count:   {did_fields.get('DID Pixels', f'{dp.h_pixel_count}x{dp.v_pixel_count}')}")
            if dp.gamma is not None:
                print(f"  Gamma:         {did_fields.get('DID Gamma', dp.gamma)}")
            if dp.color_depth is not None:
                print(f"  Color depth:   {dp.color_depth}-bit")

        prefixes = (
            "DID Native Color Depth", "DID Color Coordinates", "DID Chromaticity",
            "DID Color and EOTF", "DID CTA Record", "DID Adaptive Sync", "DID Transfer Curves",
            "DID Record ",
        )
        for label, value in did_fields.items():
            if label.startswith(prefixes) or label.endswith("Luminance (cd/m²)"):
                print(f"  {label.removeprefix('DID ')}: {value}")

        if did.timings:
            print("  Timings:")
            for did_t in did.timings:
                total_h = did_t.h_active + did_t.h_blank
                total_v = did_t.v_active + did_t.v_blank
                refresh = did_t.refresh_rate if total_h and total_v else 0.0
                print(f"    {format_mode_line(did_t.h_active, did_t.v_active, did_t.interlaced, refresh)}")
    # Expose additional physical records outside the legacy CTA and DisplayID summaries.
    extras = {ext.index for ext in edid.extensions if ext.index not in (edid.cta_index, edid.displayid_index)}
    extra = False
    if extras:
        for label, value in fields:
            if label.startswith("— ") and label.endswith(" —"):
                extra = any(label.startswith(f"— Extension {index} · ") for index in extras)
                if extra:
                    print(f"\n{label[2:-2]}")
            elif extra:
                print(f"  {label}: {value}")
    for mode in document["modes"]:
        if details := mode.get("formula_summary"):
            print(f"Block {mode['block']} · {mode['source']} · Record {mode['record'] + 1} · "
                  f"Slot {mode['slot'] + 1} · {mode['signal']['label']} · {details}")
    for warning in warnings:
        print(f"Warning: {warning}")
    return EX_OK


class _ModifyAbort(Exception):
    """Compatibility signal for direct users of _apply_or_die."""


def _apply_or_die(
    edid: EdidData,
    fn: Callable[..., EdidData],
    error_label: str,
    **kwargs: Any,
) -> EdidData:
    try:
        return fn(edid, **kwargs)
    except (ValueError, KeyError) as error:
        logger.error("Error %s: %s", error_label, error, exc_info=os.environ.get("EDID_WIZARD_DEBUG") == "1")
        raise _ModifyAbort from error


@command
def cmd_list(args: argparse.Namespace) -> int:
    """List available DRM connectors."""
    connectors = list_drm_connectors()
    if getattr(args, "json", False):
        emit({"connectors": list(connectors)})
        return 0
    for name in connectors:
        print(name)
    return 0


def _format_frl_rate(rate: int) -> str:
    """Convert encoded FRL rate to human-readable string."""
    if rate == 0:
        return "-"
    if not 0 < rate < len(validation.FRL_GBPS):
        return str(rate)
    lanes = 3 if rate <= 2 else 4
    return f"{validation.FRL_GBPS[rate] // lanes}G{lanes}L"


def _format_vrr(edid: EdidData | HfVsdb, *, raw: bool = False) -> str:
    """Label invalid HDMI ranges in human output and preserve the status JSON fields."""
    if isinstance(edid, HfVsdb):
        hf = edid
    else:
        if edid.cta is None or edid.cta.hf_vsdb is None:
            return "-"
        hf = edid.cta.hf_vsdb
    low, high = hf.vrr_min_hz, hf.vrr_max_hz
    if (low or high) and not hf.vrr_enabled and not raw:
        return f"invalid (minimum {low} Hz, maximum {high} Hz)"
    if low and not high:
        return f"from {low} Hz"
    return f"{low}-{high} Hz" if low or high else "-"


def _link_summary(edid: EdidData, *, raw: bool = False) -> tuple[str, str, str, str]:
    """Report declarations across the document without guessing the HDMI version."""
    limits = validation.link_limits(edid, strict=True)
    hdmi = ["VSDB"] if limits.hdmi else []
    forum = next((row for group in collections(edid) for row in group if _is_forum(row)), None)
    dsc = "-"
    if forum:
        hdmi.append("HF-SCDB" if forum.tag == 7 else "HF-VSDB")
        dsc = "Yes" if limits.dsc_flags & HF_FLAGS["dsc_1p2"][1] else "No"
    ranges = []
    if forum and (limits.vrr_min or limits.vrr_max):
        ranges.append("HDMI " + _format_vrr(_parse_hf_vsdb(forum.payload), raw=raw))
    if limits.amd_min or limits.amd_max:
        ranges.append(f"FreeSync {limits.amd_min}-{limits.amd_max} Hz")
    for ext in edid.extensions:
        if isinstance(ext.decoded, DisplayIdBlock):
            ranges.extend(f"DisplayID {band.min_hz}-{band.max_hz} Hz" for band in ext.decoded.adaptive_sync)
    try:
        if interval := drm_vrr_range(edid):
            source = "" if raw else " (base EDID)"
            ranges.append(f"DP range {interval[0]}-{interval[1]} Hz{source}")
    except ValueError:
        ranges.append("DP range ?")
    vrr = ", ".join(dict.fromkeys(ranges)) or "-"
    return " + ".join(hdmi) or "-", format_frl_summary(limits.frl), vrr, dsc


def _scan_displays(drm_base: str) -> tuple[dict[str, bytes], dict[str, str]]:
    if read_all_edids is not _system.read_all_edids:
        return read_all_edids(drm_base=drm_base), {}
    return scan_all_edids(drm_base=drm_base)


def _scan_raw_edids(drm_base: str) -> tuple[dict[str, bytes], dict[str, str]]:
    """Read connected connector EDIDs without validation for diagnostic --raw captures."""
    readable: dict[str, bytes] = {}
    errors: dict[str, str] = {}
    for connector in list_drm_connectors(drm_base=drm_base):
        if extract_connector_suffix(connector).startswith("Writeback-"):
            continue
        try:
            if not connector_connected(connector, drm_base=drm_base):
                continue
        except (OSError, ValueError):
            continue
        try:
            readable[connector] = read_edid_from_drm(connector, drm_base=drm_base, raw=True)
        except (OSError, ValueError) as exc:
            errors[connector] = " ".join(str(exc).split()) or type(exc).__name__
    return readable, errors


def _summarize_edid_record(connector: str, data: bytes, *, as_json: bool) -> dict[str, Any]:
    """Decode one connector EDID into display fields and link capabilities."""
    entry: dict[str, Any] = {
        "connector": connector,
        "bytes": len(data),
        "display_name": None,
        "manufacturer": "?",
        "model_code": None,
        "model_hex": None,
        "hdmi": "?",
        "frl": "?",
        "vrr": "?",
        "dsc": "?",
    }
    try:
        edid = parse_edid(data)
    except ValueError as exc:
        reason = " ".join(str(exc).split()) or "could not parse EDID"
        entry["error"] = reason
        return entry
    entry["display_name"] = edid.display_name
    entry["manufacturer"] = edid.base.manufacturer_id
    entry["model_code"] = edid.base.model_code
    entry["model_hex"] = f"0x{edid.base.model_code:04X}"
    try:
        hdmi, frl, vrr, dsc = _link_summary(edid, raw=as_json)
    except ValueError as exc:
        reason = " ".join(str(exc).split()) or "could not summarize link capabilities"
        entry["link_error"] = reason
        if as_json:
            hdmi = frl = vrr = dsc = "?"
        else:
            hdmi = frl = vrr = dsc = "unavailable"
    entry["hdmi"] = hdmi
    entry["frl"] = frl
    entry["vrr"] = vrr
    entry["dsc"] = dsc
    return entry


@command
def cmd_read_all(args: argparse.Namespace) -> int:
    """Read EDID from all connected displays."""
    fmt = getattr(args, "format", "summary")
    as_json = json_requested(args)
    raw = bool(getattr(args, "raw", False))
    if fmt == "binary" and not getattr(args, "output_dir", None):
        raise UsageError("Binary read-all requires an explicit --output-dir")
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids, conn_errors = _scan_raw_edids(drm_base) if raw else _scan_displays(drm_base)

    if not edids and not conn_errors:
        if as_json:
            emit({"saved": [], "failed": {}} if fmt == "binary" else {"connectors": [], "errors": {}})
            return EX_OK
        print("No connectors with EDID data found.")
        if fmt == "summary":
            print(
                "If a connected display has an empty or corrupt EDID, capture its raw bytes with: "
                "edid-wizard read <connector> --raw -o capture.bin --confirm"
            )
        return EX_OK

    if fmt == "binary":
        output_dir = Path(args.output_dir)
        targets: list[tuple[Path, bytes]] = []
        failed = dict(conn_errors)
        for connector, data in sorted(edids.items()):
            validate_connector(connector)
            if not raw:
                try:
                    validation.validate_draft(data)
                except ValueError as exc:
                    failed[connector] = " ".join(str(exc).split()) or type(exc).__name__
                    continue
            targets.append((new_path(output_dir / f"{connector}.bin"), data))
        saved: list[dict[str, object]] = []
        if targets:
            output_dir.mkdir(parents=True, exist_ok=True)
            for out_file, data in targets:
                atomic_write(out_file, data, exclusive=True)
                saved.append({"path": str(out_file), "bytes": len(data)})
        if as_json:
            emit({"saved": saved, "failed": failed})
        else:
            for item in saved:
                print(f"Saved {item['bytes']} bytes to {item['path']}")
            for connector, reason in sorted(failed.items()):
                print(f"Failed {connector}: {reason}", file=sys.stderr)
        return EX_DATAERR if failed else EX_OK

    if as_json:
        items: list[dict[str, Any]] = []
        for connector in sorted(set(edids) | set(conn_errors)):
            if connector in edids:
                data = edids[connector]
                entry = _summarize_edid_record(connector, data, as_json=True)
                if fmt == "hex":
                    entry["hex"] = data.hex()
            else:
                entry = {
                    "connector": connector,
                    "bytes": 0,
                    "error": conn_errors[connector],
                }
            items.append(entry)
        emit({"connectors": items, "errors": conn_errors})
        return EX_OK

    if fmt == "hex":
        for connector, data in sorted(edids.items()):
            print(f"--- {connector} ({len(data)} bytes) ---")
            print(data.hex())
        for connector, reason in sorted(conn_errors.items()):
            print(f"Failed {connector}: {reason}", file=sys.stderr)
        return EX_DATAERR if conn_errors else EX_OK

    # summary (default)
    for connector in sorted(set(edids) | set(conn_errors)):
        print(f"--- {connector} ---")
        if connector not in edids:
            print(f"  (could not read EDID: {conn_errors[connector]})")
            print(
                "  To save the raw bytes for inspection, run: "
                f"edid-wizard read {connector} --raw -o {connector}.bin --confirm"
            )
            continue
        record = _summarize_edid_record(connector, edids[connector], as_json=False)
        if "error" in record:
            print(f"  (could not parse EDID: {record['error']})")
            print(
                "  To save the raw bytes for inspection, run: "
                f"edid-wizard read {connector} --raw -o {connector}.bin --confirm"
            )
            continue
        if record["display_name"] is not None:
            print(f"  Name:         {record['display_name']}")
        print(f"  Manufacturer: {record['manufacturer']}")
        model_code = record["model_code"]
        assert isinstance(model_code, int)
        print(f"  Model:        {format_model_code(model_code)}")
        if "link_error" in record:
            print(f"  (could not summarize link capabilities: {record['link_error']})")
            print(
                "  To save the raw bytes for inspection, run: "
                f"edid-wizard read {connector} --raw -o {connector}.bin --confirm"
            )
            continue
        for label, key in (("HDMI", "hdmi"), ("FRL", "frl"), ("VRR", "vrr"), ("DSC", "dsc")):
            value = record[key]
            if value != "-":
                print(f"  {label + ':':14}{value}")
    return EX_OK


@command
def cmd_status(args: argparse.Namespace) -> int:
    """Show a status table of connected displays with key EDID info."""
    target = getattr(args, "connector", None)
    if target is not None:
        validate_connector(target)
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids, conn_errors = _scan_displays(drm_base)
    if target is not None:
        edids = {k: v for k, v in edids.items() if k == target}
        conn_errors = {k: v for k, v in conn_errors.items() if k == target}
    as_json = json_requested(args)

    if not edids and not conn_errors:
        if as_json:
            emit({"connectors": []})
        elif target is not None:
            print(f"No readable EDID data found for {target}.")
        else:
            print("No connectors with EDID data found.")
        return EX_OK

    headers = ["Connector", "Name", "Manufacturer", "Model", "HDMI", "FRL", "VRR", "DSC"]
    rows: list[list[str]] = []
    json_rows: list[dict[str, Any]] = []
    conn_row_errors: dict[str, str] = {}
    link_errors: dict[str, str] = {}
    for connector in sorted(set(edids) | set(conn_errors)):
        if connector in conn_errors:
            reason = conn_errors[connector]
            conn_row_errors[connector] = reason
            row = [connector, "ERROR", "?", "?", "?", "?", "?", "?"]
            rows.append(row)
            item: dict[str, Any] = dict(zip(headers, row, strict=True))
            item.update({
                "connector": connector,
                "display_name": None,
                "manufacturer": "?",
                "model_code": None,
                "model_hex": None,
                "hdmi": "?",
                "frl": "?",
                "vrr": "?",
                "dsc": "?",
                "error": reason,
                "link_error": reason,
            })
            json_rows.append(item)
            continue
        record = _summarize_edid_record(connector, edids[connector], as_json=as_json)
        if "error" in record:
            reason = str(record["error"])
            conn_row_errors[connector] = reason
            row = [connector, "ERROR", "?", "?", "?", "?", "?", "?"]
        else:
            model_code = record["model_code"]
            assert isinstance(model_code, int)
            row = [
                connector,
                record["display_name"] or "-",
                str(record["manufacturer"]),
                format_model_code(model_code),
                str(record["hdmi"]),
                str(record["frl"]),
                str(record["vrr"]),
                str(record["dsc"]),
            ]
            if "link_error" in record:
                link_errors[connector] = str(record["link_error"])
        rows.append(row)
        item = dict(zip(headers, row, strict=True))
        item.update({
            "connector": connector,
            "display_name": record["display_name"],
            "manufacturer": record["manufacturer"],
            "model_code": record["model_code"],
            "model_hex": record["model_hex"],
            "hdmi": record["hdmi"],
            "frl": record["frl"],
            "vrr": record["vrr"],
            "dsc": record["dsc"],
        })
        if "error" in record:
            item["error"] = record["error"]
            item["link_error"] = record["error"]
        elif "link_error" in record:
            item["link_error"] = record["link_error"]
        json_rows.append(item)

    if as_json:
        emit({"connectors": json_rows})
        return EX_OK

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
    for connector, reason in conn_row_errors.items():
        print(f"Error: {connector}: {reason}")
    for connector, reason in link_errors.items():
        print(f"Warning: {connector}: link summary unavailable ({reason})")
    return EX_OK



def _notify_gui_error(title: str, message: str) -> bool:
    """Best-effort desktop notification for non-TTY GUI launch failures without secrets."""
    notifiers: tuple[tuple[str, list[str]], ...] = (
        ("notify-send", ["--urgency=critical", "--app-name=EDID Wizard", title, message]),
        ("zenity", ["--error", f"--title={title}", f"--text={message}"]),
        ("kdialog", ["--title", title, "--error", message]),
    )
    for exe_name, args in notifiers:
        executable = find_executable(exe_name)
        if not executable:
            continue
        try:
            result = subprocess.run(
                [executable, *args],
                timeout=5.0,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return True
    return False


@command
def cmd_gui(args: argparse.Namespace) -> int:
    """Bind the authenticated loopback service before disclosing a one-time launch fragment."""
    if getattr(args, "insecure_no_auth", False) or os.environ.get("EDID_WIZARD_NO_AUTH"):
        raise UsageError("Authentication is required. Remove --insecure-no-auth and EDID_WIZARD_NO_AUTH.")
    port = getattr(args, "port", 5000)
    if not 0 <= port <= 65535:
        raise UsageError("--port must be between 0 and 65535")
    token = getattr(args, "auth_token", None)
    if token is not None and (len(token) < 32 or not token.isascii() or not token.isprintable()):
        raise UsageError("Use a private token of at least 32 printable ASCII characters or omit --auth-token.")
    import secrets

    terminal_only = getattr(args, "no_browser", False) or (hasattr(os, "geteuid") and os.geteuid() == 0)

    try:
        from werkzeug.serving import make_server

        from .web import listener_config
        from .web._lifecycle import ClientLifecycle
        from .web.app import LocalRequestHandler, create_app
    except ImportError as exc:
        if sys.stderr is None or not sys.stderr.isatty():
            _notify_gui_error(
                "EDID Wizard could not start",
                "Web dependencies (Flask) are missing. Install edid-wizard[gui] or run edid-wizard gui in a terminal.",
            )
        raise ValueError("The GUI requires the web dependencies. Install edid-wizard[gui].") from exc

    app = create_app()
    token = token or secrets.token_urlsafe(32)
    app.config["EDID_WIZARD_AUTH_TOKEN"] = token
    lifecycle: ClientLifecycle | None = None
    try:
        server = make_server("127.0.0.1", port, app, threaded=True, request_handler=LocalRequestHandler)
    except SystemExit as exc:
        raise OSError("Unable to bind the loopback server. Use --port 0 to choose a free port.") from exc
    try:
        app.config.update(listener_config(server.server_port))
        shutdown_lock = threading.Lock()
        shutdown_event = threading.Event()

        def request_shutdown() -> None:
            with shutdown_lock:
                if shutdown_event.is_set():
                    return
                shutdown_event.set()
            if lifecycle is not None:
                lifecycle.stop()
            stop = getattr(server, "shutdown", None)
            if callable(stop):
                threading.Thread(
                    target=stop, name="EDID Wizard shutdown", daemon=True,
                ).start()

        app.config["EDID_WIZARD_SHUTDOWN"] = request_shutdown
        if not terminal_only:
            lifecycle = ClientLifecycle()
            app.config["EDID_WIZARD_AUTO_SHUTDOWN"] = lifecycle
        base = f"http://127.0.0.1:{server.server_port}/"
        launch = f"{base}#token={quote(token, safe='')}"
        print(f"EDID Wizard listening on {base}  Press Ctrl+C to stop.", file=sys.stderr)
        opened = False
        if not terminal_only:
            import webbrowser

            try:
                opened = webbrowser.open(launch)
            except (webbrowser.Error, OSError):
                opened = False
        if not opened:
            if sys.stderr is None or not sys.stderr.isatty():
                _notify_gui_error(
                    "EDID Wizard could not open a browser",
                    "No web browser could be opened. Run edid-wizard gui in a terminal to get a launch link.",
                )
                raise OSError("Launch from an interactive terminal to receive a private URL.")
            print(f"Open this private link on this computer:\n{launch}", file=sys.stderr)
        if lifecycle is not None:
            lifecycle.start(app.extensions["edid_wizard_trials"], request_shutdown)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if lifecycle is not None:
            lifecycle.stop()
        try:
            server.server_close()
        finally:
            app.extensions["edid_wizard_trials"].shutdown()
    return EX_OK


def _apply_global_log_level(args: argparse.Namespace) -> None:
    """Translate --debug / --verbose / --quiet into a logger level.

    Precedence (most-verbose wins): --debug > --verbose > --quiet.  No flag
    leaves the logger at its default WARNING level.  Applied to the project
    root logger so all submodules inherit.
    """
    if getattr(args, "debug", False):
        level = logging.DEBUG
    elif getattr(args, "verbose", False):
        level = logging.INFO
    elif getattr(args, "quiet", False):
        level = logging.ERROR
    else:
        level = logging.WARNING
    logging.getLogger("edid_wizard").setLevel(level)


@contextmanager
def _interruptible() -> Iterator[None]:
    """Let ordinary Linux terminal and service shutdown unwind the active transaction."""
    managed = []
    try:
        if os.name == "posix" and threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGHUP, signal.SIGTERM):
                if signal.getsignal(sig) == signal.SIG_DFL:
                    signal.signal(sig, signal.default_int_handler)
                    managed.append(sig)
        yield
    finally:
        for sig in managed:
            signal.signal(sig, signal.SIG_DFL)


def main(argv: list[str] | None = None) -> int:
    # A terminal that cannot render a label or arrow must not turn a successful
    # edit into a reported failure. Leave embedded calls and redirected objects alone.
    output = sys.stdout
    if (
        argv is None and output is sys.__stdout__ and isinstance(output, io.TextIOWrapper)
        and (output.encoding or "").lower() not in ("utf-8", "utf8")
    ):
        errors = output.errors
        output.reconfigure(errors="backslashreplace")
        sys.stdout = cast(TextIO, _TransliteratingStream(output))
        try:
            return _run_cli(argv)
        finally:
            sys.stdout = output
            output.reconfigure(errors=errors)
    return _run_cli(argv)


@command
def _cmd_trial_watchdog(args: argparse.Namespace) -> int:
    return _watchdog.run_watchdog_daemon(args.state_file)


@command
def _cmd_live_udev_guard(args: argparse.Namespace) -> int:
    kwargs: dict[str, Any] = {}
    if getattr(args, "runtime_dir", None):
        kwargs["runtime_dir"] = args.runtime_dir
    if getattr(args, "volatile_rules_dir", None):
        kwargs["volatile_rules_dir"] = args.volatile_rules_dir
    result = _live_guard.run_live_udev_guard(args.connector, **kwargs)
    print(f"{args.connector}: {result}")
    return EX_OK


def _run_cli(argv: list[str] | None) -> int:
    args = build_parser().parse_args(argv)
    apply_log_format(args.log_format)
    _apply_global_log_level(args)
    if args.command in _NO_JSON_COMMANDS and json_requested(args):
        _emit_cli_error(args, f"Command '{args.command}' does not support --json output.")
        return EX_USAGE
    handlers = {
        "catalog": cmd_catalog,
        "convert": cmd_convert,
        "inspect": cmd_inspect,
        "modify": cmd_modify,
        "repair": cmd_repair,
        "restore": cmd_restore,
        "backups": cmd_backups,
        "list-backups": cmd_backups,
        "diff": cmd_diff,
        "validate": cmd_validate,
        "list": cmd_list,
        "read": cmd_read,
        "read-all": cmd_read_all,
        "status": cmd_status,
        "signal": cmd_signal,
        "diagnose": cmd_diagnose,
        "write": cmd_write,
        "write-group": cmd_write_group,
        "clear-override": cmd_clear_override,
        "reprobe": cmd_reprobe,
        "restore-override": cmd_restore_override,
        "override-status": cmd_override_status,
        "install-polkit": cmd_install_polkit,
        "uninstall-polkit": cmd_uninstall_polkit,
        "gui": cmd_gui,
        "persist": cmd_persist,
        "persist-group": cmd_persist_group,
        "unpersist": cmd_unpersist,
        "unpersist-group": cmd_unpersist_group,
        "rehearse-recovery": cmd_rehearse_recovery,
        "reset-all": cmd_reset_all,
        "export-model": cmd_export_model,
        "persist-model": cmd_model,
        "unpersist-model": cmd_model,
        "persist-status": cmd_persist_status,
        "retry-service-reload": cmd_retry_service_reload,
        "confirm": cmd_confirm,
        "verify": cmd_verify,
        "grace-revert": cmd_grace_revert,
        "_trial-watchdog": _cmd_trial_watchdog,
        "_live-udev-guard": _cmd_live_udev_guard,
        "_grace-deadline": cmd_grace_deadline,
    }
    try:
        with _interruptible():
            return handlers[args.command](args)
    except KeyboardInterrupt:
        logger.error("Interrupted.")
        return EX_GENERIC


if __name__ == "__main__":
    sys.exit(main())
