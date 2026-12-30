"""Review boot changes for one manufacturer and product across Linux connectors."""

from __future__ import annotations

import argparse
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import persist, system
from ._atomic import atomic_write
from ._cli_common import (
    EX_GENERIC,
    EX_OK,
    UsageError,
    command,
    confirm_interactive,
    emit,
    is_interactive_tty,
    json_requested,
    require_action_mode,
    review_request,
)
from ._cli_files import default_extension_numbers, new_path
from ._cli_persist import _check_installations
from ._errors import PersistError
from .diff import diff_edid_fields_text
from .interchange import (
    _PROFILE_FORMAT,
    _PROFILE_LIMIT,
    UnchangedModel,
    _pnp_device_id,
    checked_default_extensions,
    checked_model_data,
    decode_model_profile,
    load_edid,
    model_selector,
)
from .layout import checksum_block
from .modifier._descriptors import base_slots, is_padding, is_timing, replace_descriptors
from .modifier.transfer import _TIMING_DESCRIPTORS, copy_model_resolutions
from .parser import parse_edid
from .persist import _io, _manage, reset
from .persist._io import connector_lock, encode_json
from .persist._paths import FIRMWARE_DIR, Paths, effective_firmware_dir
from .persist._state import Installation, admin_cli, boot_id, digest
from .persist.firmware import FirmwareTarget
from .validation import validate_candidate

_FAILURES = (ValueError, OSError, PersistError, subprocess.SubprocessError, OverflowError)


@dataclass(frozen=True)
class _Recipient:
    name: str
    original: bytes
    active: bytes | None  # A replacement may mask the hardware EDID. Removal does not read the connector.
    owner: Installation | None
    state: dict[str, object] | None

    @property
    def identifier(self) -> str:
        return self.owner.installation_id if self.owner else ""


@dataclass(frozen=True)
class _Action:
    target: _Recipient
    candidate: bytes | None
    method: str
    row: dict[str, Any]
    loader: persist.BootloaderBackend | None = None
    image: persist.InitramfsBackend | None = None


def _discover(
    roots: Paths, model: str, installing: bool,
) -> tuple[list[_Recipient], list[dict[str, Any]]]:
    device_id, _, company = model.partition("-")

    def selected(raw: bytes) -> bool:
        # A corrupted base can disguise a matching display. Validate it before
        # excluding a different product, then resolve CID only for a possible match.
        if _pnp_device_id(raw) != device_id:
            return False
        return not company or model_selector(raw) == model

    saved = set(reset._inventory(roots))
    ports = set(system.list_drm_connectors()) if installing else set()
    matches = []
    blocked = []
    for name in sorted(ports | saved):
        try:
            owner: Installation | None = None
            state: dict[str, object] | None = None
            previous: bytes | None = None
            active: bytes | None = None
            if name in saved:
                owner, state = reset.review_owner(name, roots)
                # Rehearsals have no saved EDID to remove. During installation
                # still check the attached display so a match cannot be skipped.
                if not owner.rehearsal:
                    previous = owner.baseline()
            if installing:
                if name not in ports or not system.connector_connected(name):
                    if previous and selected(previous):
                        raise ValueError("Matching installation is disconnected. A fresh display read is required.")
                    continue
                active = system.read_edid_from_drm(name)
                original = previous if previous is not None else active
                if not selected(original):
                    if selected(active):
                        raise ValueError("The saved original belongs to a different display model.")
                    continue
                if owner and owner.rehearsal:
                    raise ValueError("Finish the recovery rehearsal before installing a model override.")
                if active != original and (
                    not owner or digest(active) != owner.sha256 or owner.grace
                    or (owner.oneshot and owner.activation != "confirmed")
                ):
                    raise ValueError("The display must report its original EDID or its settled installed override.")
            else:
                if previous is None or not selected(previous):
                    continue
                original = previous
            matches.append(_Recipient(name, original, active, owner, state))
        except _FAILURES as exc:
            blocked.append({"connector": name, "outcome": "blocked", "issue": str(exc)})
    if saved != set(reset._inventory(roots)) or installing and ports != set(system.list_drm_connectors()):
        raise UsageError("The connector or installation list changed during discovery. Repeat the dry run.")
    return matches, blocked


def _descriptors(raw: bytes) -> tuple[list[bytes], dict[int, list[bytes]]]:
    """Separate the ordered timing set from the receiver's other base descriptors."""
    modes = []
    metadata: dict[int, list[bytes]] = {}
    for row in base_slots(raw):
        if is_timing(row) or row[3] in _TIMING_DESCRIPTORS:
            modes.append(row)
        elif not is_padding(row):
            metadata.setdefault(row[3], []).append(row)
    return modes, metadata


def _localize(original: bytes, proposed: bytes, peer: bytes, defaults: tuple[int, ...] = ()) -> bytes:
    """Transfer a changed timing set as a unit. Apply independent property edits in place."""
    if peer == original:
        return proposed  # Already validated against the donor. No hardware substitution is needed.
    if peer[18:20] != original[18:20] or (peer[20] ^ original[20]) & 128:
        raise ValueError("A matching product has a different EDID revision or input type")
    digital_depth = original[19] == 4 and bool(original[20] & 128)
    if (original[16:18] != proposed[16:18] or original[21:23] != proposed[21:23]
            or (original[20] ^ proposed[20]) & (0x8F if digital_depth else 0xFF)
            or (original[37] ^ proposed[37]) & 0x7F):
        raise ValueError("Changes to receiver-specific base fields require an individual display review")

    old_modes, old = _descriptors(original)
    new_modes, new = _descriptors(proposed)
    _, local = _descriptors(peer)
    document = parse_edid(peer)
    donor = parse_edid(original) if original[128:] != proposed[128:] else None
    additions = []
    for tag in sorted(old.keys() | new.keys()):
        prior, wanted = old.get(tag, []), new.get(tag, [])
        if prior == wanted:
            continue
        if tag not in (0xFC, 0xFE):
            raise ValueError(f"Changes to local descriptor 0x{tag:02X} require an individual display review")
        if local.get(tag, []) not in (prior, wanted):
            raise ValueError("The receiver has different display text or a different monitor name. Review separately.")
        # Free omitted slots before copying timings. Add new text only after the new timings fit.
        if len(wanted) > len(prior):
            additions.append((tag, wanted))
        else:
            document = replace_descriptors(document, tag, wanted, multiple=tag == 0xFE)
            if donor is not None and len(wanted) < len(prior):
                # The donor replay needs the same slots freed for additional timings.
                donor = replace_descriptors(donor, tag, wanted, multiple=tag == 0xFE)
    # Default slots constrain a transfer. Selecting them cannot turn a property edit into a timing copy.
    if old_modes != new_modes or original[35:54] != proposed[35:54] or donor is not None:
        document = copy_model_resolutions(document, proposed, defaults)
        if donor is not None:
            # A peer may already have the proposed primary use or other local field.
            # Verify the donor edit independently before replacing that peer's modes.
            check = copy_model_resolutions(donor, proposed, defaults, match_descriptors=True)
            if check.raw[128:] != proposed[128:]:
                raise ValueError("Changes to receiver-specific extension fields require an individual display review")
    for tag, wanted in additions:
        document = replace_descriptors(document, tag, wanted, multiple=tag == 0xFE)
    result = document.raw
    base = bytearray(result[:128])
    # Retain receiver manufacture date, serial, size, input type and interface.
    # Gamma and the ten chromaticity bytes are independent calibration groups.
    for start, end in ((23, 24), (25, 35)):
        before, after = original[start:end], proposed[start:end]
        if before != after:
            if peer[start:end] not in (before, after):
                raise ValueError("The receiver has different calibration values. Review this display separately.")
            base[start:end] = after
    if digital_depth:
        depth = proposed if (proposed[20] ^ original[20]) & 0x70 else peer
        base[20] = (peer[20] & 0x8F) | (depth[20] & 0x70)
    for mask in (0x80, 0x40, 0x20, 0x18, 0x04, 0x02, 0x01):
        flags = proposed if (proposed[24] ^ original[24]) & mask else peer
        base[24] = (base[24] & ~mask) | (flags[24] & mask)
    return checksum_block(base) + result[128:]


def _prepare(
    target: _Recipient, candidate: bytes | None, method: str, joint: bool, roots: Paths,
) -> _Action:
    name, owner = target.name, target.owner
    row: dict[str, Any] = {
        "connector": name, "original_sha256": digest(target.original), "outcome": "reviewed",
        "previous_installation_id": target.identifier or None,
    }
    if owner:
        row.update(owner_sha256=digest(encode_json(target.state)), backup=str(owner.backup))
    if candidate is None:
        if not owner:
            raise ValueError("A saved installation is required for removal")
        row.update(method=owner.method, action="remove", paths=[str(path) for path in owner.files])
        if owner.method == "udev":
            _io.command("udevadm", "version")
            if owner.systemd_udev:
                _io.command("systemctl", "--version")
        if owner.method == "firmware":
            removal = FirmwareTarget.resolve(owner, None, None).removal_review(owner)
            row.update(
                plan_sha256=removal.sha256, boot_targets=removal.boot_targets, kernel_parameter=removal.parameter,
            )
        return _Action(target, None, owner.method, row)
    assert target.active is not None
    if target.active != target.original:
        # A cached property alone cannot authorize a replacement. Check the
        # actual DRM slot or running firmware mapping against the saved owner.
        assert owner is not None
        owner.verify_active(require_firmware_mapping=True)
        if owner.method == "firmware":
            # Unlike a live writer, firmware cannot clear the old override to
            # recheck the panel before loading its replacement.
            validate_candidate(target.active, candidate)
    system.validate_connector_candidate(name, target.original, candidate)
    row.update(active_sha256=digest(target.active), candidate_sha256=digest(candidate),
               action="replace" if owner else "install")
    if (not owner and candidate == target.original) or (owner and digest(candidate) == owner.sha256):
        row.update(outcome="unchanged", action="keep")
        return _Action(target, candidate, "", row)
    if candidate == target.original:
        raise ValueError("The proposed EDID is the original. Review removal with unpersist-model instead.")
    if method == "auto" and owner:
        method = owner.method
    if method == "auto" and joint:
        try:
            resolved = persist.preflight_install(name, "systemd")
        except _FAILURES:
            resolved = persist.preflight_install(name, "auto")
    else:
        resolved = persist.preflight_install(name, method)
    selected, loader, image, recovery = resolved
    if selected != "systemd":
        _io.command("systemctl", "--version")  # Every model trial uses a grace service.
    previous = persist.preflight_candidate(
        name, candidate, selected, expected_original=target.active, grace=True,
        bootloader=loader, initramfs=image, roots=roots,
    )
    if (previous or "") != target.identifier:
        raise ValueError("The previous installation changed during model review")
    review = persist.installation_review(
        name, target.active, candidate, previous=previous, method=selected, grace=True, oneshot=False,
        loader=loader, image=image, recovery=recovery,
    )
    row.update(
        method=selected, plan_sha256=review.sha256, paths=review.paths, boot_targets=review.boot_targets,
        changes=diff_edid_fields_text(parse_edid(target.active), parse_edid(candidate)),
    )
    return _Action(target, candidate, selected, row, loader, image)


def _group(actions: list[_Action], roots: Paths, *, approved: str | None = None) -> str:
    """A homogeneous systemd set uses the existing joint transaction and its under-lock checks."""
    if actions[0].candidate is None:
        owners = [(item.target.name, item.target.identifier) for item in actions]
        if approved is None:
            return persist.preflight_removal(owners, roots=roots)
        reviews = {item.target.name: item.target.state for item in actions if item.target.state is not None}
        persist.remove_group(owners, confirm=True, review_sha256=approved, roots=roots, reviewed_owners=reviews)
        for item in actions:
            item.row.update(outcome="removed")
    else:
        edits = []
        previous = {}
        for item in actions:
            target = item.target
            assert item.candidate is not None and target.active is not None
            edits.append(system.DisplayEdit(target.name, target.active, item.candidate))
            if target.owner:
                previous[target.name] = target.identifier
        if approved is None:
            return persist.preflight_group(edits, previous_ids=previous, roots=roots)
        results = persist.install_group(
            edits, previous_ids=previous, confirm=True, review_sha256=approved, roots=roots,
        )
        _check_installations([edit.connector for edit in edits], results)
        for item, result in zip(actions, results, strict=True):
            _installed(item, result)
    return approved


def _installed(item: _Action, result: persist.InstallResult) -> None:
    cli = ["sudo", admin_cli()]
    name = item.target.name
    identifier = ["--installation-id", result.installation_id]
    item.row.update(
        outcome="staged", installation_id=result.installation_id, backup_path=str(result.backup_path),
        verify=shlex.join([*cli, "verify", name, str(result.path), *identifier]),
        confirm=shlex.join([*cli, "confirm", name, *identifier, "--confirm"]),
        remove=shlex.join([*cli, "unpersist", name, *identifier, "--confirm"]),
    )


def _apply_one(item: _Action, roots: Paths) -> None:
    target = item.target
    name = target.name
    if item.candidate is None:
        with connector_lock(name, roots):
            record, state = reset.review_owner(name, roots)
            if record != target.owner or state != target.state:
                raise ValueError("The reviewed owner or its files changed before removal")
            checked = _prepare(target, None, item.method, False, roots)
            if checked.row != item.row:
                raise ValueError("The reviewed boot targets changed before removal")
            _manage.remove_record(
                record, reviewed=(roots, state), reviewed_firmware=checked.row.get("plan_sha256"),
            )
        item.row.update(outcome="removed")
        return
    # Earlier installations may have changed service state or the selected boot image.
    if target.owner and reset.review_owner(name, roots) != (target.owner, target.state):
        raise ValueError("The previous installation changed before replacement")
    live = _prepare(target, item.candidate, item.method, False, roots)
    if live.row != item.row:
        raise ValueError("The reviewed display, method or boot targets changed before installation")
    result = _manage.install(
        name, item.candidate, item.method, roots, confirm=True, grace=True,
        expected_original=target.active, expected_previous_installation_id=target.identifier,
        bootloader=live.loader, initramfs=live.image,
        reviewed_firmware=item.row["plan_sha256"] if item.method == "firmware" else None,
        require_firmware_mapping=item.method == "firmware" and target.active != target.original,
    )
    _check_installations([name], [result])
    _installed(item, result)


def _commit(actions: list[_Action], roots: Paths, group: str | None) -> str:
    if group is not None:
        try:
            _group(actions, roots, approved=group)
        except _FAILURES as exc:
            for item in actions:
                item.row.update(outcome="failed", issue=str(exc))
            return "Group operation failed. Check each installation with persist-status before rebooting."
    else:
        for index, item in enumerate(actions):
            try:
                _apply_one(item, roots)
            except _FAILURES as exc:
                item.row.update(outcome="failed", issue=str(exc))
                for later in actions[index + 1:]:
                    later.row.update(outcome="not_attempted")
                return "Stopped at the first failure. Check saved configurations with persist-status before rebooting."
    return ""


def _show(report: dict[str, Any]) -> None:
    print(f"Original model {report['model']} · {report['mode']}")
    print(f"Original SHA-256 {report['original_sha256']}")
    if report["source_sha256"]:
        print(f"Input override SHA-256 {report['source_sha256']}")
        print("Keep each display's identity and connector details. Check each localized candidate separately.")
    if report.get("default_extensions"):
        slots = ", ".join(map(str, report["default_extensions"]))
        print(f"Keep each display's own original extension blocks {slots}.")
    if report["mode"] == "sequential" and not report["issue"]:
        print("Changes run separately in the order shown. Earlier changes remain if a later operation fails.")
    for row in report["displays"]:
        print(f"{row['connector']}  {row['outcome']}  {row.get('action', '')}  {row.get('method', '')}".rstrip())
        for key in ("previous_installation_id", "original_sha256", "active_sha256", "candidate_sha256",
                    "kernel_parameter", "backup", "issue", "installation_id", "backup_path", "verify", "confirm",
                    "remove"):
            if row.get(key):
                print(f"  {key.replace('_', ' ')}  {row[key]}")
        for key in ("changes", "boot_targets", "paths"):
            for value in row.get(key, ()):
                print(f"  {value}")
    if report["issue"]:
        print(report["issue"])
    elif report["operation"] == "unpersist-model" and not report["displays"]:
        print(f"No saved installations for {report['model']}. Nothing to remove.")
    if report["dry_run"] and report["review_sha256"]:
        print("No changes made. Review every display before replacing --dry-run with "
              f"--review-sha256 {report['review_sha256']} --confirm")
    if report["issue"] and not any(row["outcome"] in ("staged", "removed") for row in report["displays"]):
        return
    if report["source_sha256"] and report["mode"] != "none":
        print("Each boot trial needs a separate confirmation after checking the picture on the first test boot.")
        print("Unconfirmed trials attempt recovery on the next boot.")
    elif report["mode"] != "none":
        print("Removal preserves backups and leaves current display settings unchanged until reboot.")


_PROFILE_NOTICE = (
    "The profile contains the original monitor data, including any serial numbers. "
    "Check who will receive it before sharing. Installation requires a separate review."
)


def _single_profile(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        return value[0]
    raise UsageError(
        "Supply one --profile FILE instead of EDID paths, --default-extension or --input-format"
    )


def _model_hint_details(
    report: dict[str, Any],
    *,
    expected: str,
    supplied: str,
    group: str | None,
    boot: str | None,
) -> str:
    displays = ", ".join(
        f"{row['connector']}:{row.get('action', row['outcome'])}:{row.get('method', '')}"
        f":{str(row.get('original_sha256', ''))[:12]}->{str(row.get('candidate_sha256', ''))[:12]}"
        for row in report["displays"]
    ) or "none"
    parts = [
        f"expected={expected}",
        f"supplied={supplied}",
        f"model={report['model']}",
        f"mode={report['mode']}",
        f"method={report['method']}",
        f"displays={displays}",
    ]
    if report.get("default_extensions"):
        parts.append(f"default_extensions={','.join(map(str, report['default_extensions']))}")
    if group is not None:
        parts.append(f"group={group[:12]}")
    if boot is not None:
        parts.append(f"boot_id={boot}")
    return "; ".join(parts)


def _sources(args: argparse.Namespace, *, installing: bool) -> tuple[str, bytes, bytes | None, tuple[int, ...]]:
    """Use the same model, candidate and default checks for standalone files and profiles."""
    profile = _single_profile(getattr(args, "profile", None))
    try:
        if profile is not None:
            if args.original is not None or installing and (
                args.candidate is not None or args.default_extension is not None or args.input_format is not None
            ):
                raise UsageError(
                    "Supply one --profile FILE instead of EDID paths, --default-extension or --input-format"
                )
            with Path(profile).open("rb") as stream:
                model, original, candidate, defaults = decode_model_profile(stream.read(_PROFILE_LIMIT + 1))
            # Removal uses only the verified selector after validating the entire profile.
            return (model, original, candidate, defaults) if installing else (model, original, None, ())
        if args.original is None or installing and args.candidate is None:
            inputs = "ORIGINAL CANDIDATE" if installing else "ORIGINAL"
            raise UsageError(f"Supply {inputs} or --profile FILE")
        original = load_edid(args.original, "bin")
        if not installing:
            return model_selector(original), original, None, ()
        candidate = load_edid(args.candidate, args.input_format or "auto")
        slots = default_extension_numbers(args.default_extension) if args.default_extension else []
        return checked_model_data(original, candidate, slots)
    except UnchangedModel as exc:
        raise UsageError(str(exc)) from exc


@command
def cmd_export_model(args: argparse.Namespace) -> int:
    """Write one data-only profile without consulting displays or making a boot plan."""
    dry = require_action_mode(args)
    target = new_path(args.output)
    model, original, candidate, defaults = _sources(args, installing=True)
    assert candidate is not None
    wire = encode_json({
        "format": _PROFILE_FORMAT, "original_hex": original.hex(), "candidate_hex": candidate.hex(),
        "default_extensions": list(defaults),
    })
    changes = diff_edid_fields_text(parse_edid(original), parse_edid(candidate))
    if not dry:
        atomic_write(target, wire, exclusive=True)
    if json_requested(args):
        emit({
            "operation": args.command, "model": model, "dry_run": dry, "written": not dry,
            "original_sha256": digest(original), "source_sha256": digest(candidate), "changes": changes,
            "default_extensions": list(defaults), "output": str(target), "output_sha256": digest(wire),
            "output_bytes": len(wire), "warning": _PROFILE_NOTICE,
        })
    else:
        print(_PROFILE_NOTICE)
        print(f"Original model {model} · {digest(original)}")
        print(f"Candidate SHA-256 {digest(candidate)}")
        if defaults:
            print("Keep each display's own original extension blocks " + ", ".join(map(str, defaults)))
        for change in changes:
            print(f"  {change}")
        print(f"Profile SHA-256 {digest(wire)}")
        if dry:
            print(f"No file written. Replace --dry-run with --confirm to create {target}")
        else:
            print(f"Written {len(wire)} bytes to {target}")
    return EX_OK


def _default_roots() -> Paths:
    fw_dir = effective_firmware_dir(FIRMWARE_DIR)
    if fw_dir != FIRMWARE_DIR:
        return Paths(firmware=fw_dir)
    return Paths()


@command
def cmd_model(args: argparse.Namespace) -> int:
    """The original selects a model. It never substitutes for a live read or a verified backup."""
    require_action_mode(args)
    dry, supplied = review_request(args, required=True, interactive_allowed=True)
    if not dry:
        system.require_root(args.command)
    installing = args.command == "persist-model"
    model, original, candidate, defaults = _sources(args, installing=installing)
    roots = _default_roots()
    matches, blocked = _discover(roots, model, installing)
    method = getattr(args, "method", "auto")
    joint = len(matches) > 1 and all(not peer.owner or peer.owner.method == "systemd" for peer in matches)
    items = []
    for peer in matches:
        try:
            localized = _localize(original, candidate, peer.original, defaults) if candidate is not None else None
            if defaults and localized is not None:
                checked_default_extensions(peer.original, localized, list(defaults))
            items.append(_prepare(peer, localized, method, joint, roots))
        except _FAILURES as exc:
            blocked.append({"connector": peer.name, "outcome": "blocked", "issue": str(exc)})
    actions = [item for item in items if item.row["outcome"] == "reviewed"]
    issue = ""
    group = None
    if blocked:
        issue = "Could not verify every recipient. No changes made."
    elif installing and not matches:
        issue = f"No matching connected displays for {model}."
    elif 2 <= len(actions) <= 16 and all(item.method == "systemd" for item in actions):
        try:
            group = _group(actions, roots)
        except _FAILURES as exc:
            issue = f"Group review failed. No changes made. {exc}"
    if issue or not actions:
        mode = "none"
    else:
        mode = "single" if len(actions) == 1 else "atomic group" if group else "sequential"
    rows = sorted([item.row for item in items] + blocked, key=lambda row: row["connector"])
    report: dict[str, Any] = {
        "model": model, "operation": args.command, "method": method, "mode": mode, "displays": rows,
        "original_sha256": digest(original), "source_sha256": digest(candidate) if candidate else None,
    }
    if defaults:
        # Explicit default positions remain part of approval even when the bytes happen to match.
        report["default_extensions"] = list(defaults)
    key = None
    boot: str | None = None
    if not issue and actions:
        boot = boot_id() if installing else None
        key = digest(encode_json(["model-plan-v1", report, group, boot]))
    if not dry:
        if not key:
            raise UsageError("The model plan or its recipients changed. Repeat the dry run. No changes made.")
        if supplied is None:
            if not is_interactive_tty(args):
                raise UsageError("Supply the --review-sha256 from the dry run")
            _show({**report, "ok": True, "dry_run": False, "issue": "", "review_sha256": key})
            summary_lines = [
                f"Operation: {args.command} ({report['mode']})",
                f"Model: {report['model']}",
                f"Original SHA-256: {report['original_sha256']}",
                *(
                    [f"Input override SHA-256: {report['source_sha256']}"]
                    if report["source_sha256"] else []
                ),
                *(
                    f"  {row['connector']}: {row.get('action', row['outcome'])} ({row.get('method', '')})".rstrip()
                    for row in report["displays"]
                ),
                f"Review SHA-256: {key}",
            ]
            if not confirm_interactive(summary_lines, prompt_word="CONFIRM", action_label=args.command):
                print("Cancelled. No changes made.")
                return EX_GENERIC
        elif supplied != key:
            hint_details = _model_hint_details(
                report, expected=key, supplied=supplied, group=group, boot=boot,
            )
            raise UsageError(
                "The model plan or its recipients changed. Repeat the dry run. No changes made. "
                f"Current plan: {hint_details}"
            )
        issue = _commit(actions, roots, group)
    report.update(ok=not issue, dry_run=dry, issue=issue, review_sha256=None if issue else key)
    if json_requested(args):
        emit(report)
    else:
        _show(report)
    return EX_GENERIC if issue else EX_OK
