"""File inspection, typed edit plans and exclusive EDID delivery."""

from __future__ import annotations

import argparse
import hashlib
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import editor, system, validation
from ._atomic import atomic_write
from ._cli_common import (
    EX_GENERIC,
    EX_OK,
    UsageError,
    command,
    emit,
    json_requested,
    preview_exit,
    read_drm_edid,
    require_action_mode,
)
from ._errors import ValidationError
from .backup import FILE_BACKUP_DIR, create_backup, list_backups, restore_backup
from .backup import _directory as _backup_directory
from .diagnostics import assess_signal_stress, classified_observations, compare_observations, observations
from .diff import diff_edid_fields_text
from .interchange import (
    DEFAULT_EXPORT_FORMATS,
    EXPORT_FORMATS,
    IMPORT_FORMATS,
    OriginalRequired,
    cru_file_transfer,
    cru_indexed_copy,
    encode_default_export,
    encode_default_template,
    export_edid,
    import_edid,
    load_edid,
    open_document,
    read_input,
    replace_indexed_extensions,
    resolve_defaults,
    review_copy_recovery,
    review_file_recovery,
    review_indexed_extensions,
    review_inf_extension,
    review_recovery,
)
from .layout import EDID_HEADER
from .modifier import serialize
from .modifier.dispatch import apply_modifications_from_args
from .parser import EdidData, parse_edid


def _offline_bytes(
    data: bytes, encoding: str, profiles: dict[str, Any] | None, key: str = "model_profile",
) -> bytes:
    """Only offline callers opt into profiles. Their stored original never becomes the working EDID."""
    if profiles is None:
        return import_edid(data, encoding)
    raw, profile = open_document(data, encoding)
    if profile is not None:
        profiles[key] = profile
    return raw


def load_document(
    path: str, encoding: str = "auto", profiles: dict[str, Any] | None = None, key: str = "model_profile",
) -> EdidData:
    """Allow lossless inspection of binary extension errors. Delivery revalidates all bytes."""
    data = read_input(path)
    if encoding == "bin" or encoding == "auto" and data.startswith(EDID_HEADER):
        return parse_edid(data)
    return parse_edid(_offline_bytes(data, encoding, profiles, key))


def _donor_bytes(path: str, profiles: dict[str, Any]) -> bytes:
    return _offline_bytes(read_input(path), "auto", profiles, "donor_model_profile")


def print_profiles(profiles: dict[str, Any]) -> None:
    labels = {
        "model_profile": "Input", "donor_model_profile": "Donor",
        "first_model_profile": "First", "second_model_profile": "Second",
    }
    for key, profile in profiles.items():
        slots = ", ".join(map(str, profile["default_extensions"])) or "none"
        print(f"{labels[key]} model profile {profile['model']}")
        print(f"Profile original SHA-256 {profile['original_sha256']}")
        print(f"Profile candidate SHA-256 {profile['candidate_sha256']}")
        print(f"Profile default extensions {slots}")
    if profiles:
        print("Using the complete candidate stored in each profile. No default slots were substituted.")


def new_path(path: str | Path) -> Path:
    target = Path(path)
    if target.exists() or target.is_symlink():
        raise FileExistsError(f"Destination already exists. Choose a new output file: {target}")
    return target


def encode_output(data: bytes, encoding: str) -> bytes:
    wire = export_edid(data, encoding)
    if import_edid(wire, encoding) != data:
        raise ValueError(f"{encoding} export did not preserve the complete EDID")
    return wire


def backup_location(directory: str | None, *, default: str = FILE_BACKUP_DIR) -> str:
    """Check existing components without creating directories during a preview."""
    name = default if directory is None else directory
    try:
        return str(_backup_directory(name, create=False))
    except (ValueError, NotADirectoryError) as exc:
        raise UsageError(str(exc)) from exc
    except RuntimeError as exc:
        raise UsageError("Cannot expand the backup directory") from exc


def save_copy(data: bytes, args: argparse.Namespace, *, raw_capture: bool = False) -> None:
    target = new_path(args.output)
    if raw_capture:
        # The DRM reader already checked the physical size and alignment. Keep
        # diagnostic captures out of every conversion and approval path.
        atomic_write(target, data, exclusive=True)
        print(f"Saved {len(data)} unvalidated bytes for inspection to {target}")
        return
    validation.validate_draft(data)
    wire = encode_output(data, getattr(args, "output_format", "bin"))
    atomic_write(target, wire, exclusive=True)
    print(f"Written {len(wire)} bytes to {target}")


@command
def cmd_catalog(args: argparse.Namespace) -> int:
    catalog = editor.editor_catalog()
    catalog.update(
        import_formats=IMPORT_FORMATS, export_formats=EXPORT_FORMATS, default_export_formats=DEFAULT_EXPORT_FORMATS,
    )
    if json_requested(args):
        emit(catalog)
    else:
        print("Available edit operations")
        for name in sorted(catalog["operations"]):
            print(f"  {name}")
        print("\nTiming methods")
        for name, label in catalog["timing_methods"].items():
            print(f"  {name}  {label}")
        print("\nUse catalog --json for parameter schemas, standard modes and supported file formats.")
    return EX_OK


@command
def cmd_diff(args: argparse.Namespace) -> int:
    from .diff import compare_documents

    encoding = getattr(args, "input_format", "auto")
    profiles: dict[str, Any] = {}
    first = load_document(args.file1, encoding, profiles, "first_model_profile")
    second = load_document(args.file2, encoding, profiles, "second_model_profile")
    identical = first.raw == second.raw
    if json_requested(args):
        emit({**compare_documents(first, second), **profiles, "identical": identical})
        return EX_OK
    print_profiles(profiles)
    if identical:
        print("EDIDs are identical")
    else:
        lines = diff_edid_fields_text(first, second)
        if lines:
            print("\n".join(lines))
        else:
            print("The EDID bytes differ outside the displayed fields.")
    return EX_OK


def _observation_label(
    meta: dict[str, object] | None,
    *,
    existing: set[str] | None,
    message: str,
) -> str:
    tier = str(meta.get("tier", "spec_profile")) if meta is not None else "spec_profile"
    code = str(meta.get("code", "")) if meta is not None else ""
    if tier in ("structural_integrity", "hardware_safety"):
        base = "Fatal"
    elif code.startswith("drm_"):
        base = "Driver limit"
    elif tier == "advisory":
        base = "Note"
    else:
        base = "Warning"
    if existing is None:
        return base
    return "Existing warning" if message in existing else "New warning"


@command
def cmd_validate(args: argparse.Namespace) -> int:
    connector = getattr(args, "connector", None)
    original = getattr(args, "original", None)
    target: str | None
    if connector is not None:
        scope, target = "connector", str(connector)
        label = f"Compatibility with the current DRM connector {target!r}"
    elif original is not None:
        scope, target = "original", str(original)
        label = f"File export checks against the supplied original {target!r}"
    else:
        scope, target = "file", None
        label = "File export checks only. No independent baseline"

    issues: list[str] = []
    warnings: list[str] = []
    existing: set[str] | None = None
    cat_obs: list[dict[str, object]] = []
    stress_records: list[dict[str, str]] = []
    stress_errors: list[str] = []
    stress_warnings: list[str] = []
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    try:
        data = load_edid(args.file, getattr(args, "input_format", "auto"))
        edid = parse_edid(data)
        cat_obs = [item.to_dict() for item in classified_observations(edid)]
        if scope == "file":
            warnings = observations(edid)
            validation.validate_export(data, data, allow_experimental=allow_experimental)
        else:
            try:
                baseline = read_drm_edid(connector) if connector is not None else load_edid(args.original)
                before = parse_edid(baseline)
            except (ValueError, OSError):
                # Preserve the file's own warnings even when the comparison cannot start.
                warnings = observations(edid)
                raise
            warnings, existing = compare_observations(before, edid)
            findings = assess_signal_stress(before, edid)
            stress_records = [
                {"severity": f.severity, "code": f.code, "message": f.message} for f in findings
            ]
            stress_errors = [f.message for f in findings if f.severity == "error"]
            stress_warnings = [f.message for f in findings if f.severity != "error"]
            if allow_experimental:
                warnings.extend(stress_errors)
            else:
                issues.extend(stress_errors)
            warnings.extend(editor.validate_export_with_advice(before, edid, allow_experimental=allow_experimental))
            if connector is not None:
                system.validate_connector_candidate(
                    connector, baseline, data, allow_experimental=allow_experimental,
                )
            else:
                validation.validate_export(baseline, data, allow_experimental=allow_experimental)
    except (ValueError, OSError) as exc:
        if isinstance(exc, ValidationError) and exc.report is not None:
            active = (
                exc.report.hard_blocking
                if allow_experimental
                else (*exc.report.blocking, *exc.report.trial_confirmable)
            )
            if active:
                for item in active:
                    if item.message not in issues:
                        issues.append(item.message)
            else:
                msg = str(exc)
                if msg not in issues:
                    issues.append(msg)
        else:
            msg = str(exc)
            if msg not in issues:
                issues.append(msg)
    if json_requested(args):
        groups = editor.warning_groups(warnings, existing) if existing is not None else {}
        payload: dict[str, Any] = {
            "scope": scope,
            "target": target,
            "ok": not issues,
            "issues": issues,
            "warnings": warnings,
            "categorized_observations": cat_obs,
            **groups,
        }
        if existing is not None or stress_records:
            payload["signal_stress"] = stress_records
            payload["signal_stress_errors"] = stress_errors
            payload["signal_stress_warnings"] = stress_warnings
        emit(payload)
    else:
        obs_meta = {str(item["message"]): item for item in cat_obs}
        print(f"{'FAIL' if issues else 'PASS'} - {label}")
        for issue in issues:
            print(issue)
        for stress_note in stress_warnings:
            print(f"Warning (signal stress): {stress_note}")
        for note in warnings:
            kind = _observation_label(obs_meta.get(note), existing=existing, message=note)
            print(f"{kind}: {note}")
    return EX_GENERIC if issues else EX_OK


def _build_change_summary(
    args: argparse.Namespace,
    original: EdidData,
    modified: EdidData,
) -> str:
    """Build a human-readable summary of changes between original and modified EDID.

    Delegates field-diff to :func:`diff_edid_fields_text` (single source of
    truth shared with the ``diff`` subcommand); this helper only adds the
    header (input/output paths), the ``"Changes:"`` label, the indent on
    each change line, and the no-change / binary-fallback markers.
    """
    lines: list[str] = [
        f"Input file:  {args.file}",
        f"Output file: {args.output}",
        "Changes:",
    ]
    diffs = diff_edid_fields_text(original, modified)
    # Checksum is a derived byte recomputed on every base-block edit; surfacing
    # it as a "change" is noise — the user did not request the checksum delta,
    # it is a mechanical consequence of whatever they actually changed.
    diffs = [d for d in diffs if not d.startswith("Checksum: ")]
    if diffs:
        # diff_edid_fields_text emits "Label: old -> new"; indent + Unicode arrow.
        for line in diffs:
            lines.append(f"  {line.replace(' -> ', ' → ')}")
    elif original.raw != modified.raw:
        # Field-level diff saw nothing but raw bytes differ — guarantees the
        # user that we noticed (e.g. unrendered descriptor bytes flipped).
        lines.append("  (binary changes detected)")
    else:
        lines.append("  (none)")

    return "\n".join(lines)



def _plan(path: str) -> list[dict[str, Any]]:
    if path == "-":
        if sys.stdin is None:
            raise UsageError("Missing edit plan on standard input")
        # A pipe carries the same UTF-8 JSON bytes as a plan file, regardless of
        # the console's locale. Embedders may supply an already decoded TextIO.
        raw = getattr(sys.stdin, "buffer", None)
        if raw is None:
            data = sys.stdin.read(editor.MAX_PLAN_BYTES + 1).encode("utf-8")
        else:
            data = raw.read(editor.MAX_PLAN_BYTES + 1)
    else:
        with Path(path).open("rb") as stream:
            data = stream.read(editor.MAX_PLAN_BYTES + 1)
    if len(data) > editor.MAX_PLAN_BYTES:
        raise ValueError(f"Edit plan exceeds {editor.MAX_PLAN_BYTES} bytes")
    return editor.parse_operations(data.decode("utf-8"))


def _exclusive_edit(args: argparse.Namespace, option: str) -> None:
    transport = {
        "command", "file", "output", "input_format", "output_format", option, "draft", "backup", "backup_dir",
        "debug", "verbose", "quiet", "log_format", "dry_run", "confirm", "json",
    }
    if option not in ("repair_checksums", "repair_speakers", "recover_copy"):
        transport.add("allow_experimental")
    if option == "cru_file_layout":
        transport.add("replace_extensions" if getattr(args, "replace_extensions", None) else "copy_resolutions")
    elif option not in ("resolve_defaults", "repair_checksums", "repair_speakers", "recover_copy"):
        transport.add("default_extension")
    for name, val in vars(args).items():
        if name not in transport and val is not None and val is not False:
            raise UsageError(f"--{option.replace('_', '-')} cannot be combined with --{name.replace('_', '-')}")


def _recovery_report(report: dict[str, Any]) -> None:
    print(f"Input SHA-256 {report['input_sha256']}")
    if report.get("kind") == "duplicate-base":
        print(f"Two matching base blocks. The first declares {report['first_extension_count']} extensions. "
              "Keep the second complete base only.")
    elif report.get("kind") == "repeated-inf":
        print(f"Extract one EDID from {report['copies']} identical INF documents.")
    elif report.get("kind") == "repeated-slot":
        print(f"Extract one EDID from {report['copies']} matching CRU slots.")
    elif report.get("kind") == "missing-checksum":
        print("Append one final extension checksum. All existing bytes stay unchanged.")
    decoded_bytes = report["complete_blocks"] * 128 + report["trailing_bytes"]
    print(f"Decoded EDID SHA-256 {report['decoded_sha256']} ({decoded_bytes} bytes)")
    for issue in report["issues"]:
        print(issue)
    for change in report["checksums"]:
        stored = "missing" if change["stored"] is None else f"0x{change['stored']:02X}"
        print(f"Block {change['block']} at byte {change['offset']}: {stored} -> 0x{change['computed']:02X}")
    for block in report.get("speaker_repairs", []):
        for record in block["records"]:
            print(f"Block {block['block']} at byte {record['offset']} · Speaker allocation · "
                  f"discard hex {record['discarded']} · clear byte 3 mask 0x{record['cleared_mask']:02X}")
    if report["can_repair"]:
        print(f"Offline draft SHA-256 {report['draft_sha256']}")
        print("Correct checksums cannot prove that the data is intact. Verify against the actual display.")
    elif report["issues"]:
        print("No available file repair produces a complete draft.")
    else:
        print("No checksum corrections are needed.")


def inspect_recovery(args: argparse.Namespace) -> int:
    report, _ = review_file_recovery(read_input(args.file), args.input_format)
    if json_requested(args):
        emit(report)
    else:
        _recovery_report(report)
    return EX_OK


def _single_arg(value: Any, flag: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        return value[0]
    raise UsageError(f"Supply exactly one {flag} file")


def _single_pair(value: Any, flag: str) -> tuple[str, str] | None:
    if value is None:
        return None
    if isinstance(value, list) and len(value) == 2 and all(isinstance(item, str) for item in value):
        return value[0], value[1]
    if (
        isinstance(value, list) and len(value) == 1
        and isinstance(value[0], (list, tuple)) and len(value[0]) == 2
        and isinstance(value[0][0], str) and isinstance(value[0][1], str)
    ):
        return value[0][0], value[0][1]
    raise UsageError(f"Supply exactly one {flag} FILE BLOCK")


def _repair_file(args: argparse.Namespace, target: Path, dry: bool, option: str) -> int:
    _exclusive_edit(args, option)
    if not getattr(args, "draft", False) or args.output_format != "bin" or getattr(args, "backup", False):
        raise UsageError(f"--{option.replace('_', '-')} requires --draft and binary output without --backup")
    data = read_input(args.file)
    if option == "recover_copy":
        report, candidate = review_copy_recovery(data, args.input_format)
    else:
        speakers = option == "repair_speakers"
        report, repaired = review_recovery(data, args.input_format)
        if repaired is None or not report.get("speaker_repairs" if speakers else "checksums"):
            kind = "speaker allocation" if speakers else "checksum-only"
            reason = " | ".join(report["issues"]) or "No corrections are needed"
            raise ValueError(f"No recoverable {kind} draft. {reason}")
        candidate = repaired
    if not json_requested(args):
        _recovery_report(report)
    if not dry:
        atomic_write(target, candidate, exclusive=True)
    if json_requested(args):
        emit({**report, "draft": True, "output": str(target), "output_format": "bin", "written": not dry})
    elif not dry:
        print(f"Written {len(candidate)} bytes to {target}")
    return preview_exit(args) if dry else EX_OK


def _edit(
    original: EdidData, args: argparse.Namespace, donor: str | None, profiles: dict[str, Any],
) -> tuple[EdidData, tuple[int, ...]]:
    if getattr(args, "plan", None) is not None:
        _exclusive_edit(args, "plan")
        edited, _, _ = editor.edit_with_origins(original.raw, _plan(args.plan), original=original.raw)
        return edited, ()
    if getattr(args, "add_resolution", None) is None:
        if hasattr(args, "method") or getattr(args, "interlaced", False) or getattr(args, "video_optimized", False):
            raise UsageError("--method, --interlaced and --video-optimized require --add-resolution")
        if hasattr(args, "target") and getattr(args, "remove_dtd", None) is None:
            raise UsageError("--target requires --add-resolution or --remove-dtd")
    match = getattr(args, "match_descriptors", False)
    mask = getattr(args, "cru_mask", False)
    resolve = getattr(args, "resolve_copy_defaults", False)
    restored: tuple[int, ...] = ()
    if donor is not None:
        if resolve:
            raw, restored = resolve_defaults(original.raw, read_input(donor))
        else:
            raw = _donor_bytes(donor, profiles)
        params: dict[str, Any] = {"source": raw.hex(), "match_descriptors": match, "cru_mask": mask}
        if restored:
            params["restored_blocks"] = list(restored)
        original = editor.edit_document(original.raw, [{"type": "copy_resolutions", "params": params}])
    elif match or mask or resolve:
        option = "--match-descriptors" if match else "--cru-mask" if mask else "--resolve-copy-defaults"
        raise UsageError(f"{option} requires --copy-resolutions")
    return apply_modifications_from_args(original, args), restored


def default_extension_numbers(values: list[str]) -> list[int]:
    if not values or any(not (n.isascii() and n.isdecimal() and 1 <= len(n) <= 3) for n in values):
        raise UsageError("Supply a physical block number for each --default-extension")
    return sorted(map(int, values))


def _write_cru_draft(args: argparse.Namespace, target: Path, dry: bool) -> int:
    """Save a separate CRU file without interpreting unresolved slots as a complete EDID."""
    indexed = _single_arg(getattr(args, "replace_extensions", None), "--replace-extensions")
    draft = bool(getattr(args, "draft", False))
    backup = bool(getattr(args, "backup", False))
    if indexed is not None:
        _exclusive_edit(args, "cru_file_layout")
        if not draft or backup or args.output_format not in ("bin", *DEFAULT_EXPORT_FORMATS):
            raise UsageError(
                "--cru-file-layout with one --replace-extensions FILE requires --draft without --backup "
                "and bin, cru-bin, dat, txt, csv or inf output"
            )
    else:
        _exclusive_edit(args, "cru_template")
        if not draft or not args.default_extension or backup or args.output_format not in DEFAULT_EXPORT_FORMATS:
            raise UsageError(
                "--cru-template requires --draft, --default-extension N and --output-format cru-bin, dat, txt, csv or "
                "inf without --backup"
            )
    data = read_input(args.file)
    profiles: dict[str, Any] = {}
    source = _offline_bytes(data, args.input_format, profiles)
    if indexed is not None:
        donor = read_input(indexed)
        wire, copied, defaults, declared = cru_indexed_copy(source, donor, output_format=args.output_format)
        return _save_cru_draft(args, target, dry, data, source, profiles, wire, defaults, declared,
                               donor=donor, copied=copied)
    indices = default_extension_numbers(args.default_extension)
    wire = encode_default_template(source, indices, args.output_format)
    declared = max(len(source) // 128 - 1, indices[-1])
    return _save_cru_draft(args, target, dry, data, source, profiles, wire, tuple(indices), declared)


def _save_cru_draft(
    args: argparse.Namespace, target: Path, dry: bool, data: bytes, source: bytes, profiles: dict[str, Any],
    wire: bytes, indices: tuple[int, ...], declared: int, *, donor: bytes | None = None, copied: tuple[int, ...] = (),
) -> int:
    """Preview or write exactly the packed bytes. A sparse EDID has no live review."""
    existing = len(source) // 128 - 1
    details: dict[str, Any]
    if donor is not None:
        details = {
            "cru_file_layout": True, "copied_blocks": list(copied), "donor_sha256": hashlib.sha256(donor).hexdigest(),
        }
        warning = "Offline CRU draft. This file has no approval for display use."
        if getattr(args, "copy_resolutions", None):
            warning += " The recipient keeps its base identity. Timing sizes and manufacturer bits come from the donor."
        if copied:
            warning += " Supplied blocks keep the donor's HDMI address and display identifiers."
        if indices:
            warning += " Resolve every default from the matching original before Linux use."
    else:
        details = {"cru_template": True}
        warning = "Incomplete CRU template. Resolve every default from the matching original before Linux use."
    output_hash = hashlib.sha256(wire).hexdigest()
    if not dry:
        atomic_write(target, wire, exclusive=True)
    if json_requested(args):
        emit({
            **details, **profiles, "draft": True, "complete": not indices, "default_extensions": indices,
            "previous_count": existing, "declared_count": declared,
            "input_sha256": hashlib.sha256(data).hexdigest(), "source_sha256": hashlib.sha256(source).hexdigest(),
            "output_sha256": output_hash,
            "output": str(target), "output_format": args.output_format, "output_bytes": len(wire),
            "written": not dry, "can_activate": False, "can_export": False, "activation_errors": [warning],
        })
    else:
        print_profiles(profiles)
        print(warning)
        print(f"Output format {args.output_format}")
        if donor is not None:
            slots = ", ".join(map(str, copied)) or "none"
            label = "Donor" if getattr(args, "copy_resolutions", None) else "Indexed"
            print(f"Copied extension blocks {slots} of {declared}")
            print(f"Source EDID SHA-256 {hashlib.sha256(source).hexdigest()}")
            print(f"{label} file SHA-256 {details['donor_sha256']}")
        if indices:
            print(f"Default extensions {', '.join(map(str, indices))} of {declared}")
        print(f"Output SHA-256 {output_hash}")
        if not dry:
            print(f"Written {len(wire)} bytes to {target}")
    return preview_exit(args) if dry else EX_OK


@command
def cmd_modify(args: argparse.Namespace) -> int:
    dry = require_action_mode(args)
    donor = _single_arg(getattr(args, "copy_resolutions", None), "--copy-resolutions")
    backup = bool(getattr(args, "backup", False))
    backup_dir = getattr(args, "backup_dir", None)
    if backup_dir is not None and not backup:
        raise UsageError("--backup-dir requires --backup")
    if backup:
        backup_dir = backup_location(backup_dir)
    target = new_path(args.output)
    replace = _single_arg(getattr(args, "replace_extensions", None), "--replace-extensions")
    file_layout = getattr(args, "cru_file_layout", False)
    if getattr(args, "cru_template", False) or (file_layout and replace is not None):
        return _write_cru_draft(args, target, dry)
    for option in ("repair_checksums", "repair_speakers", "recover_copy"):
        if getattr(args, option, False):
            return _repair_file(args, target, dry, option)
    profiles: dict[str, Any] = {}
    encoding = getattr(args, "output_format", "bin")
    draft = bool(getattr(args, "draft", False))
    if file_layout:
        _exclusive_edit(args, "cru_file_layout")
        if not draft or not donor or backup:
            raise UsageError(
                "--cru-file-layout requires --copy-resolutions FILE or --replace-extensions FILE "
                "and --draft without --backup"
            )
        data = read_input(args.file)
        source = _offline_bytes(data, args.input_format, profiles)
        donor_data = read_input(donor)
        transfer = cru_file_transfer(source, donor_data)
        if transfer.model_profile is not None:
            profiles["donor_model_profile"] = transfer.model_profile
        if transfer.default_extensions:
            return _save_cru_draft(
                args, target, dry, data, source, profiles, transfer.encode_partial(encoding),
                transfer.default_extensions, transfer.declared_count, donor=donor_data, copied=transfer.copied_blocks,
            )
        original = parse_edid(source)
    else:
        original = load_document(args.file, getattr(args, "input_format", "auto"), profiles)
    restored: tuple[int, ...] = ()
    copied: tuple[int, ...] = ()
    relinked: tuple[int, ...] = ()
    defaults = getattr(args, "default_extension", None)
    if encoding == "cru-bin" and defaults is None:
        raise UsageError("--output-format cru-bin requires --default-extension N. Use bin for a complete EDID.")
    if defaults is not None:
        if encoding not in DEFAULT_EXPORT_FORMATS or draft:
            raise UsageError(
                "--default-extension requires --output-format cru-bin, dat, txt, csv or inf without --draft"
            )
        defaults = default_extension_numbers(defaults)
    overrides = _single_arg(getattr(args, "resolve_defaults", None), "--resolve-defaults")
    extensions = _single_arg(getattr(args, "copy_extensions", None), "--copy-extensions")
    single = _single_pair(getattr(args, "copy_inf_extension", None), "--copy-inf-extension")
    complete = _single_arg(getattr(args, "import_complete", None), "--import-complete")
    baseline_error = "Supply an independent original EDID to restore default slots. A profile opens its candidate."
    if profiles:
        if overrides is not None or getattr(args, "resolve_copy_defaults", False):
            raise UsageError(baseline_error)
        if defaults is not None:
            raise UsageError(
                "Save the profile candidate as a complete EDID or use --cru-template --draft for unresolved defaults."
            )
    if file_layout:
        candidate = transfer.draft
    elif overrides is not None:
        _exclusive_edit(args, "resolve_defaults")
        candidate, restored = resolve_defaults(original.raw, read_input(overrides))
    elif extensions is not None:
        _exclusive_edit(args, "copy_extensions")
        candidate, copied, relinked = review_indexed_extensions(original.raw, read_input(extensions))
    elif replace is not None:
        _exclusive_edit(args, "replace_extensions")
        try:
            candidate, copied, restored = replace_indexed_extensions(
                original.raw, read_input(replace), allow_defaults=not profiles,
            )
        except OriginalRequired as exc:
            raise UsageError(baseline_error) from exc
    elif complete is not None:
        _exclusive_edit(args, "import_complete")
        candidate = _donor_bytes(complete, profiles)
    elif single is not None:
        _exclusive_edit(args, "copy_inf_extension")
        path, block = single
        if not (block.isascii() and block.isdecimal() and len(block) <= 3 and 1 <= int(block) <= 255):
            raise UsageError("Supply the physical extension number from 1 to 255")
        index = int(block)
        _, candidate, relinked = review_inf_extension(original.raw, read_input(path), index)
        copied = (index,)
    else:
        edited, restored = _edit(original, args, donor, profiles)
        candidate = serialize(edited)
    modified = parse_edid(candidate)
    allow_experimental = bool(getattr(args, "allow_experimental", False))
    review = editor.review_document(original.raw, candidate, allow_experimental=allow_experimental)
    if profiles:
        notice = "Offline profile edit. Check the complete output against the intended display before use."
        review.update(can_activate=False, activation_errors=[notice, *review["activation_errors"]])
        if not json_requested(args):
            print_profiles(profiles)
    result = {**review, **profiles, "draft": draft, "output": str(target), "output_format": encoding, "written": False}
    if draft:
        reason = "OFFLINE DRAFT. This file is unsuitable for hardware activation."
        if file_layout:
            reason += (" CRU file layout keeps the source timing sizes, manufacturer bits and all extension bytes, "
                       "including any HDMI address or panel identifiers.")
            result["cru_file_layout"] = True
        result.update(can_activate=False, activation_errors=[reason, *review["activation_errors"]])
        if not json_requested(args):
            print(reason)
    if defaults is not None:
        indices = defaults
        wire = encode_default_export(original.raw, candidate, indices, encoding)
        label = "BIN" if encoding == "cru-bin" else encoding.upper()
        warning = f"Partial CRU {label}. Resolve it against the same original before Linux use."
        result.update(
            default_extensions=indices, output_sha256=hashlib.sha256(wire).hexdigest(),
            resolved_can_activate=review["can_activate"], can_activate=False,
            activation_errors=[warning, *review["activation_errors"]],
        )
        if not json_requested(args):
            print(f"CRU default extensions {', '.join(map(str, indices))} from {args.file}")
            print(warning)
    if restored:
        result["restored_blocks"] = list(restored)
    if copied or replace is not None:
        result["copied_blocks"] = list(copied)
    if single is not None or extensions is not None:
        result["relinked_blocks"] = list(relinked)
    if replace is not None:
        result.update(previous_count=len(original.extensions), replacement_count=len(modified.extensions))
    if not json_requested(args):
        if restored:
            print(f"Restored extension blocks {', '.join(map(str, restored))} from {args.file}")
        if relinked:
            print(f"Updated timing references in blocks {', '.join(map(str, relinked))}")
        if replace is not None:
            print(f"Replacing {len(original.extensions)} extensions with {len(modified.extensions)}")
        indexed_file = single[0] if single is not None else extensions or replace
        if file_layout or indexed_file is not None:
            print(f"Output format {encoding}")
        if replace is not None and not copied:
            print(f"Copied extension blocks none of {len(modified.extensions)}")
        if copied and indexed_file is not None:
            noun = "block" if len(copied) == 1 else "blocks"
            print(f"Copied extension {noun} {', '.join(map(str, copied))} from {indexed_file}")
            print("An extension-only file cannot identify the source display. Check compatibility before use.")
        print(_build_change_summary(args, original, modified))
        for warning in review["warnings"]:
            print(f"Warning: {warning}")
        if not review["can_activate"]:
            for reason in review["activation_errors"]:
                print(f"Device compatibility warning: {reason}")
    # The partial encoder already checked the complete document and its exact inverse.
    if defaults is None:
        if draft:
            validation.validate_draft(candidate, edited_from=original.raw)
        else:
            validation.validate_export(original.raw, candidate, allow_experimental=allow_experimental)
        wire = encode_output(candidate, encoding)
    if dry:
        if json_requested(args):
            emit(result)
        return preview_exit(args)
    if backup_dir is not None:
        saved = create_backup(original.raw, Path(args.file).stem, backup_dir)
        result["backup_path"] = str(saved)
        if not json_requested(args):
            print(f"Backup saved to {saved}")
    atomic_write(target, wire, exclusive=True)
    if json_requested(args):
        emit({**result, "written": True, "output_bytes": len(wire)})
    else:
        print(f"Written {len(wire)} bytes to {target}")
    return EX_OK


def cmd_convert(args: argparse.Namespace) -> int:
    """Convert EDID formats or run CRU interchange workflows using the modify pipeline."""
    return cmd_modify(args)


@command
def cmd_repair(args: argparse.Namespace) -> int:
    """Produce an offline draft repair using an explicit recovery mode."""
    dry = require_action_mode(args)
    selected = [
        opt for opt in ("repair_checksums", "repair_speakers", "recover_copy")
        if getattr(args, opt, False)
    ]
    if len(selected) != 1:
        raise UsageError(
            "Choose exactly one repair mode: --repair-checksums, --repair-speakers, or --recover-copy"
        )
    target = new_path(args.output)
    repair_args = argparse.Namespace(**{**vars(args), "draft": True})
    return _repair_file(repair_args, target, dry, selected[0])


@command
def cmd_backups(args: argparse.Namespace) -> int:
    """List saved EDID backup files, optionally filtered by connector or stem."""
    directory = backup_location(getattr(args, "backup_dir", None))
    connector = getattr(args, "connector", None)
    entries = list_backups(directory)
    if connector is not None:
        entries = [(label, path) for label, path in entries if label == connector]
    rows: list[dict[str, Any]] = []
    for label, path in entries:
        try:
            st = path.stat()
            size: int | None = st.st_size
            modified = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
        except OSError:
            size = None
            modified = ""
        rows.append({"connector": label, "path": str(path), "size": size, "modified": modified})
    if json_requested(args):
        emit({"backup_dir": directory, "connector": connector, "backups": rows})
        return EX_OK
    if not rows:
        suffix = f" for {connector}" if connector is not None else ""
        print(f"No backups found in {directory}{suffix}.")
        return EX_OK
    headers = ("Connector", "Size", "Modified", "Path")
    table = [
        (
            str(r["connector"]),
            "-" if r["size"] is None else str(r["size"]),
            str(r["modified"]) or "-",
            str(r["path"]),
        )
        for r in rows
    ]
    widths = [max(len(h), *(len(row[i]) for row in table)) for i, h in enumerate(headers)]
    print(" | ".join(h.ljust(widths[i]) for i, h in enumerate(headers)))
    print("-+-".join("-" * w for w in widths))
    for row in table:
        print(" | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)))
    return EX_OK


@command
def cmd_restore(args: argparse.Namespace) -> int:
    dry = require_action_mode(args)
    data = restore_backup(args.backup_file)
    encoding = getattr(args, "output_format", "bin")
    target = new_path(args.output)
    if dry:
        validation.validate_draft(data)
        wire = encode_output(data, encoding)
        if json_requested(args):
            emit({
                "backup_file": str(args.backup_file),
                "output": str(target),
                "output_format": encoding,
                "output_bytes": len(wire),
                "output_sha256": hashlib.sha256(wire).hexdigest(),
                "dry_run": True,
                "written": False,
            })
        else:
            print(f"Would restore {len(wire)} bytes ({encoding}) from {args.backup_file} to {target}")
        return preview_exit(args)
    if json_requested(args):
        validation.validate_draft(data)
        wire = encode_output(data, encoding)
        atomic_write(target, wire, exclusive=True)
        emit({
            "backup_file": str(args.backup_file),
            "output": str(target),
            "output_format": encoding,
            "output_bytes": len(wire),
            "output_sha256": hashlib.sha256(wire).hexdigest(),
            "dry_run": False,
            "written": True,
        })
        return EX_OK
    save_copy(data, args)
    return EX_OK
