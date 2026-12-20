"""File inspection, typed edit plans and exclusive EDID delivery."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path
from typing import Any

from . import editor, system, validation
from ._atomic import atomic_write
from ._cli_common import EX_GENERIC, EX_OK, UsageError, command, emit, json_requested, logger, preview, preview_exit
from .backup import FILE_BACKUP_DIR, create_backup, restore_backup
from .backup import _directory as _backup_directory
from .diagnostics import compare_observations, observations
from .diff import diff_edid_fields_text
from .interchange import (
    DEFAULT_EXPORT_FORMATS,
    EXPORT_FORMATS,
    IMPORT_FORMATS,
    copy_indexed_extensions,
    encode_default_export,
    export_edid,
    import_edid,
    inf_extension_source,
    load_edid,
    read_input,
    resolve_defaults,
)
from .layout import EDID_HEADER
from .modifier import serialize
from .modifier.dispatch import apply_modifications_from_args
from .parser import EdidData, parse_edid


def load_document(path: str, encoding: str = "auto") -> EdidData:
    """Allow lossless inspection of binary extension errors. Delivery revalidates all bytes."""
    data = read_input(path)
    if encoding == "bin" or encoding == "auto" and data.startswith(EDID_HEADER):
        return parse_edid(data)
    return parse_edid(import_edid(data, encoding))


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
    catalog.update(import_formats=IMPORT_FORMATS, export_formats=EXPORT_FORMATS)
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
    first = load_document(args.file1, encoding)
    second = load_document(args.file2, encoding)
    identical = first.raw == second.raw
    if json_requested(args):
        emit({**compare_documents(first, second), "identical": identical})
    elif identical:
        print("EDIDs are identical")
    else:
        lines = diff_edid_fields_text(first, second)
        if lines:
            print("\n".join(lines))
        else:
            print("The EDID bytes differ outside the displayed fields.")
    return EX_OK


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
    try:
        data = load_edid(args.file, getattr(args, "input_format", "auto"))
        edid = parse_edid(data)
        if scope == "file":
            warnings = observations(edid)
            validation.validate_export(data, data)
        else:
            try:
                baseline = system.read_edid_from_drm(connector) if connector is not None else load_edid(args.original)
                before = parse_edid(baseline)
            except (ValueError, OSError):
                # Preserve the file's own warnings even when the comparison cannot start.
                warnings = observations(edid)
                raise
            warnings, existing = compare_observations(before, edid)
            warnings.extend(editor.validate_export_with_advice(before, edid))
            if connector is not None:
                system.validate_connector_candidate(connector, baseline, data)
    except (ValueError, OSError) as exc:
        issues.append(str(exc))
    if json_requested(args):
        groups = editor.warning_groups(warnings, existing) if existing is not None else {}
        emit({"scope": scope, "target": target, "ok": not issues, "issues": issues, "warnings": warnings, **groups})
    else:
        print(f"{'FAIL' if issues else 'PASS'} - {label}")
        for issue in issues:
            print(issue)
        for note in warnings:
            kind = "Warning" if existing is None else "Existing warning" if note in existing else "New warning"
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
    if option != "resolve_defaults":
        transport.add("default_extension")
    for name, val in vars(args).items():
        if name not in transport and val is not None and val is not False:
            raise UsageError(f"--{option.replace('_', '-')} cannot be combined with --{name.replace('_', '-')}")


def _edit(original: EdidData, args: argparse.Namespace) -> EdidData:
    if getattr(args, "plan", None) is not None:
        _exclusive_edit(args, "plan")
        return editor.edit_document(original.raw, _plan(args.plan))
    extension = getattr(args, "copy_inf_extension", None)
    if extension is not None:
        _exclusive_edit(args, "copy_inf_extension")
        if len(extension) != 1:
            raise UsageError("Supply exactly one --copy-inf-extension FILE BLOCK")
        path, block = extension[0]
        if not (block.isascii() and block.isdecimal() and len(block) <= 3 and 1 <= int(block) <= 255):
            raise UsageError("Supply the physical extension number from 1 to 255")
        index = int(block)
        source = inf_extension_source(original.raw, read_input(path), index)
        transfer = {"source": source.hex(), "source_index": index, "index": index}
        return editor.edit_document(original.raw, [{"type": "copy_extension", "params": transfer}])
    if getattr(args, "add_resolution", None) is None:
        if hasattr(args, "method") or getattr(args, "interlaced", False) or getattr(args, "video_optimized", False):
            raise UsageError("--method, --interlaced and --video-optimized require --add-resolution")
        if hasattr(args, "target") and getattr(args, "remove_dtd", None) is None:
            raise UsageError("--target requires --add-resolution or --remove-dtd")
    donor = getattr(args, "copy_resolutions", None)
    match = getattr(args, "match_descriptors", False)
    if donor is not None:
        params = {"source": load_edid(donor).hex(), "match_descriptors": match}
        original = editor.edit_document(original.raw, [{"type": "copy_resolutions", "params": params}])
    elif match:
        raise UsageError("--match-descriptors requires --copy-resolutions")
    return apply_modifications_from_args(original, args)


@command
def cmd_modify(args: argparse.Namespace) -> int:
    dry = preview(args)
    backup_dir = getattr(args, "backup_dir", None)
    if backup_dir is not None and not args.backup:
        raise UsageError("--backup-dir requires --backup")
    if args.backup:
        backup_dir = backup_location(backup_dir)
    target = new_path(args.output)
    original = load_document(args.file, getattr(args, "input_format", "auto"))
    restored: tuple[int, ...] = ()
    copied: tuple[int, ...] = ()
    defaults = getattr(args, "default_extension", None)
    encoding = getattr(args, "output_format", "bin")
    draft = bool(getattr(args, "draft", False))
    if defaults is not None:
        if encoding not in DEFAULT_EXPORT_FORMATS or draft:
            raise UsageError("--default-extension requires --output-format dat, txt or csv without --draft")
        if not defaults or any(not (n.isascii() and n.isdecimal() and 1 <= len(n) <= 3) for n in defaults):
            raise UsageError("Supply a physical block number for each --default-extension")
    overrides = getattr(args, "resolve_defaults", None)
    extensions = getattr(args, "copy_extensions", None)
    if overrides is not None:
        _exclusive_edit(args, "resolve_defaults")
        if len(overrides) != 1:
            raise UsageError("Supply exactly one --resolve-defaults file")
        candidate, restored = resolve_defaults(original.raw, read_input(overrides[0]))
    elif extensions is not None:
        _exclusive_edit(args, "copy_extensions")
        if len(extensions) != 1:
            raise UsageError("Supply exactly one --copy-extensions file")
        candidate, copied = copy_indexed_extensions(original.raw, read_input(extensions[0]))
    else:
        candidate = serialize(_edit(original, args))
    modified = parse_edid(candidate)
    review = editor.review_document(original.raw, candidate)
    result = {**review, "draft": draft, "output": str(target), "output_format": encoding, "written": False}
    if draft:
        reason = "OFFLINE DRAFT. This file is unsuitable for hardware activation."
        result.update(can_activate=False, activation_errors=[reason, *review["activation_errors"]])
        if not json_requested(args):
            print(reason)
    if defaults is not None:
        indices = sorted(map(int, defaults))
        wire = encode_default_export(original.raw, candidate, indices, encoding)
        warning = f"Partial CRU {encoding.upper()}. Resolve it against the same original before Linux use."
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
    if copied:
        result["copied_blocks"] = list(copied)
    if not json_requested(args):
        if restored:
            print(f"Restored extension blocks {', '.join(map(str, restored))} from {args.file}")
        if copied and extensions is not None:
            noun = "block" if len(copied) == 1 else "blocks"
            print(f"Copied extension {noun} {', '.join(map(str, copied))} from {extensions[0]}")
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
            validation.validate_draft(candidate)
        else:
            validation.validate_export(original.raw, candidate)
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


@command
def cmd_restore(args: argparse.Namespace) -> int:
    if not args.confirm:
        logger.error("Use --confirm to write the restored backup.")
        return EX_GENERIC
    save_copy(restore_backup(args.backup_file), args)
    return EX_OK
