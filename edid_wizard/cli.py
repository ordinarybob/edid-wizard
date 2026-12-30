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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import _live_guard, _watchdog, editor, validation
from ._atomic import atomic_write
from ._cli_args import build_parser
from ._cli_common import EX_DATAERR as EX_DATAERR
from ._cli_common import EX_GENERIC, EX_OK, UsageError, command, emit, json_requested, logger
from ._cli_common import EX_IOERR as EX_IOERR
from ._cli_common import EX_NOPERM as EX_NOPERM
from ._cli_common import EX_USAGE as EX_USAGE
from ._cli_files import _build_change_summary as _build_change_summary
from ._cli_files import (
    cmd_catalog,
    cmd_diff,
    cmd_modify,
    cmd_restore,
    cmd_validate,
    load_document,
    new_path,
    print_profiles,
)
from ._cli_linux import (
    cmd_clear_override,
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
    cmd_reset_all,
    cmd_retry_service_reload,
    cmd_unpersist,
    cmd_unpersist_group,
    cmd_verify,
)
from ._logging import apply_log_format
from ._naming import validate_connector
from ._subprocess import find_executable
from .format import (
    cta_record_summary,
    displayid_adaptive_rates,
    format_all_fields,
    format_audio_block,
    format_colorimetry,
    format_displayid,
    format_dtd_line,
    format_hdr,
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
from .system import list_drm_connectors, read_all_edids

_format_dtd_line = format_dtd_line


@command
def cmd_inspect(args: argparse.Namespace) -> int:
    """Keep the original text labels. JSON also includes all physical records and modes."""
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
    print(f"Manufacturer:    {b.manufacturer_id}")
    product = edid.product_information
    if product and product.identifier:
        print(f"CTA IEEE ID:     {product.identifier}")
        if product.name:
            print(f"Product name:    {edid.display_name} (CTA)")
    print(f"Model code:      {b.model_code} (0x{b.model_code:04X})")
    print(f"Serial number:   {b.serial_number}")
    print(f"EDID version:    {b.edid_version}.{b.edid_revision}")
    print(f"Extension count: {b.extension_count}")
    print(f"Checksum:        0x{b.checksum:02X}")
    if document["effective_extension_count"] != b.extension_count:
        print(f"Effective extension count (HF-EEODB): {document['effective_extension_count']}")

    # Base block features
    if b.features is not None:
        feat = b.features
        labels = dict(fields)
        print(f"Video input:     {labels['Video Input']}")
        if feat.aspect_ratio is not None:
            print(f"Screen aspect:   {labels['Screen Aspect Ratio']}")
        else:
            print(f"Screen size:     {labels['Screen Size']}")
        print(f"Gamma:           {labels['Gamma']}")
        if feat.model_year is not None:
            print(f"Model year:      {feat.model_year}")
        elif feat.manufacture_year is not None:
            print(f"Manufacture date: {labels['Manufacture Date']}")

    for label, value in fields:
        if label.startswith("Display Color Management "):
            print(f"{label}: {value}")

    # Base block detailed timings
    if b.detailed_timings:
        print("Detailed timings:")
        for dt in b.detailed_timings:
            print(f"  {format_dtd_line(dt)}")

    # CTA-861 extension
    if edid.cta is not None:
        cta = edid.cta
        print(f"\nCTA-861 revision: {cta.revision}")

        if cta.hf_vsdb is not None:
            hf = cta.hf_vsdb
            record = "HF-SCDB" if hf.is_scdb else "HF-VSDB"
            print(f"  {record} version:        {hf.version}")
            for name, code in (("Max FRL Rate", hf.max_frl_rate), ("DSC FRL Rate", hf.dsc_frl_rate)):
                speed = f"{validation.FRL_GBPS[code]} Gbit/s" if code < len(validation.FRL_GBPS) else "reserved"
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

        # Basic Audio is independent of any explicit descriptors.
        if cta.revision >= 2:
            print(f"  Basic Audio: {'yes' if cta.basic_audio else 'no'}")
        if cta.audio_data_block:
            print("  Audio:")
            for description in format_audio_block(edid, name_separator=": ").values():
                print(f"    {description}")

        # Speaker allocation
        if cta.speaker_allocation is not None:
            print(f"  Speaker allocation: {format_speaker_allocation(edid).get('Speakers', 'none declared')}")

        # Keep the established labels and distinguish codes from cd/m².
        if cta.hdr_static is not None:
            hdr = format_hdr(edid)
            print(f"  HDR Static EOTF: {hdr['HDR Static EOTF']}")
            print(f"  HDR Static Metadata Type 1: {hdr['HDR Static Metadata Type 1']}")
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
        if colors := format_colorimetry(edid):
            print(f"  Colorimetry: {colors['Colorimetry']}")

        # CTA DTDs
        if cta.detailed_timings:
            print("  CTA detailed timings:")
            for dt in cta.detailed_timings:
                print(f"    {format_dtd_line(dt)}")

    # DisplayID extension
    if edid.displayid is not None:
        did = edid.displayid
        did_fields = format_displayid(edid, calculated_rates=calculated_rates)
        print(f"\nDisplayID v{did.version_major}.{did.version_minor}")

        if did.product_identity is not None:
            pid = did.product_identity
            print(f"  Manufacturer:  {pid.manufacturer}")
            print(f"  Product code:  {pid.product_code}")
            print(f"  Model string:  {did_fields['DID Model']}")

        if did.display_params is not None:
            dp = did.display_params
            h_mm = dp.h_image_size_um / 1000
            v_mm = dp.v_image_size_um / 1000
            print(f"  Image size:    {h_mm:.1f}x{v_mm:.1f} mm")
            print(f"  Pixel count:   {dp.h_pixel_count}x{dp.v_pixel_count}")
            if dp.gamma is not None:
                print(f"  Gamma:         {dp.gamma}")
            if dp.color_depth is not None:
                print(f"  Color depth:   {dp.color_depth}-bit")

        prefixes = (
            "DID Native Color Depth", "DID Color Coordinates", "DID Chromaticity",
            "DID Color and EOTF", "DID CTA Record", "DID Adaptive Sync", "DID Transfer Curves",
        )
        for label, value in did_fields.items():
            if label.startswith(prefixes) or label.endswith("Luminance (cd/m²)"):
                print(f"  {label.removeprefix('DID ')}: {value}")

        if did.timings:
            print("  Timings:")
            for did_t in did.timings:
                total_h = did_t.h_active + did_t.h_blank
                total_v = did_t.v_active + did_t.v_blank
                refresh = (
                    did_t.refresh_rate
                    if total_h and total_v
                    else 0
                )
                suffix = "i" if did_t.interlaced else ""
                print(f"    {did_t.h_active}x{did_t.v_active}{suffix} @ {refresh:.2f} Hz")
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
    return " + ".join(hdmi) or "-", _format_frl_rate(limits.frl), vrr, dsc


@command
def cmd_read_all(args: argparse.Namespace) -> int:
    """Read EDID from all connected displays."""
    fmt = getattr(args, "format", "summary")
    if fmt == "binary" and not getattr(args, "output_dir", None):
        raise UsageError("Binary read-all requires an explicit --output-dir")
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids = read_all_edids(drm_base=drm_base)

    if not edids:
        print("No connectors with EDID data found.")
        if fmt == "summary":
            print(
                "If a connected display has an empty or corrupt EDID, capture its raw bytes with: "
                "edid-wizard read <connector> --raw -o capture.bin --confirm"
            )
        return 0

    if fmt == "binary":
        output_dir = Path(args.output_dir)
        targets = []
        for connector, data in sorted(edids.items()):
            validate_connector(connector)
            validation.validate_draft(data)
            targets.append((new_path(output_dir / f"{connector}.bin"), data))
        output_dir.mkdir(parents=True, exist_ok=True)
        for out_file, data in targets:
            atomic_write(out_file, data, exclusive=True)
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
        except ValueError as e:
            print(f"  (could not parse EDID: {e})")
            print(
                "  To save the raw bytes for inspection, run: "
                f"edid-wizard read {connector} --raw -o {connector}.bin --confirm"
            )
            continue
        print(f"  Manufacturer: {edid.base.manufacturer_id}")
        print(f"  Model:        {edid.base.model_code}")
        try:
            link_items = _link_summary(edid)
        except ValueError as e:
            print(f"  (could not summarize link capabilities: {e})")
            print(
                "  To save the raw bytes for inspection, run: "
                f"edid-wizard read {connector} --raw -o {connector}.bin --confirm"
            )
            continue
        for label, value in zip(("HDMI", "FRL", "VRR", "DSC"), link_items, strict=True):
            if value != "-":
                print(f"  {label + ':':14}{value}")
    return 0


@command
def cmd_status(args: argparse.Namespace) -> int:
    """Show a status table of all connectors with key EDID info."""
    drm_base = getattr(args, "drm_base", "/sys/class/drm/")
    edids = read_all_edids(drm_base=drm_base)
    as_json = json_requested(args)

    if not edids and not as_json:
        print("No connectors with EDID data found.")
        return 0

    # Build rows
    headers = ["Connector", "Manufacturer", "Model", "HDMI", "FRL", "VRR", "DSC"]
    rows: list[list[str]] = []
    link_errors: dict[str, str] = {}
    for connector, data in sorted(edids.items()):
        try:
            edid = parse_edid(data)
        except ValueError:
            rows.append([connector, "?", "?", "?", "?", "?", "?"])
            continue
        try:
            link = _link_summary(edid, raw=as_json)
        except ValueError as err:
            reason = " ".join(str(err).split()) or "could not summarize link capabilities"
            link_errors[connector] = reason
            link = ("?", "?", "?", "?") if as_json else ("unavailable", "unavailable", "unavailable", "unavailable")
        rows.append([connector, edid.base.manufacturer_id, str(edid.base.model_code), *link])

    if as_json:
        json_rows = []
        for row in rows:
            item = dict(zip(headers, row, strict=True))
            if row[0] in link_errors:
                item["link_error"] = link_errors[row[0]]
            json_rows.append(item)
        emit({"connectors": json_rows})
        return 0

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
            stop = getattr(server, "shutdown", None)
            if callable(stop):
                threading.Thread(
                    target=stop, name="EDID Wizard shutdown", daemon=True,
                ).start()

        app.config["EDID_WIZARD_SHUTDOWN"] = request_shutdown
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
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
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
        and output.encoding.lower() not in ("utf-8", "utf8")
    ):
        errors = output.errors
        output.reconfigure(errors="backslashreplace")
        try:
            return _run_cli(argv)
        finally:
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
    handlers = {
        "catalog": cmd_catalog,
        "inspect": cmd_inspect,
        "modify": cmd_modify,
        "restore": cmd_restore,
        "diff": cmd_diff,
        "validate": cmd_validate,
        "list": cmd_list,
        "read": cmd_read,
        "read-all": cmd_read_all,
        "status": cmd_status,
        "signal": cmd_signal,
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
