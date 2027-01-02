"""Command definitions. Long options are exact so a partial word can never authorize a write."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Iterable, Sequence
from typing import Any, TypeVar, overload

from . import __version__
from .interchange import EXPORT_FORMATS, IMPORT_FORMATS
from .parser._common import AUDIO_FORMAT_NAMES, SPEAKER_LAYOUTS, SPEAKERS
from .parser.cta import DSC_SLICES
from .timing import PRESET_METHODS
from .validation import FRL_GBPS

_N = TypeVar("_N")

_KV_FLAGS: frozenset[str] = frozenset({
    "--hdmi-deep-color",
    "--hdmi-content-type",
    "--video-capability",
    "--hdr-eotf",
    "--colorimetry",
    "--speaker",
})


_KV_TOKEN = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_]+(?:,[A-Za-z_][A-Za-z0-9_]*=[A-Za-z0-9_]+)*"
)


def _expand_kv_args(args: Sequence[str], kv_flags: frozenset[str]) -> list[str]:
    """Expand space-separated KEY=VAL tokens after KV flags without swallowing positional files."""
    out: list[str] = []
    i = 0
    n = len(args)
    while i < n:
        token = args[i]
        if token == "--":
            out.extend(args[i:])
            break
        out.append(token)
        if token in kv_flags and i + 1 < n and not args[i + 1].startswith("-"):
            first = args[i + 1]
            out.append(first)
            i += 2
            if _KV_TOKEN.fullmatch(first):
                while i < n and not args[i].startswith("-") and _KV_TOKEN.fullmatch(args[i]):
                    out.append(token)
                    out.append(args[i])
                    i += 1
            continue
        i += 1
    return out


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    @overload
    def parse_known_args(
        self, args: Iterable[str] | None = None, namespace: None = None,
    ) -> tuple[argparse.Namespace, list[str]]: ...

    @overload
    def parse_known_args(
        self, args: Iterable[str] | None, namespace: _N,
    ) -> tuple[_N, list[str]]: ...

    @overload
    def parse_known_args(
        self, *, namespace: _N,
    ) -> tuple[_N, list[str]]: ...

    def parse_known_args(
        self, args: Iterable[str] | None = None, namespace: _N | None = None,
    ) -> tuple[argparse.Namespace | _N, list[str]]:
        active_kv = _KV_FLAGS.intersection(self._option_string_actions)
        if active_kv:
            raw = sys.argv[1:] if args is None else list(args)
            args = _expand_kv_args(raw, active_kv)
        if namespace is None:
            return super().parse_known_args(args, None)
        return super().parse_known_args(args, namespace)


class _SingleValue(argparse.Action):
    """Reject repeated single-value options at parse time."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
        values: object, option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            flag = option_string or self.dest
            raise argparse.ArgumentError(self, f"Supply a single {flag} value")
        setattr(namespace, self.dest, values)


class _ReviewDigest(argparse.Action):
    """An extra digest must never silently supersede the reviewed one."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
        values: object, option_string: str | None = None,
    ) -> None:
        if getattr(namespace, self.dest, None) is not None:
            raise argparse.ArgumentError(self, "Supply a single review digest")
        setattr(namespace, self.dest, values)


class _SharedLocation(argparse.Action):
    """Legacy modifiers all use one physical destination, independent of flag order."""

    def __call__(
        self, parser: argparse.ArgumentParser, namespace: argparse.Namespace,
        values: object, option_string: str | None = None,
    ) -> None:
        previous = getattr(namespace, self.dest, None)
        if previous is not None and previous != values:
            raise argparse.ArgumentError(self, "Conflicting locations. Use --plan to edit different lists.")
        setattr(namespace, self.dest, values)


def _number(value: str) -> int:
    return int(value, 0)


def _json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS,
        help="Write a single JSON document to stdout",
    )


def _no_json(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS,
    )


def _input(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input-format", default="auto", choices=IMPORT_FORMATS, help="Input encoding (default auto)")


def _output(parser: argparse.ArgumentParser, *, formats: tuple[str, ...] = EXPORT_FORMATS) -> None:
    parser.add_argument("--output", "-o", required=True, help="New destination file, must not exist")
    parser.add_argument("--output-format", default="bin", choices=formats, help="Output encoding (default bin)")


def _confirm(parser: argparse.ArgumentParser, *, preview: bool = False) -> None:
    parser.add_argument("--confirm", "--yes", action="store_true", help="Authorize this change after validation")
    if preview:
        parser.add_argument("--dry-run", action="store_true", help="Show the proposed action without changing anything")


def _identifier(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--installation-id", metavar="ID",
        help="Installation ID shown by persist-status (optional on an interactive terminal)",
    )


def _logging_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--debug", action="store_true", default=argparse.SUPPRESS,
        help="Include diagnostic tracebacks",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true", default=argparse.SUPPRESS,
        help="Show informational logs",
    )
    parser.add_argument(
        "--quiet", "-q", action="store_true", default=argparse.SUPPRESS,
        help="Suppress warnings in the log",
    )
    parser.add_argument(
        "--log-format", choices=("text", "json"), default=argparse.SUPPRESS,
        help="Override EDID_WIZARD_LOG_FORMAT",
    )


def _cru_flags(parser: argparse.ArgumentParser | argparse._ArgumentGroup) -> None:
    parser.add_argument(
        "--default-extension", action="append", metavar="N",
        help="Use the original for physical extension N. Checked exports require unchanged slots. "
             "Requires --output-format cru-bin, dat, txt, csv or inf. Produces a partial file for offline transfer.",
    )
    parser.add_argument(
        "--cru-template", action="store_true",
        help="Use --draft and repeat --default-extension N to omit existing blocks, including edited ones, "
             "or reserve consecutive new positions through 7. Resolve against the matching original before use.",
    )
    parser.add_argument(
        "--resolve-defaults", action=_SingleValue, metavar="FILE",
        help="Complete a partial CRU override in FILE using the matching original display file. "
             "Use this separately from other edits.",
    )
    parser.add_argument(
        "--copy-extensions", action=_SingleValue, metavar="FILE",
        help="Copy all indexed rows from an extension-only INF or DAT into matching blocks. "
             "Use separately from other edits. With --json, copied_blocks lists supplied blocks and "
             "relinked_blocks lists retained blocks with updated timing references.",
    )
    parser.add_argument(
        "--replace-extensions", action=_SingleValue, metavar="FILE",
        help="Replace the extension list from indexed INF or DAT rows. Gaps come from the original "
             "unless --cru-file-layout leaves them for later resolution.",
    )
    parser.add_argument(
        "--import-complete", action=_SingleValue, metavar="FILE",
        help="Review a complete file against the original, including all identity, timing and extension data",
    )
    parser.add_argument(
        "--repair-checksums", action="store_true",
        help="With --draft, correct only outer EDID checksums in a new offline binary. Inspect with --recovery first.",
    )
    parser.add_argument(
        "--repair-speakers", action="store_true",
        help="With --draft, trim oversized CTA speaker allocations to three bytes and clear bits 20–23 "
             "in those records. Review discarded bytes with inspect --recovery.",
    )
    parser.add_argument(
        "--recover-copy", action="store_true",
        help="With --draft, extract one matching copy or append a missing final extension checksum. "
             "Review with inspect --recovery.",
    )
    parser.add_argument(
        "--copy-inf-extension", action=_SingleValue, nargs=2, metavar=("FILE", "BLOCK"),
        help="Copy one extension-only INF row into its matching physical block. Use separately from other edits. "
             "With --json, copied_blocks lists that block and relinked_blocks lists other blocks "
             "with updated timing references.",
    )
    parser.add_argument(
        "--copy-resolutions", action=_SingleValue, metavar="FILE",
        help="Copy timings, ranges and extensions from one donor EDID before applying the other edits",
    )
    parser.add_argument(
        "--match-descriptors", action="store_true",
        help="With --copy-resolutions, omit the local name or serial text if the source omits that field",
    )
    parser.add_argument(
        "--cru-file-layout", action="store_true",
        help="With --draft, use --copy-resolutions for a complete or partial file with a base, or "
             "--replace-extensions for indexed DAT/INF blocks alone. Retains donor extension bytes including "
             "HDMI addresses. For unresolved slots choose --output-format cru-bin, dat, txt, csv or inf.",
    )
    parser.add_argument(
        "--cru-mask", action="store_true",
        help="With --copy-resolutions, match CRU 1.5.3 text inclusion, descriptor order and established modes. "
             "Copy the five frequency limits without custom GTF or CVT parameters. "
             "Mark the first detailed timing as native on EDID 1.4.",
    )
    parser.add_argument(
        "--resolve-copy-defaults", action="store_true",
        help="With --copy-resolutions, fill default extensions from the matching original before copying",
    )


def _legacy_flags(modify_p: argparse.ArgumentParser) -> None:
    dsc_slices_help = ", ".join(
        f"{idx}=unspecified" if not slices else f"{idx}={slices}@{clock}MHz"
        for idx, (slices, clock) in enumerate(DSC_SLICES)
    )
    audio_codes_help = ", ".join(f"{code}={name}" for code, name in AUDIO_FORMAT_NAMES.items())

    # --- Base block group ---
    base_g = modify_p.add_argument_group(
        "Base block (EDID 1.4 header)",
        "Identification + physical-display fields stored in the 128-byte base block.",
    )
    base_g.add_argument(
        "--manufacturer-id", type=str, default=None, metavar="STR",
        help="Set manufacturer ID (3 uppercase letters, e.g. SAM)",
    )
    base_g.add_argument(
        "--model-code", type=_number, default=None, metavar="N",
        help="Set model code (0-65535; decimal or 0x hex)",
    )
    base_g.add_argument(
        "--serial", type=_number, default=None, metavar="N",
        help="Set only the numeric EDID serial (0-4294967295; decimal or 0x hex). "
             "Serial text descriptors and extension identifiers stay unchanged.",
    )
    base_g.add_argument(
        "--monitor-name", type=str, default=None, metavar="STR",
        help="Set monitor name (1-13 ASCII characters)",
    )
    base_g.add_argument(
        "--screen-width", type=int, default=None, metavar="CM",
        help="Set screen width in cm (0-255)",
    )
    base_g.add_argument(
        "--screen-height", type=int, default=None, metavar="CM",
        help="Set screen height in cm (0-255)",
    )
    base_g.add_argument(
        "--gamma", type=float, default=None, metavar="F",
        help="Set gamma value (1.0-3.54)",
    )
    base_g.add_argument(
        "--digital-bit-depth", type=int, default=None, metavar="N",
        help="Set digital-input bit depth code for EDID 1.4 "
             "(0=undefined, 1=6bpc, 2=8bpc, 3=10bpc, 4=12bpc, 5=14bpc, 6=16bpc)",
    )

    # --- High-level goal edits ---
    goals_g = modify_p.add_argument_group(
        "Goal edits",
        "Whole-document refresh, VRR, and color-depth goals.",
    )
    goals_g.add_argument(
        "--cap-refresh", type=int, default=None, metavar="HZ",
        help="Remove fixed modes above HZ and restrict variable/continuous rates",
    )
    goals_g.add_argument(
        "--cap-refresh-strict", action="store_true", default=False,
        help="With --cap-refresh, require exact upper-bound matching instead of nominal rounding",
    )
    goals_g.add_argument(
        "--vrr-goal", nargs=2, type=int, default=None, metavar=("MIN", "MAX"),
        help="Set every enabled adaptive refresh range to MIN MAX Hz (0 0 to disable VRR)",
    )
    goals_g.add_argument(
        "--vrr-goal-cap-refresh", action="store_true", default=False,
        help="With --vrr-goal, remove higher fixed modes above MAX first",
    )
    goals_g.add_argument(
        "--limit-color-depth", type=int, default=None, choices=(6, 8, 10, 12, 14, 16), metavar="BPC",
        help="Restrict advertised digital input color depth (6, 8, 10, 12, 14, or 16 bpc)",
    )
    goals_g.add_argument(
        "--remove-dolby-vision", action="store_true", default=False,
        help="With --limit-color-depth, remove Dolby Vision blocks that exceed BPC",
    )

    # --- HDMI Forum link capabilities ---
    frl_g = modify_p.add_argument_group(
        "HDMI HF-VSDB and HF-SCDB",
        f"FRL codes 0-{len(FRL_GBPS) - 1} select " + ", ".join(map(str, FRL_GBPS)) + " Gbit/s in order.",
    )
    frl_g.add_argument(
        "--frl-rate",
        type=int,
        default=None,
        metavar="N",
        help=f"Set Max FRL Rate (code 0-{len(FRL_GBPS) - 1})",
    )
    frl_g.add_argument(
        "--tmds-rate", type=int, default=None, metavar="MHZ",
        help="Set Max TMDS Character Rate (zero or 345-600 MHz in steps of 5)",
    )
    frl_g.add_argument(
        "--allm", type=str.lower, choices=["on", "off"], default=None,
        help="Enable or disable Auto Low Latency Mode (ALLM)",
    )
    frl_g.add_argument(
        "--fapa", type=str.lower, choices=["on", "off"], default=None,
        help="Enable or disable FAPA start location (packet area after first active video line)",
    )

    # --- VRR group ---
    vrr_g = modify_p.add_argument_group(
        "VRR (Variable Refresh Rate)",
        "VRR range fields stored in HF-VSDB.",
    )
    vrr_g.add_argument(
        "--vrr-min", type=int, default=None, metavar="HZ",
        help="Set VRR minimum rate (1-48 Hz, zero to disable with maximum zero)",
    )
    vrr_g.add_argument(
        "--vrr-max", type=int, default=None, metavar="HZ",
        help="Set VRR maximum rate (zero or 100-1023 Hz)",
    )

    # --- DSC group ---
    dsc_g = modify_p.add_argument_group(
        "DSC (Display Stream Compression)",
        "DSC 1.2 enable + parameters in HF-VSDB.",
    )
    dsc_g.add_argument(
        "--dsc", type=str.lower, choices=["on", "off"], default=None,
        help="Enable or disable DSC 1.2 support",
    )
    dsc_g.add_argument(
        "--dsc-max-slices", type=int, default=None, metavar="N",
        help=f"Set the DSC maximum slice code ({dsc_slices_help})",
    )
    dsc_g.add_argument(
        "--dsc-max-chunk", type=int, default=None, metavar="N",
        help="Set DSC chunk capacity to 1-64 KiB. Zero resets an existing code to 1 KiB with DSC enabled.",
    )
    dsc_g.add_argument(
        "--dsc-frl-rate", type=int, default=None, metavar="N",
        help=f"Set DSC-specific FRL rate (code 0-{len(FRL_GBPS) - 1}, at most the main FRL code)",
    )

    # --- HDMI VSDB (1.4) group ---
    hdmi_g = modify_p.add_argument_group(
        "HDMI VSDB (1.4)",
        "Legacy HDMI VSDB fields: physical address, TMDS, deep-color, content types.",
    )
    hdmi_g.add_argument(
        "--hdmi-address", type=str, default=None, metavar="X.Y.Z.W",
        help="Set HDMI physical address (e.g. 1.0.0.0)",
    )
    hdmi_g.add_argument(
        "--hdmi-deep-color", action="append", default=None, metavar="KEY=VAL",
        help="Set HDMI deep color flags (dc_30=on, dc_36=off, dc_48=on, dc_y444=off); "
             "accepts comma- or space-separated KEY=VAL pairs",
    )
    hdmi_g.add_argument(
        "--hdmi-tmds-clock", type=int, default=None, metavar="MHZ",
        help="Set HDMI VSDB max TMDS clock (0-340 MHz in steps of 5)",
    )
    hdmi_g.add_argument(
        "--hdmi-content-type", action="append", default=None, metavar="KEY=VAL",
        help="Set HDMI content type flags (graphics=on, photo=off, cinema=on, game=off); "
             "accepts comma- or space-separated KEY=VAL pairs",
    )

    # --- CTA-861 group ---
    cta_g = modify_p.add_argument_group(
        "CTA-861 extension",
        "Audio / video-capability / HDR / colorimetry / speaker-allocation fields.",
    )
    cta_g.add_argument(
        "--add-audio", nargs=3, default=None, metavar=("FORMAT", "CHANNELS", "RATES"),
        help=f"Add audio FORMAT (code 1-15 or name: {audio_codes_help}; aliases: ac3, eac3, dtshd, truehd), "
             "CHANNELS (use none where defined), and comma-separated sample rates in kHz",
    )
    cta_g.add_argument(
        "--bitrate", type=int, default=None, metavar="KBPS",
        help="Max bitrate for compressed audio (used with --add-audio)",
    )
    cta_g.add_argument(
        "--bit-depths", type=str, default=None, metavar="DEPTHS",
        help="Bit depths for LPCM (comma-separated: 16,20,24; used with --add-audio)",
    )
    cta_g.add_argument("--format-flags", type=_number, help="Codec-specific bits for --add-audio")
    cta_g.add_argument("--profile", type=_number, help="Audio codec profile (decimal or 0x hex)")
    cta_g.add_argument("--level", type=_number, help="Audio codec level (decimal or 0x hex)")
    cta_g.add_argument(
        "--format-code-extension", type=_number, help="Extension code for audio format 15 (decimal or 0x hex)",
    )
    cta_g.add_argument(
        "--remove-audio", type=int, default=None, metavar="INDEX",
        help="Remove audio format at index from Audio Data Block",
    )
    cta_g.add_argument(
        "--video-capability", action="append", default=None, metavar="KEY=VAL",
        help="Set video capability (ce/it/pt: 0=no data, 1=always overscanned, 2=always underscanned, "
             "3=supports both; qs/qy=on|off); accepts comma- or space-separated KEY=VAL pairs",
    )
    cta_g.add_argument(
        "--hdr-eotf", action="append", default=None, metavar="KEY=VAL",
        help="Set HDR EOTF flags (sdr=on, hdr=off, pq=on, hlg=off); "
             "accepts comma- or space-separated KEY=VAL pairs",
    )
    cta_g.add_argument(
        "--hdr-metadata-type1", type=str.lower, choices=["on", "off"], default=None,
        help="Set HDR Static Metadata Type 1 supported flag",
    )
    cta_g.add_argument(
        "--hdr-max-luminance", type=float, default=None, metavar="CD_M2",
        help="Set HDR desired maximum luminance in cd/m²",
    )
    cta_g.add_argument(
        "--hdr-max-frame-avg-luminance", type=float, default=None, metavar="CD_M2",
        help="Set HDR desired maximum frame average luminance in cd/m²",
    )
    cta_g.add_argument(
        "--hdr-min-luminance", type=float, default=None, metavar="CD_M2",
        help="Set HDR desired minimum luminance in cd/m² (requires a peak, frame average is optional)",
    )
    cta_g.add_argument(
        "--colorimetry", action="append", default=None, metavar="KEY=VAL",
        help="Set colorimetry flags to on or off (e.g. bt2020_rgb=on). Keys include xvycc601, xvycc709, "
             "sycc601, opycc601, oprgb, bt2020_cycc, bt2020_ycc, bt2020_rgb, md0, default_rgb, srgb, "
             "ictcp (requires PQ or HLG) and dci_p3 (P3D65 and P3DCI).",
    )
    cta_g.add_argument(
        "--speaker", action="append", default=None, metavar="KEY=VAL",
        help=f"Set speaker allocation flags ({', '.join(SPEAKERS)}); "
             "accepts comma- or space-separated KEY=VAL pairs",
    )
    cta_g.add_argument(
        "--speaker-layout", choices=tuple(SPEAKER_LAYOUTS), default=None, metavar="LAYOUT",
        help="Set speaker allocation from a named layout preset instead of individual --speaker flags",
    )

    # --- DTD group ---
    dtd_g = modify_p.add_argument_group(
        "DTD (Detailed Timing Descriptors)",
        "Add or remove a timing in the base block, CTA, VTB or DisplayID.",
    )
    dtd_g.add_argument(
        "--add-resolution", type=str, default=None, metavar="WxH@R",
        help="Add resolution preset (e.g. 1920x1080@60)",
    )
    dtd_g.add_argument(
        "--method", default=argparse.SUPPRESS, choices=("auto", *PRESET_METHODS),
        help="Timing calculation method for --add-resolution (default: auto)",
    )
    dtd_g.add_argument(
        "--remove-dtd", type=int, default=None, metavar="INDEX",
        help="Remove a zero-based timing before appending --add-resolution. A sole base timing is replaced in place. "
             "Use --plan to edit different lists.",
    )
    dtd_g.add_argument(
        "--target", action=_SharedLocation, default=argparse.SUPPRESS,
        choices=("auto", "base", "cta", "vtb", "displayid"),
        help="Target block for --add-resolution (default: auto) or --remove-dtd (default: base)",
    )

    dtd_g.add_argument(
        "--interlaced", action="store_true",
        help="Use a field rate and full-frame dimensions. Interlaced cvt-rb2 is for compatibility only. "
             "CVT 2.0 and 2.1 require progressive scan for RB2.",
    )
    dtd_g.add_argument("--video-optimized", action="store_true", help="Use the supported 1000/1001 variant")
    modify_p.add_argument("--extension", action=_SharedLocation, type=int,
                          help="Physical extension index, starting at 1")

    # --- Safety flags group ---
    safety_g = modify_p.add_argument_group(
        "Safety / write control",
        "Choose a preview or create a new output file.",
    )
    safety_g.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview changes without writing any file",
    )
    safety_g.add_argument(
        "--confirm", "--yes",
        action="store_true",
        default=False,
        help="Confirm and write changes to the output file",
    )
    safety_g.add_argument(
        "--backup",
        action="store_true",
        default=False,
        help="Back up input EDID before writing (requires --confirm)",
    )
    safety_g.add_argument("--backup-dir", help="Destination directory for --backup")
    safety_g.add_argument(
        "--draft", action="store_true",
        help="Save an offline draft. The result is ineligible for activation even if ordinary export would pass.",
    )


def build_parser() -> argparse.ArgumentParser:
    epilog = (
        "Commands by task:\n"
        "  Inspect & compare:  list, status, signal, diagnose, inspect, diff, validate, catalog, backups\n"
        "  Read & edit files:  read, read-all, modify, convert, repair, restore\n"
        "  Live DRM overrides: write, write-group, clear-override, reprobe, restore-override, override-status\n"
        "  Boot persistence:   persist, persist-group, unpersist, unpersist-group, reset-all, confirm,\n"
        "                      persist-status, retry-service-reload, rehearse-recovery, verify\n"
        "  Model profiles:     export-model, persist-model, unpersist-model\n"
        "  Desktop & Polkit:   gui, install-polkit, uninstall-polkit\n\n"
        "Use catalog --json for the edit-plan schema. Use --debug or EDID_WIZARD_DEBUG=1 for diagnostics."
    )
    p = _Parser(
        prog="edid-wizard",
        description="Inspect displays, edit EDIDs and manage Linux overrides.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--debug", action="store_true", help="Include diagnostic tracebacks")
    p.add_argument("--verbose", "-v", action="store_true", help="Show informational logs")
    p.add_argument("--quiet", "-q", action="store_true", help="Suppress warnings in the log")
    p.add_argument("--log-format", choices=("text", "json"), help="Override EDID_WIZARD_LOG_FORMAT")
    p.add_argument("--json", action="store_true", help="Write a single JSON document to stdout")
    sub = p.add_subparsers(dest="command", required=True, metavar="<command>")

    _json(sub.add_parser("catalog", help="List available edit operations and timing methods"))
    inspect = sub.add_parser("inspect", help="Inspect all EDID blocks, modes and warnings")
    inspect.add_argument("file")
    inspect.add_argument("--format", choices=("text", "json"), default=None)
    inspect.add_argument(
        "--recovery", action="store_true",
        help="Review checksum changes, discarded speaker bytes or repeated copies before offline recovery",
    )
    _json(inspect)
    _input(inspect)

    modify = sub.add_parser("modify", help="Edit or convert a file without overwriting the source")
    modify.add_argument("file")
    modify.add_argument("--plan", help="Ordered JSON operation array from a file or - for stdin")
    cru_g = modify.add_argument_group(
        "CRU, interchange, and offline recovery",
        "Standalone import/export, template, and recovery workflows.",
    )
    _cru_flags(cru_g)
    _input(modify)
    _output(modify, formats=(*EXPORT_FORMATS, "cru-bin"))
    modify.add_argument(
        "--allow-experimental", action="store_true",
        help="Allow export of edits that exceed stock EDID or conservative link/blanking limits",
    )
    _json(modify)
    _legacy_flags(modify)

    convert = sub.add_parser("convert", help="Convert EDID formats or run CRU interchange workflows")
    convert.add_argument("file")
    _input(convert)
    _output(convert, formats=(*EXPORT_FORMATS, "cru-bin"))
    _cru_flags(convert)
    convert.add_argument(
        "--draft", action="store_true",
        help="Save an offline draft. The result is ineligible for activation even if ordinary export would pass.",
    )
    convert.add_argument(
        "--backup", action="store_true", default=False,
        help="Back up input EDID before writing (requires --confirm)",
    )
    convert.add_argument("--backup-dir", help="Destination directory for --backup")
    _confirm(convert, preview=True)
    _json(convert)

    repair = sub.add_parser("repair", help="Create an offline draft repair for a damaged EDID file")
    repair.add_argument("file")
    _input(repair)
    _output(repair, formats=("bin",))
    repair.add_argument(
        "--repair-checksums", action="store_true",
        help="Correct only outer EDID checksums in a new offline binary draft",
    )
    repair.add_argument(
        "--repair-speakers", action="store_true",
        help="Trim oversized CTA speaker allocations to three bytes and clear bits 20–23",
    )
    repair.add_argument(
        "--recover-copy", action="store_true",
        help="Extract one matching copy or append a missing final extension checksum",
    )
    repair.add_argument(
        "--draft", action="store_true",
        help="Save as an offline draft (always enabled for repair)",
    )
    _confirm(repair, preview=True)
    _json(repair)

    backups = sub.add_parser(
        "backups", aliases=("list-backups",), help="List saved EDID backups",
    )
    backups.add_argument("--backup-dir", default=None, help="Directory containing EDID backups")
    backups.add_argument("--connector", default=None, help="Filter backups to one connector or filename stem")
    _json(backups)

    restore = sub.add_parser("restore", help="Copy a validated EDID backup to a new file")
    restore.add_argument("backup_file")
    _output(restore)
    _confirm(restore, preview=True)
    _json(restore)

    diff = sub.add_parser("diff", help="Compare physical records, decoded fields and bytes")
    diff.add_argument("file1")
    diff.add_argument("file2")
    _input(diff)
    _json(diff)

    validate = sub.add_parser(
        "validate", help="Check file export rules or compatibility with a connected display",
        description="By default, the file is its own baseline for export checks. "
                    "Supply an original or connector to distinguish new warnings from existing ones. "
                    "A pass does not certify standards compliance or a visible picture.",
    )
    validate.add_argument("file")
    source = validate.add_mutually_exclusive_group()
    source.add_argument("--original", help="Check file export against the supplied original without reading a device")
    source.add_argument("--connector", help="Read the current DRM display and check activation limits without writing")
    _input(validate)
    validate.add_argument(
        "--allow-experimental", action="store_true",
        help="Allow edits that exceed stock EDID or conservative link/blanking limits (still enforces hard stops)",
    )
    _json(validate)

    _json(sub.add_parser("list", help="List DRM connectors"))
    status_cmd = sub.add_parser("status", help="Summarize connected displays")
    status_cmd.add_argument("connector", nargs="?", default=None, help="Optional DRM connector name")
    _json(status_cmd)
    live_signal = sub.add_parser("signal", help="Show live negotiated display signal telemetry")
    live_signal.add_argument("connector", nargs="?", default=None, help="Optional DRM connector name")
    _json(live_signal)
    diagnose = sub.add_parser("diagnose", help="Analyze EDID, kernel mode pruning, and active link bottlenecks")
    diagnose.add_argument(
        "target", nargs="?", default=None,
        help="DRM connector name or EDID file path (auto-selects connected display when omitted)",
    )
    diagnose.add_argument(
        "--mode", metavar="WxH@HZ", default=None,
        help="Target mode to check against limits, e.g. 3840x2160@144",
    )
    diagnose.add_argument(
        "--bpc", type=int, choices=(8, 10, 12), default=8,
        help="Target color depth in bits per component (default 8)",
    )
    _input(diagnose)
    _json(diagnose)
    read = sub.add_parser("read", help="Save one connected display's EDID to a new file")
    read.add_argument("connector")
    read.add_argument("--raw", action="store_true", help="Save exact binary bytes for inspection, even on EDID errors")
    _output(read)
    _confirm(read)
    _json(read)
    all_edids = sub.add_parser("read-all", help="Read available display EDIDs")
    all_edids.add_argument("--output-dir", "-o", help="New files for each display, required for binary output")
    all_edids.add_argument("--format", choices=("binary", "hex", "summary", "json"), default="summary")
    all_edids.add_argument(
        "--raw", action="store_true",
        help="Save exact binary bytes for inspection even on EDID errors (binary output only)",
    )
    _json(all_edids)

    write = sub.add_parser(
        "write", help="Back up and apply one verified DRM override",
        description="A live write requests one mode scan even if the EDID already matches. "
                    "Keeping a trial rechecks the EDID without another scan.",
    )
    write.add_argument("connector")
    write.add_argument("input")
    _input(write)
    _confirm(write, preview=True)
    _json(write)
    write.add_argument("--backup", action="store_true", help=argparse.SUPPRESS)
    write.add_argument("--backup-dir", help="Directory for the backup and override snapshot")
    write.add_argument(
        "--stage", action="store_true",
        help="Write the override without requesting a mode scan. Linux may report the new EDID immediately.",
    )
    write.add_argument(
        "--grace", type=int, default=None, metavar="SECONDS",
        help="Seconds to confirm the live display trial before undo (default 15s unless --no-trial or --stage)",
    )
    write.add_argument(
        "--confirm-word", default=None, help="Trial confirmation word (default KEEP)",
    )
    write.add_argument(
        "--no-trial", action="store_true",
        help="Apply immediately without an interactive confirmation countdown "
             "(refused on a sole active local display without SSH or serial recovery)",
    )
    write.add_argument(
        "--allow-single-display-unsupervised", action="store_true",
        help="Permit --no-trial on a sole active local display without an SSH or serial recovery session",
    )
    write.add_argument(
        "--clear-quarantine", action="store_true",
        help="Clear a recorded link-failure quarantine marker for this connector and candidate before testing",
    )
    write.add_argument(
        "--allow-experimental", action="store_true",
        help="Allow testing edits that exceed stock EDID or conservative link/blanking limits",
    )

    group = sub.add_parser("write-group", help="Test distinct EDIDs together, with one timed confirmation")
    boot_group = sub.add_parser("persist-group", help="Stage reviewed systemd boot trials for multiple displays")
    boot_group.add_argument(
        "--replace", action="append", nargs=2, metavar=("CONNECTOR", "INSTALLATION_ID"),
        help="Repeat for each existing systemd installation to replace, using its ID from persist-status",
    )
    boot_group.add_argument(
        "--remove", action="append", nargs=2, metavar=("CONNECTOR", "INSTALLATION_ID"),
        help="Remove this saved systemd installation alongside the --display trials. "
             "Repeat for other removals, up to 16 connectors in total.",
    )
    for batch in (group, boot_group):
        batch.add_argument(
            "--display", action="append", required=True, nargs="+", metavar="ARG",
            help="Repeat for each display: CONNECTOR CANDIDATE or CONNECTOR ORIGINAL CANDIDATE",
        )
        batch.add_argument(
            "--allow-experimental", action="store_true",
            help="Allow edits that exceed stock EDID or conservative link/blanking limits",
        )
        _confirm(batch, preview=True)
        _json(batch)
    remove_group = sub.add_parser("unpersist-group", help="Remove reviewed systemd overrides for the next boot")
    remove_group.add_argument(
        "--installation", action="append", required=True, nargs=2, metavar=("CONNECTOR", "INSTALLATION_ID"),
        help="Repeat for 2 to 16 distinct managed systemd installations shown by persist-status",
    )
    remove_group.add_argument("--dry-run", action="store_true", help="Review the installations and print their digest")
    remove_group.add_argument(
        "--confirm", "--yes", action="store_true", help="Remove the reviewed installations together",
    )
    _json(remove_group)
    for reviewed in (boot_group, remove_group):
        reviewed.add_argument(
            "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
            help="Group digest from the dry run (optional on an interactive terminal)",
        )
    reset = sub.add_parser("reset-all", help="Remove reviewed installations, including disconnected displays")
    reset.add_argument("--dry-run", action="store_true", help="List the exact installations and their review digest")
    reset.add_argument(
        "--confirm", "--yes", action="store_true", help="Remove each installation in a separate transaction",
    )
    reset.add_argument(
        "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
        help="Digest from the dry run (optional on an interactive terminal)",
    )
    _json(reset)
    group.add_argument("--grace", type=int, default=30, metavar="SECONDS", help="Time to confirm all displays (30s)")
    group.add_argument("--confirm-word", default="KEEP", help="Trial confirmation word (default KEEP)")
    group.add_argument("--backup-dir", help="Directory for per-display backups and override snapshots")

    clear = sub.add_parser("clear-override", help="Back up and clear live debugfs overrides")
    clear.add_argument("connector", metavar="CONNECTOR")
    clear.add_argument(
        "additional_connectors", nargs="*", metavar="CONNECTOR",
        help="Use --rescan to recover up to 16 distinct connectors in the listed order",
    )
    clear.add_argument("--backup-dir", help="Directory for the backups and override snapshots")
    clear.add_argument(
        "--disconnected", action="store_true",
        help="Save an offline copy of the staged override and clear one verified unplugged port. "
             "Requires the review digest. No rescan or replay. Startup settings stay in place.",
    )
    clear.add_argument(
        "--rescan", action="store_true",
        help="Back up all selected overrides before bypassing and rescanning each. Requires the review digest. "
             "Leaves startup intact and never automatically replays a suspect slot",
    )
    _confirm(clear, preview=True)
    _json(clear)
    clear.add_argument(
        "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
        help="With --confirm, require the same ordered displays, overrides and backup location as the dry run",
    )
    scan = sub.add_parser(
        "reprobe", help="Review and request mode scans on up to 16 unforced DRM connectors",
        description="Check the connectors with --dry-run first. Empty slots need only a mode scan. "
                    "Staged overrides share one supervised trial. Check every picture before typing KEEP.",
    )
    scan.add_argument("connector", metavar="CONNECTOR")
    scan.add_argument(
        "additional_connectors", nargs="*", metavar="CONNECTOR",
        help="Scan 1 to 16 distinct connectors in the listed order",
    )
    scan.add_argument("--grace", type=int, metavar="SECONDS", help="Time to confirm all staged overrides (default 30s)")
    scan.add_argument("--backup-dir", help="Directory for the supervised trial backups")
    scan.add_argument(
        "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
        help="With --confirm, pin to the exact dry-run review digest (optional on an interactive terminal)",
    )
    _confirm(scan, preview=True)
    _json(scan)
    undo = sub.add_parser(
        "restore-override", help="Recheck and restore a saved override, or clear it if none was set",
        description="Use --dry-run to compare the backup with the current DRM property and override slot. "
                    "Undoing a live write rescans modes when restoring a previously active override. "
                    "Repeating that undo scans again without rewriting matching bytes.",
    )
    undo.add_argument("snapshot", help="Backup .bin path with its matching .override.json file")
    undo.add_argument(
        "--activate", action="store_true", help="Use live undo for a staged write and verify the previous DRM EDID",
    )
    _confirm(undo, preview=True)
    _json(undo)
    undo.add_argument(
        "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
        help="With --confirm, require the same backup, connector, DRM property, override and options as the dry run",
    )
    current = sub.add_parser("override-status", help="Check whether a staged override matches the active DRM property")
    current.add_argument("connector")
    _json(current)

    for action_name, help_text in (
        ("install-polkit", "Install or preview scoped Polkit helpers and policy"),
        ("uninstall-polkit", "Remove or preview removing managed Polkit helpers and policy"),
    ):
        polkit_cmd = sub.add_parser(action_name, help=help_text)
        polkit_cmd.add_argument(
            "--dry-run", action="store_true",
            help="Preview Polkit paths and changes without modifying files",
        )
        polkit_cmd.add_argument(
            "--confirm", "--yes", action="store_true",
            help="Authorize modifying the Polkit helper and policy files",
        )
        polkit_cmd.add_argument(
            "--libexec-dir", default=None, metavar="DIR",
            help="Directory for root-owned Polkit helper wrappers",
        )
        polkit_cmd.add_argument(
            "--policy-dir", default=None, metavar="DIR",
            help="Directory for the Polkit policy XML file",
        )
        _json(polkit_cmd)

    gui = sub.add_parser("gui", help="Launch the authenticated web editor on loopback")
    gui.add_argument("--port", type=int, default=5000, help="Local port. Use 0 for a free port")
    gui.add_argument(
        "--no-browser", action="store_true",
        help="Show the private link in an interactive terminal instead of opening a browser (automatic for root)",
    )
    gui.add_argument("--auth-token", help="Optional private launch token. By default one is generated per launch")
    gui.add_argument("--insecure-no-auth", action="store_true", help=argparse.SUPPRESS)
    _no_json(gui)

    methods = ("auto", "firmware", "systemd", "udev")
    install = sub.add_parser("persist", help="Install an override or preview its Linux configuration")
    install.add_argument("connector")
    install.add_argument("edid_file", nargs="?", default=None)
    install.add_argument("--method", default="auto", choices=methods)
    install.add_argument(
        "--previous-installation-id", metavar="ID",
        help="Required with --confirm to replace the installation identified by the dry run",
    )
    install.add_argument(
        "--grace", action="store_true", default=None,
        help="Arm automatic trial recovery for the next boot (default when systemd is available)",
    )
    install.add_argument("--rehearse", action="store_true", help=argparse.SUPPRESS)
    install.add_argument(
        "--oneshot", action="store_true",
        help="Start a udev trial now (on non-systemd hosts, pass --oneshot or --no-grace explicitly). "
             "Use the separate confirm command on this boot to keep the rule for later boots",
    )
    install.add_argument(
        "--no-grace", "--permanent", dest="no_grace", action="store_true",
        help="Install permanently without next-boot trial recovery "
             "(requires a confirmed live trial on this boot or --allow-untested)",
    )
    install.add_argument(
        "--allow-untested", action="store_true",
        help="Allow --no-grace without a confirmed live display trial on this boot",
    )
    install.add_argument(
        "--allow-single-display-unsupervised", action="store_true",
        help="Permit --no-grace --allow-untested on a sole active local display without SSH or serial recovery",
    )
    install.add_argument(
        "--allow-experimental", action="store_true",
        help="Allow installing edits that exceed stock EDID or conservative link/blanking limits",
    )
    _input(install)
    _confirm(install, preview=True)
    _json(install)
    for target in (write, group, install):
        target.add_argument(
            "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
            help="With --confirm, require the same connectors, decoded EDIDs and delivery options as the dry run",
        )

    rehearse = sub.add_parser(
        "rehearse-recovery", help="Exercise boot-time recovery without installing EDID bytes",
    )
    rehearse.add_argument("connector")
    rehearse.add_argument("--method", default="auto", choices=("auto", "systemd", "udev"))
    _confirm(rehearse, preview=True)
    _json(rehearse)

    keep = sub.add_parser(
        "confirm", help="Keep a verified one-shot or trial boot by its installation ID",
        description="Check the picture first. Confirming a udev one-shot on this boot lets the rule apply again "
                    "on later display events and boots. Confirming a next-boot trial ends automatic recovery.",
    )
    keep.add_argument("connector")
    _identifier(keep)
    _confirm(keep)
    _json(keep)

    remove = sub.add_parser("unpersist", help="Remove the recorded installation by its ID")
    remove.add_argument("connector")
    remove.add_argument("--method", default="auto", choices=methods, help="Check the installed method")
    _identifier(remove)
    _confirm(remove, preview=True)
    _json(remove)

    model_help = (
        "EDID Wizard matches the manufacturer and product code in the original EDID. A CID model such as "
        "CID1234-12-34-56 also requires a company ID from the first CTA Product Information Data Block (PIDB) "
        "or DisplayID 2.x Product Identification. Missing or conflicting company IDs block CID model matching."
    )
    model_export = sub.add_parser(
        "export-model", help="Save a data-only profile with both EDIDs and any defaults", description=model_help,
    )
    model_export.add_argument("original", help="Unedited binary EDID. The profile includes this monitor's identity")
    model_export.add_argument("candidate", help="Complete EDID with the proposed changes")
    model_export.add_argument("--output", "-o", required=True, help="New profile file, must not exist")
    model_export.add_argument("--dry-run", action="store_true", help="Preview the model and profile without saving")
    model_export.add_argument(
        "--confirm", "--yes", action="store_true", help="Write a new profile without installing it",
    )
    _json(model_export)
    model_install = sub.add_parser(
        "persist-model", help="Stage boot trials on matching connected displays", description=model_help,
    )
    model_remove = sub.add_parser(
        "unpersist-model", help="Remove owned boot overrides for one original display model", description=model_help,
    )
    for model in (model_install, model_remove):
        model.add_argument("original", nargs="?", help="Separate, unedited binary EDID selecting the display model")
        model.add_argument(
            "--profile", action=_SingleValue, metavar="FILE",
            help="Use one profile from export-model instead of separate EDID files",
        )
        model.add_argument(
            "--dry-run", action="store_true",
            help="Show every recipient. Only a verified plan with changes supplies a review digest.",
        )
        model.add_argument(
            "--confirm", "--yes", action="store_true",
            help="Apply the exact reviewed model plan. On failure, check each result and repeat --dry-run.",
        )
        model.add_argument(
            "--review-sha256", metavar="DIGEST", action=_ReviewDigest,
            help="Digest from the dry run (optional on an interactive terminal)",
        )
        _json(model)
    model_install.add_argument(
        "candidate", nargs="?",
        help="Complete EDID with the proposed changes. For a display with a different original EDID, "
             "review changes to fields such as the DisplayID primary use case individually.",
    )
    for model in (model_export, model_install):
        model.add_argument(
            "--default-extension", action="append", metavar="N",
            help="Keep physical extension N from each display's own original. Repeat for other unchanged slots. "
                 "The source candidate must still be complete.",
        )
        _input(model)
    model_install.add_argument("--method", default="auto", choices=methods,
                               help="Prefer a joint systemd trial for multiple displays and keep existing methods")
    model_install.set_defaults(input_format=None)  # An explicit format cannot accompany a self-contained profile.

    status = sub.add_parser("persist-status", help="Check installed, active and next-boot configuration")
    status.add_argument("connector", nargs="?")
    _json(status)
    reload_service = sub.add_parser("retry-service-reload", help="Retry a failed rollback reload of systemd units")
    reload_service.add_argument("connector")
    reload_service.add_argument(
        "--recovery-id", default=None,
        help="Service reload ID from persist-status (optional on an interactive terminal)",
    )
    _confirm(reload_service, preview=True)
    _json(reload_service)
    verify = sub.add_parser("verify", help="Compare every active byte with an installation and its expected file")
    verify.add_argument("connector")
    verify.add_argument("expected")
    _identifier(verify)
    _input(verify)
    _json(verify)

    revert = sub.add_parser("grace-revert")
    revert.add_argument("connector")
    revert.add_argument("--rehearse", action="store_true")
    revert.add_argument(
        "--emergency-fallback", action="store_true",
        help="Quarantine a broken trial to native display EDID if normal predecessor restoration fails",
    )
    _identifier(revert)
    for directory in ("state", "service", "rehearsal-marker", "firmware", "edid", "rules"):
        revert.add_argument(f"--{directory}-dir")
    _no_json(revert)

    watchdog = sub.add_parser("_trial-watchdog")
    watchdog.add_argument("state_file")
    _no_json(watchdog)

    live_guard = sub.add_parser("_live-udev-guard")
    live_guard.add_argument("connector")
    live_guard.add_argument("--runtime-dir")
    live_guard.add_argument("--volatile-rules-dir")
    _no_json(live_guard)

    deadline = sub.add_parser("_grace-deadline")
    deadline.add_argument("connector")
    _identifier(deadline)
    deadline.add_argument("--state-dir")
    _no_json(deadline)

    seen_parsers: set[int] = set()
    for subparser in sub.choices.values():
        if id(subparser) not in seen_parsers:
            seen_parsers.add(id(subparser))
            _logging_flags(subparser)
    return p
